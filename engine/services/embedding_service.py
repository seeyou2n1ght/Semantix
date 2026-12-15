import os
import sys
import logging
import threading
import time
from typing import List, Optional
import torch
from sentence_transformers import SentenceTransformer
from services.device_service import device_manager
from config.model_config import (
    BGE_ZH_QUERY_PREFIX,
    resolve_model_profile,
    embedding_load_options,
)

logger = logging.getLogger("semantix")

BGE_QUERY_PREFIX = BGE_ZH_QUERY_PREFIX


class EmbeddingService:
    """
    负责文本向量生成服务。
    依据硬件与配置自动选择模型 Profile（GPU: bge-m3 FP16 1024d；CPU: bge-small-zh-v1.5 512d），
    支持 GPU 优先加速与 CPU FP32 安全回退。
    """

    def __init__(self, model_name: Optional[str] = None):
        preferred = device_manager.get_preferred_device()
        self.profile = resolve_model_profile(preferred)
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
        self._lock = threading.Lock()

        is_testing = os.getenv("SEMANTIX_TESTING", "").lower() in ("1", "true") or "pytest" in sys.modules
        if not is_testing:
            self._start_async_load()

    def _start_async_load(self):
        self._loading = True
        thread = threading.Thread(target=self._load_model, daemon=True)
        thread.start()

    def _load_model(self):
        try:
            target_device = device_manager.get_preferred_device()
            self.profile = resolve_model_profile(target_device)
            if not self._model:
                self.model_name = self.profile.embedding_model
                self.profile_name = self.profile.name
                self.profile_version = self.profile.profile_version
                self.configured_dim = self.profile.embedding_dim
                self.query_prefix = self.profile.embedding_query_prefix

            use_fp16 = target_device != "cpu" and self.profile.use_fp16_on_gpu
            logger.info(
                "Loading embedding model: %s on %s (profile: %s, fp16=%s)...",
                self.model_name,
                target_device,
                self.profile_version,
                use_fp16,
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
            self._load_error = None
            logger.info(
                "Embedding model loaded on %s (%s). Dimension: %s",
                self.active_device,
                self.precision,
                self._embedding_dim,
            )
        except Exception as e:
            self._load_error = e
            logger.error("Failed to load embedding model: %s", e)
        finally:
            self._loading = False

    @property
    def load_error(self) -> Optional[Exception]:
        return self._load_error

    @property
    def is_ready(self) -> bool:
        return self._model is not None and not self._loading

    @property
    def embedding_dim(self) -> int:
        self._wait_for_load()
        if self._model is None:
            raise RuntimeError(f"Model not loaded: {self._load_error}")
        return self._embedding_dim or self.configured_dim

    def _wait_for_load(self, timeout: float = 60.0):
        start = time.time()
        while self._loading and (time.time() - start) < timeout:
            time.sleep(0.1)

    def encode(self, texts: List[str]) -> List[List[float]]:
        """通用文本批量向量化，带运行态显存溢出与设备异常自愈回退"""
        if not texts:
            return []
        self._wait_for_load()
        if self._model is None:
            raise RuntimeError(f"Model not available: {self._load_error}")
        try:
            embeddings = self._model.encode(texts, normalize_embeddings=True)
            return embeddings.tolist()
        except (torch.cuda.OutOfMemoryError, RuntimeError) as e:
            if self.active_device and self.active_device != "cpu":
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
                device_manager.mark_fallback("embedding", f"Runtime inference failure: {e}")
                embeddings = self._model.encode(texts, normalize_embeddings=True)
                return embeddings.tolist()
            raise

    def encode_query(self, query: str) -> List[float]:
        """按当前模型 Profile 要求生成单句查询向量"""
        cleaned = query.strip()
        prefix_query = f"{self.query_prefix}{cleaned}" if self.query_prefix else cleaned
        return self.encode([prefix_query])[0]


# 默认单例
embedding_service = EmbeddingService()
EMBEDDING_PROFILE_VERSION = embedding_service.profile_version
