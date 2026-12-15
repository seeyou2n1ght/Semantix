"""Shared model profiles, identity, and inference bounds (SSOT)."""
from dataclasses import dataclass
import os
from typing import Any, Dict, Optional

GPU_M3_EMBEDDING_MODEL = "BAAI/bge-m3"
CPU_LIGHT_EMBEDDING_MODEL = "BAAI/bge-small-zh-v1.5"
BGE_ZH_QUERY_PREFIX = "为这个句子生成表示以用于检索相关文章："

DEFAULT_RERANKER_MODEL = "BAAI/bge-reranker-v2-m3"
LEGACY_RERANKER_MODEL = "BAAI/bge-reranker-base"
DEFAULT_RERANKER_REVISION = "953dc6f6f85a1b2dbfca4c34a2796e7dde08d41e"
RERANKER_MAX_LENGTH = 512

ALLOWED_EMBEDDING_MODELS = {
    GPU_M3_EMBEDDING_MODEL: (1024, ""),
    CPU_LIGHT_EMBEDDING_MODEL: (512, BGE_ZH_QUERY_PREFIX),
}
ALLOWED_RERANKER_MODELS = {DEFAULT_RERANKER_MODEL, LEGACY_RERANKER_MODEL}
ALLOWED_PROFILES = {"auto", "gpu_m3", "cpu_light"}


@dataclass(frozen=True)
class ModelProfile:
    name: str
    embedding_model: str
    embedding_dim: int
    embedding_query_prefix: str
    reranker_model: str
    use_fp16_on_gpu: bool

    @property
    def profile_version(self) -> str:
        short_embed = self.embedding_model.split("/")[-1]
        return f"{self.name}:{short_embed}:{self.embedding_dim}:v2"


GPU_M3_PROFILE = ModelProfile(
    name="gpu_m3",
    embedding_model=GPU_M3_EMBEDDING_MODEL,
    embedding_dim=1024,
    embedding_query_prefix="",
    reranker_model=DEFAULT_RERANKER_MODEL,
    use_fp16_on_gpu=True,
)

CPU_LIGHT_PROFILE = ModelProfile(
    name="cpu_light",
    embedding_model=CPU_LIGHT_EMBEDDING_MODEL,
    embedding_dim=512,
    embedding_query_prefix=BGE_ZH_QUERY_PREFIX,
    reranker_model=LEGACY_RERANKER_MODEL,
    use_fp16_on_gpu=False,
)


def get_requested_profile_name() -> str:
    raw = os.getenv("SEMANTIX_MODEL_PROFILE", "auto").strip().lower() or "auto"
    if raw not in ALLOWED_PROFILES:
        raise ValueError("SEMANTIX_MODEL_PROFILE must be auto, gpu_m3, or cpu_light")
    return raw


def use_fp16_enabled() -> bool:
    raw = os.getenv("SEMANTIX_USE_FP16", "1").strip().lower()
    return raw not in {"0", "false", "no", "off"}


def resolve_model_profile(preferred_device: str = "cpu") -> ModelProfile:
    requested = get_requested_profile_name()
    if requested == "gpu_m3":
        base = GPU_M3_PROFILE
    elif requested == "cpu_light":
        base = CPU_LIGHT_PROFILE
    else:
        base = GPU_M3_PROFILE if preferred_device and preferred_device != "cpu" else CPU_LIGHT_PROFILE

    embed_override = os.getenv("SEMANTIX_EMBEDDING_MODEL", "").strip()
    rerank_override = os.getenv("SEMANTIX_RERANKER_MODEL", "").strip()

    embedding_model = base.embedding_model
    embedding_dim = base.embedding_dim
    embedding_query_prefix = base.embedding_query_prefix
    if embed_override:
        if embed_override not in ALLOWED_EMBEDDING_MODELS:
            raise ValueError(
                "SEMANTIX_EMBEDDING_MODEL must be BAAI/bge-m3 or BAAI/bge-small-zh-v1.5"
            )
        embedding_model = embed_override
        embedding_dim, embedding_query_prefix = ALLOWED_EMBEDDING_MODELS[embed_override]

    reranker_model = base.reranker_model
    if rerank_override:
        if rerank_override not in ALLOWED_RERANKER_MODELS:
            raise ValueError(
                "SEMANTIX_RERANKER_MODEL must be BAAI/bge-reranker-v2-m3 or BAAI/bge-reranker-base"
            )
        reranker_model = rerank_override

    return ModelProfile(
        name=base.name,
        embedding_model=embedding_model,
        embedding_dim=embedding_dim,
        embedding_query_prefix=embedding_query_prefix,
        reranker_model=reranker_model,
        use_fp16_on_gpu=base.use_fp16_on_gpu and use_fp16_enabled(),
    )


def get_embedding_model(preferred_device: str = "cpu") -> str:
    return resolve_model_profile(preferred_device).embedding_model


def get_reranker_model(preferred_device: Optional[str] = None) -> str:
    override = os.getenv("SEMANTIX_RERANKER_MODEL", "").strip()
    if override:
        if override not in ALLOWED_RERANKER_MODELS:
            raise ValueError(
                "SEMANTIX_RERANKER_MODEL must be BAAI/bge-reranker-v2-m3 or BAAI/bge-reranker-base"
            )
        return override
    if preferred_device is None:
        requested = get_requested_profile_name()
        if requested == "cpu_light":
            return LEGACY_RERANKER_MODEL
        return DEFAULT_RERANKER_MODEL
    return resolve_model_profile(preferred_device).reranker_model


def embedding_load_options(model: str, device: str = "cpu", use_fp16: bool = False) -> Dict[str, Any]:
    options: Dict[str, Any] = {"trust_remote_code": False}
    model_kwargs: Dict[str, Any] = {}
    if device != "cpu" and use_fp16:
        import torch
        model_kwargs["torch_dtype"] = torch.float16
    if model_kwargs:
        options["model_kwargs"] = model_kwargs
    return options


def reranker_load_options(model: str, device: str = "cpu", use_fp16: bool = False) -> Dict[str, Any]:
    options: Dict[str, Any] = {"max_length": RERANKER_MAX_LENGTH, "trust_remote_code": False}
    model_kwargs: Dict[str, Any] = {}
    if model == DEFAULT_RERANKER_MODEL:
        options["revision"] = DEFAULT_RERANKER_REVISION
        model_kwargs["use_safetensors"] = True
    if device != "cpu" and use_fp16:
        import torch
        model_kwargs["torch_dtype"] = torch.float16
    if model_kwargs:
        options["model_kwargs"] = model_kwargs
    return options
