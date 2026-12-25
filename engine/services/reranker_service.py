import gc
import os
import sys
import logging
import threading
import time
from collections import OrderedDict
from typing import Any, Callable, List, Optional, Tuple
import numpy as np
import torch
from sentence_transformers import CrossEncoder
from services.device_service import device_manager
from services.onnx_runtime import (
    get_available_ort_providers,
    load_or_build_reranker_onnx_session,
)
from config.model_config import (
    RERANKER_MAX_LENGTH,
    cpu_int8_enabled,
    get_cpu_threads,
    get_inference_backend,
    get_reranker_model,
    resolve_model_profile,
    reranker_load_options,
    is_model_cached,
)

logger = logging.getLogger("semantix")

RERANK_PAIR_CACHE_MAX = 1024
_PREFERRED_CPU_QENGINES = ("onednn", "x86", "fbgemm", "qnnpack")


class SearchPreemptedError(RuntimeError):
    """Raised when an in-flight rerank pass is superseded by a newer search for the same vault."""


class RerankerService:
    """
    负责基于 CrossEncoder 的精排重打分服务。
    支持 GPU FP16 优先加速与 CPU FP32 容错回退。
    """

    def __init__(self, model_name: Optional[str] = None):
        preferred = device_manager.get_preferred_device()
        self.profile = resolve_model_profile(preferred)
        self._explicit_model_name = model_name
        self.model_name = model_name or get_reranker_model(preferred)
        self.model_revision = reranker_load_options(self.model_name).get("revision")
        self._model: Optional[CrossEncoder] = None
        self.active_device: Optional[str] = None
        self.precision: str = "fp32"
        self._loading = False
        self._load_error: Optional[Exception] = None
        self._lock = threading.Lock()
        self._pair_cache: OrderedDict[Tuple[str, str, str, str], float] = OrderedDict()
        self._cache_model_id: int = 0
        self._onnx_session: Optional[Any] = None
        self._tokenizer: Optional[Any] = None
        self._max_length: int = RERANKER_MAX_LENGTH
        self.last_used_at: float = 0.0

    @staticmethod
    def _select_cpu_qengine() -> Optional[str]:
        supported = getattr(torch.backends.quantized, "supported_engines", []) or []
        for eng in _PREFERRED_CPU_QENGINES:
            if eng in supported:
                return eng
        return None

    @classmethod
    def _try_apply_cpu_ffn_int8(cls, cross_encoder: CrossEncoder) -> bool:
        """Apply selective FFN-only dynamic INT8 quantization on CPU encoder blocks.

        Keeping Embedding, Self-Attention Q/K/V, LayerNorm, and the classification head in FP32
        preserves ranking fidelity while accelerating the ~2/3 FFN matmul compute on CPU.
        """
        if not cpu_int8_enabled():
            return False
        hf_model = getattr(cross_encoder, "model", None)
        if hf_model is None:
            return False
        backbone = getattr(hf_model, "roberta", None) or getattr(hf_model, "bert", None)
        encoder = getattr(backbone, "encoder", None) if backbone is not None else None
        layers = getattr(encoder, "layer", None) if encoder is not None else None
        if not layers:
            return False

        qengine = cls._select_cpu_qengine()
        if not qengine:
            return False
        try:
            torch.backends.quantized.engine = qengine
            quantized_blocks = 0
            for layer in layers:
                if hasattr(layer, "intermediate") and hasattr(layer, "output"):
                    layer.intermediate = torch.ao.quantization.quantize_dynamic(
                        layer.intermediate, {torch.nn.Linear}, dtype=torch.qint8
                    )
                    layer.output = torch.ao.quantization.quantize_dynamic(
                        layer.output, {torch.nn.Linear}, dtype=torch.qint8
                    )
                    quantized_blocks += 1
            if quantized_blocks > 0:
                logger.info(
                    "Applied CPU FFN-only dynamic INT8 quantization (%d layers, engine=%s).",
                    quantized_blocks,
                    qengine,
                )
                return True
        except Exception as e:
            logger.warning("CPU FFN-only INT8 quantization skipped (falling back to FP32): %s", e)
        return False

    @staticmethod
    def _build_length_batches(
        lengths: List[int],
        max_batch_size: int,
        max_pad_ratio: float = 0.0,
        min_split_batch: int = 8,
    ) -> List[List[int]]:
        """Sort indices by length ascending and group into padding-efficient micro-batches."""
        n = len(lengths)
        if n <= 1:
            return [list(range(n))] if n == 1 else []
        order = sorted(range(n), key=lambda i: lengths[i])
        if max_pad_ratio <= 0.0:
            return [order[start : start + max_batch_size] for start in range(0, n, max_batch_size)]

        batches: List[List[int]] = []
        cur: List[int] = []
        cur_min = 1
        for idx in order:
            l = max(1, lengths[idx])
            if not cur:
                cur = [idx]
                cur_min = l
                continue
            if len(cur) >= max_batch_size or (
                len(cur) >= min_split_batch and l > cur_min * max_pad_ratio
            ):
                batches.append(cur)
                cur = [idx]
                cur_min = l
            else:
                cur.append(idx)
        if cur:
            batches.append(cur)
        return batches

    def _can_use_direct_forward(self) -> bool:
        model = self._model
        if model is None:
            return False
        hf_model = getattr(model, "model", None)
        tokenizer = getattr(model, "tokenizer", None)
        return (
            hf_model is not None
            and tokenizer is not None
            and callable(tokenizer)
            and isinstance(hf_model, torch.nn.Module)
        )

    def _predict_onnx(
        self,
        pairs: List[List[str]],
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> List[float]:
        """Direct length-bucketed ONNX Runtime CrossEncoder forward with cooperative preemption."""
        tokenizer = self._tokenizer or getattr(self._model, "tokenizer", None)
        max_length = self._max_length or getattr(self._model, "max_length", None) or RERANKER_MAX_LENGTH
        lengths = [len(p[0]) + len(p[1]) for p in pairs]
        batches = self._build_length_batches(lengths, max_batch_size=8)
        out = [0.0] * len(pairs)
        for idxs in batches:
            if cancel_check is not None and cancel_check():
                raise SearchPreemptedError("Rerank preempted by newer search request")
            enc = tokenizer(
                [pairs[i][0] for i in idxs],
                [pairs[i][1] for i in idxs],
                padding=True,
                truncation=True,
                max_length=max_length,
                return_tensors="np",
            )
            logits = self._onnx_session.run(
                None,
                {
                    "input_ids": enc["input_ids"].astype(np.int64),
                    "attention_mask": enc["attention_mask"].astype(np.int64),
                },
            )[0].reshape(-1).tolist()
            if isinstance(logits, float):
                logits = [logits]
            for orig_i, val in zip(idxs, logits):
                out[orig_i] = float(val)
        return out

    def _predict_direct(
        self,
        pairs: List[List[str]],
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> List[float]:
        """Direct length-bucketed CrossEncoder forward under torch.inference_mode."""
        hf_model = self._model.model
        tokenizer = self._model.tokenizer
        max_length = getattr(self._model, "max_length", None) or RERANKER_MAX_LENGTH
        try:
            dev = next(hf_model.parameters()).device
        except StopIteration:
            dev = torch.device(self.active_device or "cpu")
        is_cuda = dev.type == "cuda"

        lengths = [len(p[0]) + len(p[1]) for p in pairs]
        if is_cuda:
            # Single-launch up to 32 pairs on GPU; split only on extreme length skew (>1.8x)
            batches = self._build_length_batches(
                lengths, max_batch_size=32, max_pad_ratio=1.8, min_split_batch=8
            )
            pad_mult: Optional[int] = 8
        else:
            batches = self._build_length_batches(lengths, max_batch_size=8)
            pad_mult = None

        out = [0.0] * len(pairs)
        with torch.inference_mode():
            for idxs in batches:
                if cancel_check is not None and cancel_check():
                    raise SearchPreemptedError("Rerank preempted by newer search request")
                enc = tokenizer(
                    [pairs[i][0] for i in idxs],
                    [pairs[i][1] for i in idxs],
                    padding=True,
                    pad_to_multiple_of=pad_mult,
                    truncation=True,
                    max_length=max_length,
                    return_tensors="pt",
                )
                if is_cuda:
                    enc = {k: v.to(dev, non_blocking=True) for k, v in enc.items()}
                elif dev.type != "cpu":
                    enc = {k: v.to(dev) for k, v in enc.items()}
                logits = hf_model(**enc).logits.squeeze(-1).float().cpu().tolist()
                if isinstance(logits, float):
                    logits = [logits]
                for orig_i, val in zip(idxs, logits):
                    out[orig_i] = float(val)
        return out

    def start_loading_if_cached(self) -> bool:
        """Preload reranker at startup only when already present in local cache (never auto-download at boot)."""
        is_testing = os.getenv("SEMANTIX_TESTING", "").lower() in ("1", "true") or "pytest" in sys.modules
        if is_testing:
            return False
        preferred = device_manager.get_preferred_device()
        self.profile = resolve_model_profile(preferred)
        self.model_name = self._explicit_model_name or self.profile.reranker_model
        self.model_revision = reranker_load_options(self.model_name).get("revision")
        if is_model_cached(self.model_name, revision=self.model_revision):
            logger.info(
                "Reranker model %s (profile=%s, device=%s) found in local cache; preloading in background.",
                self.model_name,
                self.profile.name,
                preferred,
            )
            self.start_loading()
            return True
        logger.info(
            "Reranker model %s (profile=%s, device=%s) is not cached locally; "
            "deferring download until a balanced/high_quality search requires reranking.",
            self.model_name,
            self.profile.name,
            preferred,
        )
        return False

    def start_loading(self):
        is_testing = os.getenv("SEMANTIX_TESTING", "").lower() in ("1", "true") or "pytest" in sys.modules
        if is_testing:
            return
        with self._lock:
            if self._model is not None or self._loading or self._load_error is not None:
                return
            self._loading = True

        thread = threading.Thread(target=self._load_model, daemon=True)
        thread.start()

    def _load_model(self):
        try:
            target_device = device_manager.get_preferred_device()
            device_manager.configure_runtime(target_device)
            self.profile = resolve_model_profile(target_device)
            self.model_name = self._explicit_model_name or self.profile.reranker_model
            self.model_revision = reranker_load_options(self.model_name).get("revision")
            use_fp16 = target_device != "cpu" and self.profile.use_fp16_on_gpu
            cached = is_model_cached(self.model_name, revision=self.model_revision)
            logger.info(
                "%s reranker model: %s on %s (profile=%s, fp16=%s, source=%s)...",
                "Loading cached" if cached else "Downloading missing",
                self.model_name,
                target_device,
                self.profile.name,
                use_fp16,
                "local_cache" if cached else "huggingface_download",
            )
            try:
                opts = reranker_load_options(self.model_name, device=target_device, use_fp16=use_fp16)
                loaded_model = CrossEncoder(self.model_name, device=target_device, **opts)
                active_dev = target_device
                precision = "fp16" if use_fp16 else "fp32"
            except Exception as load_err:
                if target_device != "cpu":
                    logger.warning(
                        "Failed to initialize reranker on %s (%s). Falling back to CPU (fp32).",
                        target_device,
                        load_err,
                    )
                    if target_device.startswith("cuda") and torch.cuda.is_available():
                        torch.cuda.empty_cache()
                    cpu_opts = reranker_load_options(self.model_name, device="cpu", use_fp16=False)
                    loaded_model = CrossEncoder(self.model_name, device="cpu", **cpu_opts)
                    active_dev = "cpu"
                    precision = "fp32"
                    device_manager.mark_fallback("reranker", str(load_err))
                else:
                    raise

            hf_inner = getattr(loaded_model, "model", None)
            if isinstance(hf_inner, torch.nn.Module):
                hf_inner.eval()
                hf_inner.requires_grad_(False)

            onnx_session = None
            if active_dev == "cpu":
                backend = get_inference_backend()
                has_coreml = "CoreMLExecutionProvider" in get_available_ort_providers()
                if backend == "onnx" or (backend == "auto" and has_coreml):
                    req_threads = get_cpu_threads()
                    ort_threads = req_threads if req_threads > 0 else min(16, max(2, os.cpu_count() or 8))
                    loaded_ort = load_or_build_reranker_onnx_session(
                        loaded_model,
                        self.model_name,
                        revision=self.model_revision,
                        quantize_int8=cpu_int8_enabled(),
                        intra_threads=ort_threads,
                        prefer_coreml=has_coreml,
                    )
                    if loaded_ort is not None:
                        onnx_session, precision = loaded_ort
                if onnx_session is None and self._try_apply_cpu_ffn_int8(loaded_model):
                    precision = "int8_ffn"

            tokenizer = getattr(loaded_model, "tokenizer", None)
            max_length = getattr(loaded_model, "max_length", None) or RERANKER_MAX_LENGTH
            self._tokenizer = tokenizer
            self._max_length = max_length
            if onnx_session is not None and tokenizer is not None:
                # Release redundant PyTorch weights once ONNX session + standalone tokenizer are ready.
                self._model = None
                self._onnx_session = onnx_session
                self._cache_model_id = id(onnx_session)
                del loaded_model
                gc.collect()
            else:
                self._model = loaded_model
                self._onnx_session = onnx_session
                self._cache_model_id = id(loaded_model)
            self.active_device = active_dev
            self.precision = precision
            self._pair_cache.clear()
            self._load_error = None
            self.last_used_at = time.time()
            logger.info(
                "Reranker model loaded successfully on %s (%s, onnx=%s).",
                self.active_device,
                self.precision,
                self._onnx_session is not None,
            )
        except Exception as e:
            self._model = None
            self.active_device = None
            self.precision = "fp32"
            self._load_error = e
            logger.error("Failed to load reranker: %s", e)
        finally:
            self._loading = False

    @property
    def load_error(self) -> Optional[Exception]:
        return self._load_error

    @property
    def status(self) -> str:
        if self._loading:
            return "loading"
        if self._load_error is not None:
            return "error"
        return "ready" if self.is_ready else "not_loaded"

    @property
    def is_ready(self) -> bool:
        return (self._model is not None or self._onnx_session is not None) and not self._loading

    def unload_if_idle(self, idle_seconds: int) -> bool:
        """Unload reranker weights when idle beyond threshold to reclaim VRAM/RAM; reloads on demand."""
        if idle_seconds <= 0 or self._loading:
            return False
        with self._lock:
            if self._loading or (self._model is None and self._onnx_session is None):
                return False
            if self.last_used_at <= 0 or (time.time() - self.last_used_at) < idle_seconds:
                return False
            prev_dev = self.active_device
            self._model = None
            self._onnx_session = None
            self._tokenizer = None
            self.active_device = None
            self.precision = "fp32"
            self._pair_cache.clear()
            self._cache_model_id = 0
            gc.collect()
            if prev_dev and prev_dev.startswith("cuda") and torch.cuda.is_available():
                torch.cuda.empty_cache()
            logger.info(
                "Unloaded idle reranker model %s after %ds of inactivity (reclaimed %s memory).",
                self.model_name,
                idle_seconds,
                prev_dev or "host",
            )
            return True

    def predict_scores(
        self,
        query: str,
        texts: List[str],
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> Optional[List[float]]:
        """批量预测相关性原始 logits。带运行时 OOM 与计算异常自动降级回退。"""
        if not texts:
            return []
        return self.predict_pair_scores([[query, text] for text in texts], cancel_check=cancel_check)

    def predict_pair_scores(
        self,
        pairs: List[List[str]],
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> Optional[List[float]]:
        """批量预测任意 (query, passage) 对的相关性原始 logits。带运行时 OOM 与计算异常自动降级回退。"""
        if not pairs:
            return []
        if cancel_check is not None and cancel_check():
            raise SearchPreemptedError("Rerank preempted before acquiring model lock")
        if not self.is_ready:
            if not self._loading and self._model is None and self._onnx_session is None and self._load_error is None:
                self.start_loading()
            return None

        with self._lock:
            if cancel_check is not None and cancel_check():
                raise SearchPreemptedError("Rerank preempted after acquiring model lock")
            if (self._model is None and self._onnx_session is None) or self._loading:
                return None
            self.last_used_at = time.time()
            active_handle = self._onnx_session if self._onnx_session is not None else self._model
            model_id = id(active_handle)
            if self._cache_model_id != model_id:
                self._pair_cache.clear()
                self._cache_model_id = model_id

            results: List[Optional[float]] = [None] * len(pairs)
            missing_indices: List[int] = []
            missing_pairs: List[List[str]] = []
            for idx, pair in enumerate(pairs):
                key = (self.model_name, self.precision, pair[0], pair[1])
                cached_score = self._pair_cache.get(key)
                if cached_score is not None:
                    self._pair_cache.move_to_end(key)
                    results[idx] = cached_score
                else:
                    missing_indices.append(idx)
                    missing_pairs.append(pair)

            if not missing_pairs:
                return [float(s) for s in results]  # type: ignore[arg-type]

            use_direct = self._can_use_direct_forward()
            batch_size = 8
            computed: Optional[List[float]] = None
            full_recompute = False
            try:
                if self._onnx_session is not None and (self._tokenizer is not None or getattr(self._model, "tokenizer", None) is not None):
                    computed = self._predict_onnx(missing_pairs, cancel_check=cancel_check)
                elif use_direct:
                    computed = self._predict_direct(missing_pairs, cancel_check=cancel_check)
                else:
                    # CrossEncoder defaults to Sigmoid for a single label. The ranking
                    # normalizer owns that conversion, so both inference paths need logits.
                    try:
                        raw_scores = self._model.predict(
                            missing_pairs,
                            activation_fn=torch.nn.Identity(),
                            batch_size=batch_size,
                            show_progress_bar=False,
                        )
                    except TypeError:
                        # Compatible with minimal test doubles implementing predict(pairs, activation_fn=...)
                        raw_scores = self._model.predict(missing_pairs, activation_fn=torch.nn.Identity())
                    computed = [float(s) for s in raw_scores]
            except SearchPreemptedError:
                raise
            except (torch.cuda.OutOfMemoryError, RuntimeError) as e:
                if self.active_device and self.active_device != "cpu":
                    logger.warning(
                        "Error during reranker inference on %s (%s). Purging cache and falling back to CPU (fp32).",
                        self.active_device,
                        e,
                    )
                    if torch.cuda.is_available():
                        torch.cuda.empty_cache()
                    try:
                        if hasattr(self._model, "model"):
                            self._model.model = self._model.model.to("cpu")
                            if hasattr(self._model.model, "float"):
                                self._model.model = self._model.model.float()
                        self.active_device = "cpu"
                        self.precision = "fp32"
                        self._pair_cache.clear()
                        device_manager.mark_fallback("reranker", f"Runtime inference failure: {e}")
                        full_recompute = True
                        if use_direct:
                            computed = self._predict_direct(pairs, cancel_check=cancel_check)
                        else:
                            try:
                                raw_scores = self._model.predict(
                                    pairs,
                                    activation_fn=torch.nn.Identity(),
                                    batch_size=8,
                                    show_progress_bar=False,
                                )
                            except TypeError:
                                raw_scores = self._model.predict(pairs, activation_fn=torch.nn.Identity())
                            computed = [float(s) for s in raw_scores]
                    except Exception as cpu_error:
                        e = cpu_error
                        computed = None
                else:
                    computed = None

                if computed is None:
                    self._load_error = e
                    self._model = None
                    self.active_device = None
                    self.precision = "fp32"
                    self._pair_cache.clear()
                    self._cache_model_id = 0
                    logger.error("Reranker inference unavailable: %s", e)
                    return None

            target_indices = list(range(len(pairs))) if full_recompute else missing_indices
            target_pairs = pairs if full_recompute else missing_pairs
            if len(computed) != len(target_pairs):
                return computed

            for idx, pair, score in zip(target_indices, target_pairs, computed):
                results[idx] = score
                key = (self.model_name, self.precision, pair[0], pair[1])
                self._pair_cache[key] = score
                self._pair_cache.move_to_end(key)
                while len(self._pair_cache) > RERANK_PAIR_CACHE_MAX:
                    self._pair_cache.popitem(last=False)

            return [float(s) for s in results]  # type: ignore[arg-type]


# 默认单例
reranker_service = RerankerService()
