import gc
import os
import sys
import logging
import threading
import time
from collections import OrderedDict
from typing import Any, List, Optional, Tuple
import numpy as np
import torch
from sentence_transformers import SentenceTransformer
from services.device_service import device_manager
from services.onnx_runtime import (
    get_available_ort_providers,
    load_or_build_embedding_onnx_session,
    normalize_rows_np,
)
from config.model_config import (
    get_cpu_threads,
    get_inference_backend,
    resolve_model_profile,
    embedding_load_options,
    is_model_cached,
)

logger = logging.getLogger("semantix")

QUERY_EMBED_CACHE_MAX = 256


class EmbeddingService:
    """
    负责文本向量生成服务。
    依据硬件与配置自动选择模型 Profile（GPU: bge-m3 FP16 1024d；CPU: bge-small-zh-v1.5 512d），
    支持 GPU 优先加速与 CPU FP32 安全回退。
    """

    def __init__(self, model_name: Optional[str] = None):
        preferred = device_manager.get_preferred_device()
        self.profile = resolve_model_profile(preferred)
        self._explicit_model_name = model_name
        self.model_name = model_name or self.profile.embedding_model
        self.profile_name = self.profile.name
        self.profile_version = self.profile.profile_version
        self.configured_dim = self.profile.embedding_dim
        self.query_prefix = self.profile.embedding_query_prefix
        self._model: Optional[SentenceTransformer] = None
        self._embedding_dim: Optional[int] = None
        self.active_device: Optional[str] = None
        self.precision: str = "fp32"
        self._loading = False
        self._load_error: Optional[Exception] = None
        self._load_done_event = threading.Event()
        self._load_done_event.set()
        self._lock = threading.Lock()
        self._priority_lock = threading.Lock()
        self._priority_cond = threading.Condition(self._lock)
        self._pending_queries: int = 0
        self._query_cache: OrderedDict[Tuple[str, str, str], List[float]] = OrderedDict()
        self._direct_pooling_mode: Optional[str] = None
        self._direct_do_lower_case: bool = False
        self._onnx_session: Optional[Any] = None
        self._tokenizer: Optional[Any] = None
        self._max_seq_length: int = 512

        is_testing = os.getenv("SEMANTIX_TESTING", "").lower() in ("1", "true") or "pytest" in sys.modules
        if not is_testing:
            self._start_async_load()

    def _start_async_load(self):
        self._loading = True
        self._load_done_event.clear()
        thread = threading.Thread(target=self._load_model, daemon=True)
        thread.start()

    def _detect_direct_pooling_mode(self) -> Optional[str]:
        """Detect whether self._model supports zero-overhead direct Transformer forward (CLS or mean pooling)."""
        model = self._model
        if model is None or not hasattr(model, "tokenizer"):
            return None
        try:
            modules = list(model)
            if len(modules) < 2 or len(modules) > 3:
                return None
            if not hasattr(modules[0], "auto_model") or not hasattr(modules[1], "get_pooling_mode_str"):
                return None
            if len(modules) == 3 and modules[2].__class__.__name__ != "Normalize":
                return None
            mode = modules[1].get_pooling_mode_str()
            if mode in ("cls", "mean"):
                return mode
        except Exception:
            return None
        return None

    def _encode_onnx(self, texts: List[str], batch_size: int) -> List[List[float]]:
        """Run fused ONNX Runtime embedding session with L2 normalization (cos=1.0000 vs PyTorch)."""
        tokenizer = self._tokenizer or getattr(self._model, "tokenizer", None)
        max_len = self._max_seq_length or getattr(self._model, "max_seq_length", 512) or 512
        n = len(texts)
        order = list(range(n)) if n <= batch_size else sorted(range(n), key=lambda i: len(texts[i]))
        do_lower = self._direct_do_lower_case
        results: List[Optional[List[float]]] = [None] * n
        for start in range(0, n, batch_size):
            idxs = order[start : start + batch_size]
            batch_texts = [texts[i].lower() for i in idxs] if do_lower else [texts[i] for i in idxs]
            enc = tokenizer(
                batch_texts,
                padding=len(batch_texts) > 1,
                truncation=True,
                max_length=max_len,
                return_tensors="np",
            )
            raw = self._onnx_session.run(
                None,
                {
                    "input_ids": enc["input_ids"].astype(np.int64),
                    "attention_mask": enc["attention_mask"].astype(np.int64),
                },
            )[0]
            vecs = normalize_rows_np(raw).tolist()
            for orig_idx, vec in zip(idxs, vecs):
                results[orig_idx] = vec
        return [r if r is not None else [] for r in results]

    def _encode_direct(self, texts: List[str], batch_size: int) -> List[List[float]]:
        """Direct tokenized forward + pooling + L2 normalize under torch.inference_mode."""
        model = self._model
        auto_model = model[0].auto_model
        tokenizer = model.tokenizer
        max_len = getattr(model, "max_seq_length", 512) or 512
        dev = next(auto_model.parameters()).device
        is_cuda = dev.type == "cuda"
        pad_mult = 8 if is_cuda else None
        mode = self._direct_pooling_mode

        n = len(texts)
        if n <= batch_size:
            order = list(range(n))
        else:
            order = sorted(range(n), key=lambda i: len(texts[i]))

        do_lower = self._direct_do_lower_case
        results: List[Optional[List[float]]] = [None] * n
        with torch.inference_mode():
            for start in range(0, n, batch_size):
                idxs = order[start : start + batch_size]
                batch_texts = [texts[i].lower() for i in idxs] if do_lower else [texts[i] for i in idxs]
                enc = tokenizer(
                    batch_texts,
                    padding=len(batch_texts) > 1 or is_cuda,
                    pad_to_multiple_of=pad_mult,
                    truncation=True,
                    max_length=max_len,
                    return_tensors="pt",
                )
                if is_cuda:
                    enc = {k: v.to(dev, non_blocking=True) for k, v in enc.items()}
                elif dev.type != "cpu":
                    enc = {k: v.to(dev) for k, v in enc.items()}

                token_embeddings = auto_model(**enc).last_hidden_state
                if mode == "cls":
                    pooled = token_embeddings[:, 0]
                else:
                    mask = enc["attention_mask"].unsqueeze(-1).to(token_embeddings.dtype)
                    denom = mask.sum(dim=1).clamp(min=1e-9)
                    pooled = (token_embeddings * mask).sum(dim=1) / denom

                normalized = torch.nn.functional.normalize(pooled.float(), p=2, dim=-1)
                vecs = normalized.cpu().tolist()
                for orig_idx, vec in zip(idxs, vecs):
                    results[orig_idx] = vec
        return [r if r is not None else [] for r in results]

    def _load_model(self):
        try:
            target_device = device_manager.get_preferred_device()
            device_manager.configure_runtime(target_device)
            self.profile = resolve_model_profile(target_device)
            if not self._model:
                self.model_name = self._explicit_model_name or self.profile.embedding_model
                self.profile_name = self.profile.name
                self.profile_version = self.profile.profile_version
                self.configured_dim = self.profile.embedding_dim
                self.query_prefix = self.profile.embedding_query_prefix
            self._query_cache.clear()
            self._direct_pooling_mode = None
            self._onnx_session = None

            use_fp16 = target_device != "cpu" and self.profile.use_fp16_on_gpu
            cached = is_model_cached(self.model_name)
            if self.profile.name == "gpu_m3" and target_device == "cpu":
                logger.warning(
                    "Model profile 'gpu_m3' is active on CPU (requested via SEMANTIX_MODEL_PROFILE=gpu_m3); "
                    "switch to 'auto' or 'cpu_light' for lightweight CPU models."
                )
            logger.info(
                "%s: %s on %s (profile=%s, fp16=%s, source=%s)...",
                "Loading embedding model (cached)" if cached else "Downloading missing embedding model",
                self.model_name,
                target_device,
                self.profile_version,
                use_fp16,
                "local_cache" if cached else "huggingface_download",
            )
            try:
                opts = embedding_load_options(self.model_name, device=target_device, use_fp16=use_fp16)
                self._model = SentenceTransformer(self.model_name, device=target_device, **opts)
                self.active_device = target_device
                self.precision = "fp16" if use_fp16 else "fp32"
            except Exception as load_err:
                if target_device != "cpu":
                    logger.warning(
                        "Failed to initialize embedding model on %s (%s). Falling back to CPU (fp32).",
                        target_device,
                        load_err,
                    )
                    if target_device.startswith("cuda") and torch.cuda.is_available():
                        torch.cuda.empty_cache()
                    cpu_opts = embedding_load_options(self.model_name, device="cpu", use_fp16=False)
                    self._model = SentenceTransformer(self.model_name, device="cpu", **cpu_opts)
                    self.active_device = "cpu"
                    self.precision = "fp32"
                    device_manager.mark_fallback("embedding", str(load_err))
                else:
                    raise

            self._embedding_dim = self._model.get_sentence_embedding_dimension()
            self.configured_dim = self._embedding_dim or self.configured_dim
            self._tokenizer = getattr(self._model, "tokenizer", None)
            self._max_seq_length = getattr(self._model, "max_seq_length", 512) or 512
            self._direct_pooling_mode = self._detect_direct_pooling_mode()
            self._direct_do_lower_case = bool(
                self._direct_pooling_mode is not None
                and getattr(self._model[0], "do_lower_case", False)
            )
            if self._direct_pooling_mode is not None:
                auto_model = self._model[0].auto_model
                auto_model.eval()
                auto_model.requires_grad_(False)
                backend = get_inference_backend()
                if self.active_device == "cpu" and backend in ("auto", "onnx"):
                    req_threads = get_cpu_threads()
                    ort_threads = req_threads if req_threads > 0 else min(8, max(2, os.cpu_count() or 4))
                    prefer_coreml = "CoreMLExecutionProvider" in get_available_ort_providers()
                    sess = load_or_build_embedding_onnx_session(
                        self._model,
                        self.model_name,
                        self._direct_pooling_mode,
                        intra_threads=ort_threads,
                        prefer_coreml=prefer_coreml,
                    )
                    if sess is not None and self._tokenizer is not None:
                        self._onnx_session = sess
                        self.precision = "onnx_fp32"
                        # Release redundant PyTorch weights once ONNX session + standalone tokenizer are ready.
                        self._model = None
                        gc.collect()
            self._load_error = None
            logger.info(
                "Embedding model loaded on %s (%s, direct=%s, onnx=%s). Dimension: %s",
                self.active_device,
                self.precision,
                self._direct_pooling_mode or "fallback",
                self._onnx_session is not None,
                self._embedding_dim,
            )
        except Exception as e:
            self._load_error = e
            logger.error("Failed to load embedding model: %s", e)
        finally:
            self._loading = False
            self._load_done_event.set()

    @property
    def load_error(self) -> Optional[Exception]:
        return self._load_error

    @property
    def is_ready(self) -> bool:
        return (self._model is not None or self._onnx_session is not None) and not self._loading

    @property
    def embedding_dim(self) -> int:
        self._wait_for_load()
        if self._model is None and self._onnx_session is None:
            raise RuntimeError(f"Model not loaded: {self._load_error}")
        return self._embedding_dim or self.configured_dim

    def _wait_for_load(self, timeout: float = 60.0):
        if self._loading:
            self._load_done_event.wait(timeout=timeout)

    def _encode_locked(self, texts: List[str]) -> List[List[float]]:
        if self._model is None and self._onnx_session is None:
            raise RuntimeError(f"Model not available: {self._load_error}")
        batch_size = 64 if (self.active_device and self.active_device != "cpu") else 32
        try:
            if self._onnx_session is not None:
                return self._encode_onnx(texts, batch_size=batch_size)
            if self._direct_pooling_mode is not None:
                return self._encode_direct(texts, batch_size=batch_size)
            embeddings = self._model.encode(
                texts,
                normalize_embeddings=True,
                batch_size=batch_size,
                show_progress_bar=False,
            )
            return embeddings.tolist()
        except (torch.cuda.OutOfMemoryError, RuntimeError) as e:
            if self.active_device and self.active_device != "cpu" and self._model is not None:
                logger.warning(
                    "Error during embedding encode on %s (%s). Purging cache and falling back to CPU (fp32).",
                    self.active_device,
                    e,
                )
                if torch.cuda.is_available():
                    torch.cuda.empty_cache()
                self._model = self._model.to("cpu")
                if hasattr(self._model, "float"):
                    self._model = self._model.float()
                self.active_device = "cpu"
                self.precision = "fp32"
                self._query_cache.clear()
                device_manager.mark_fallback("embedding", f"Runtime inference failure: {e}")
                if self._direct_pooling_mode is not None:
                    return self._encode_direct(texts, batch_size=32)
                embeddings = self._model.encode(
                    texts,
                    normalize_embeddings=True,
                    batch_size=32,
                    show_progress_bar=False,
                )
                return embeddings.tolist()
            raise

    def encode(self, texts: List[str], priority: str = "normal") -> List[List[float]]:
        """通用文本批量向量化：保持 GPU/CPU 满血批大小与长度分桶，同时支持交互查询优先插队让锁"""
        if not texts:
            return []
        self._wait_for_load()
        if priority == "high":
            # Increment before contending for self._lock so in-flight batch workers yield on the next slice.
            with self._priority_lock:
                self._pending_queries += 1
            try:
                with self._priority_cond:
                    return self._encode_locked(texts)
            finally:
                with self._priority_lock:
                    self._pending_queries -= 1
                    remaining = self._pending_queries
                if remaining == 0:
                    with self._priority_cond:
                        self._priority_cond.notify_all()

        # Align outer slice size with device native batch size so GPU/CPU throughput and length bucketing stay intact.
        slice_size = 64 if (self.active_device and self.active_device != "cpu") else 32
        if len(texts) <= slice_size:
            with self._priority_cond:
                while self._pending_queries > 0:
                    self._priority_cond.wait(timeout=0.5)
                return self._encode_locked(texts)

        # Preserve cross-document length bucketing across slices to minimize padding waste.
        order = sorted(range(len(texts)), key=lambda i: len(texts[i]))
        results: List[Optional[List[float]]] = [None] * len(texts)
        for start in range(0, len(order), slice_size):
            idxs = order[start : start + slice_size]
            chunk = [texts[i] for i in idxs]
            with self._priority_cond:
                while self._pending_queries > 0:
                    self._priority_cond.wait(timeout=0.5)
                vecs = self._encode_locked(chunk)
            for orig_idx, vec in zip(idxs, vecs):
                results[orig_idx] = vec
        return [r if r is not None else [] for r in results]

    def _format_query(self, query: str) -> str:
        cleaned = query.strip()
        return f"{self.query_prefix}{cleaned}" if self.query_prefix else cleaned

    def encode_query(self, query: str) -> List[float]:
        """按当前模型 Profile 要求生成单句查询向量（带 LRU 缓存）"""
        prefix_query = self._format_query(query)
        cache_key = (self.model_name, self.precision, prefix_query)
        with self._lock:
            cached = self._query_cache.get(cache_key)
            if cached is not None:
                self._query_cache.move_to_end(cache_key)
                return list(cached)
        try:
            vec = self.encode([prefix_query], priority="high")[0]
        except TypeError:
            vec = self.encode([prefix_query])[0]
        with self._lock:
            final_key = (self.model_name, self.precision, prefix_query)
            self._query_cache[final_key] = list(vec)
            self._query_cache.move_to_end(final_key)
            while len(self._query_cache) > QUERY_EMBED_CACHE_MAX:
                self._query_cache.popitem(last=False)
        return vec

    def encode_queries(self, queries: List[str]) -> List[List[float]]:
        """批量生成查询向量，命中 LRU 缓存的直接复用，未命中项单次合并推理"""
        if not queries:
            return []
        formatted = [self._format_query(q) for q in queries]
        results: List[Optional[List[float]]] = [None] * len(formatted)
        missing_indices: List[int] = []
        missing_texts: List[str] = []
        with self._lock:
            for idx, pq in enumerate(formatted):
                key = (self.model_name, self.precision, pq)
                cached = self._query_cache.get(key)
                if cached is not None:
                    self._query_cache.move_to_end(key)
                    results[idx] = list(cached)
                else:
                    missing_indices.append(idx)
                    missing_texts.append(pq)
        if missing_texts:
            try:
                computed = self.encode(missing_texts, priority="high")
            except TypeError:
                computed = self.encode(missing_texts)
            with self._lock:
                for idx, pq, vec in zip(missing_indices, missing_texts, computed):
                    results[idx] = vec
                    key = (self.model_name, self.precision, pq)
                    self._query_cache[key] = list(vec)
                    self._query_cache.move_to_end(key)
                    while len(self._query_cache) > QUERY_EMBED_CACHE_MAX:
                        self._query_cache.popitem(last=False)
        return [r if r is not None else [] for r in results]


# 默认单例
embedding_service = EmbeddingService()
