"""Shared model profiles, cache paths, identity, and inference bounds (SSOT)."""
from dataclasses import dataclass
import os
from pathlib import Path
from typing import Any, Dict, Optional

_ENGINE_ROOT = Path(__file__).resolve().parents[1]


def get_models_root_dir() -> Path:
    """Return the root directory for local model & ONNX caches (default: engine/models)."""
    raw = os.getenv("SEMANTIX_MODELS_DIR", "").strip()
    base = Path(raw).expanduser() if raw else (_ENGINE_ROOT / "models")
    base.mkdir(parents=True, exist_ok=True)
    return base


def get_hf_cache_dir() -> Path:
    """Return the HuggingFace Hub cache directory under engine/models/hub."""
    hub_dir = get_models_root_dir() / "hub"
    hub_dir.mkdir(parents=True, exist_ok=True)
    return hub_dir


def get_onnx_cache_dir() -> Path:
    """Return the ONNX Runtime fused graph cache directory under engine/models/onnx."""
    onnx_dir = get_models_root_dir() / "onnx"
    onnx_dir.mkdir(parents=True, exist_ok=True)
    return onnx_dir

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
        return f"{self.name}:{short_embed}:{self.embedding_dim}:v1"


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


def cpu_int8_enabled() -> bool:
    """Enable FFN-only dynamic INT8 quantization for CPU rerankers by default."""
    raw = os.getenv("SEMANTIX_CPU_INT8", "1").strip().lower()
    return raw not in {"0", "false", "no", "off"}


ALLOWED_INFERENCE_BACKENDS = {"auto", "onnx", "torch"}


def get_inference_backend() -> str:
    """Return requested inference backend: auto, onnx, or torch."""
    raw = os.getenv("SEMANTIX_INFERENCE_BACKEND", "auto").strip().lower() or "auto"
    if raw not in ALLOWED_INFERENCE_BACKENDS:
        raise ValueError("SEMANTIX_INFERENCE_BACKEND must be auto, onnx, or torch")
    return raw


def get_cpu_threads() -> int:
    """Return requested CPU intra-op thread count (0 = automatic)."""
    raw = os.getenv("SEMANTIX_CPU_THREADS", "0").strip()
    if not raw:
        return 0
    try:
        value = int(raw)
        return max(0, value)
    except ValueError:
        return 0


def get_idle_unload_seconds() -> int:
    """Return idle threshold in seconds before unloading the reranker to reclaim RAM/VRAM (0 = disabled)."""
    raw = os.getenv("SEMANTIX_IDLE_UNLOAD_SECONDS", "0").strip()
    if not raw:
        return 0
    try:
        value = int(raw)
        return max(0, value)
    except ValueError:
        return 0


def resolve_model_profile(preferred_device: str = "cpu") -> ModelProfile:
    requested = get_requested_profile_name()
    if requested == "gpu_m3":
        base = GPU_M3_PROFILE
    elif requested == "cpu_light":
        base = CPU_LIGHT_PROFILE
    else:
        is_cuda = bool(preferred_device and preferred_device.startswith("cuda"))
        base = GPU_M3_PROFILE if is_cuda else CPU_LIGHT_PROFILE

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
    return resolve_model_profile(preferred_device or "cpu").reranker_model


_WEIGHT_CANDIDATE_FILES = (
    "model.safetensors",
    "pytorch_model.bin",
    "model.safetensors.index.json",
    "pytorch_model.bin.index.json",
)


def is_model_cached(model_name: str, revision: Optional[str] = None) -> bool:
    """Return True if a model's config and weights exist locally without making network calls."""
    if not model_name:
        return False
    if os.path.isdir(model_name):
        return True
    try:
        from huggingface_hub import try_to_load_from_cache

        cache_dir = str(get_hf_cache_dir())
        config_path = try_to_load_from_cache(
            repo_id=model_name,
            filename="config.json",
            revision=revision,
            cache_dir=cache_dir,
        )
        if not isinstance(config_path, str) or not os.path.isfile(config_path):
            return False
        for weight_file in _WEIGHT_CANDIDATE_FILES:
            weight_path = try_to_load_from_cache(
                repo_id=model_name,
                filename=weight_file,
                revision=revision,
                cache_dir=cache_dir,
            )
            if isinstance(weight_path, str) and os.path.isfile(weight_path):
                return True
        return False
    except Exception:
        return False


def embedding_load_options(model: str, device: str = "cpu", use_fp16: bool = False) -> Dict[str, Any]:
    options: Dict[str, Any] = {
        "trust_remote_code": False,
        "cache_folder": str(get_hf_cache_dir()),
    }
    model_kwargs: Dict[str, Any] = {}
    if device != "cpu" and use_fp16:
        import torch
        model_kwargs["torch_dtype"] = torch.float16
    if model_kwargs:
        options["model_kwargs"] = model_kwargs
    return options


def reranker_load_options(model: str, device: str = "cpu", use_fp16: bool = False) -> Dict[str, Any]:
    options: Dict[str, Any] = {
        "max_length": RERANKER_MAX_LENGTH,
        "trust_remote_code": False,
        "cache_folder": str(get_hf_cache_dir()),
    }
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
