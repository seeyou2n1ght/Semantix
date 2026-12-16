import os
import sys
import logging
import threading
from typing import List, Optional
import torch
from sentence_transformers import CrossEncoder
from services.device_service import device_manager
from config.model_config import (
    get_reranker_model,
    resolve_model_profile,
    reranker_load_options,
    is_model_cached,
)

logger = logging.getLogger("semantix")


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
                self._model = CrossEncoder(self.model_name, device=target_device, **opts)
                self.active_device = target_device
                self.precision = "fp16" if use_fp16 else "fp32"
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
                    self._model = CrossEncoder(self.model_name, device="cpu", **cpu_opts)
                    self.active_device = "cpu"
                    self.precision = "fp32"
                    device_manager.mark_fallback("reranker", str(load_err))
                else:
                    raise

            self._load_error = None
            logger.info("Reranker model loaded successfully on %s (%s).", self.active_device, self.precision)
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
        return self._model is not None and not self._loading

    def predict_scores(self, query: str, texts: List[str]) -> Optional[List[float]]:
        """批量预测相关性原始 logits。带运行时 OOM 与计算异常自动降级回退。"""
        if not texts:
            return []
        return self.predict_pair_scores([[query, text] for text in texts])

    def predict_pair_scores(self, pairs: List[List[str]]) -> Optional[List[float]]:
        """批量预测任意 (query, passage) 对的相关性原始 logits。带运行时 OOM 与计算异常自动降级回退。"""
        if not pairs:
            return []
        if not self.is_ready:
            if not self._loading and self._model is None and self._load_error is None:
                self.start_loading()
            return None

        with self._lock:
            if self._model is None or self._loading:
                return None
            # Small batch size (8) lets CrossEncoder length-bucket and avoid padding short passages to max_length
            batch_size = 8
            try:
                # CrossEncoder defaults to Sigmoid for a single label. The ranking
                # normalizer owns that conversion, so both inference paths need logits.
                try:
                    raw_scores = self._model.predict(
                        pairs,
                        activation_fn=torch.nn.Identity(),
                        batch_size=batch_size,
                        show_progress_bar=False,
                    )
                except TypeError:
                    # Compatible with minimal test doubles implementing predict(pairs, activation_fn=...)
                    raw_scores = self._model.predict(pairs, activation_fn=torch.nn.Identity())
                return [float(s) for s in raw_scores]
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
                        device_manager.mark_fallback("reranker", f"Runtime inference failure: {e}")
                        try:
                            raw_scores = self._model.predict(
                                pairs,
                                activation_fn=torch.nn.Identity(),
                                batch_size=8,
                                show_progress_bar=False,
                            )
                        except TypeError:
                            raw_scores = self._model.predict(pairs, activation_fn=torch.nn.Identity())
                        return [float(s) for s in raw_scores]
                    except Exception as cpu_error:
                        e = cpu_error
                self._load_error = e
                self._model = None
                self.active_device = None
                self.precision = "fp32"
                logger.error("Reranker inference unavailable: %s", e)
                return None


# 默认单例
reranker_service = RerankerService()
