"""Persistent ONNX Runtime export, graph-fusion, quantization, and session loader."""
import hashlib
import logging
import os
import tempfile
import warnings
from pathlib import Path
from typing import Any, List, Optional, Tuple

import numpy as np
import torch

logger = logging.getLogger("semantix")

_ONNX_SCHEMA_TAG = "v1"


def is_onnxruntime_available() -> bool:
    try:
        import onnxruntime  # noqa: F401
        return True
    except ImportError:
        return False


def get_available_ort_providers() -> List[str]:
    try:
        import onnxruntime as ort
        return list(ort.get_available_providers())
    except Exception:
        return []


def get_onnx_cache_dir() -> Path:
    base = Path(os.path.expanduser("~")) / ".cache" / "semantix" / "onnx"
    base.mkdir(parents=True, exist_ok=True)
    return base


def _cache_file_path(model_name: str, variant: str, revision: Optional[str] = None) -> Path:
    safe_name = model_name.replace("/", "_").replace("\\", "_").replace(":", "_")
    key = hashlib.sha256(f"{model_name}|{revision or ''}|{variant}|{_ONNX_SCHEMA_TAG}".encode("utf-8")).hexdigest()[:12]
    return get_onnx_cache_dir() / f"{safe_name}_{variant}_{key}.onnx"


class _EmbeddingOnnxWrapper(torch.nn.Module):
    """Wraps a HuggingFace encoder + CLS/Mean pooling for clean ONNX export."""

    def __init__(self, auto_model: torch.nn.Module, pooling_mode: str):
        super().__init__()
        self.auto_model = auto_model
        self.pooling_mode = pooling_mode

    def forward(self, input_ids: torch.Tensor, attention_mask: torch.Tensor) -> torch.Tensor:
        out = self.auto_model(input_ids=input_ids, attention_mask=attention_mask).last_hidden_state
        if self.pooling_mode == "cls":
            return out[:, 0]
        mask = attention_mask.unsqueeze(-1).to(out.dtype)
        denom = mask.sum(dim=1).clamp(min=1e-9)
        return (out * mask).sum(dim=1) / denom


def _create_ort_session(
    onnx_path: Path,
    *,
    intra_threads: int,
    prefer_coreml: bool = False,
) -> Any:
    import onnxruntime as ort

    opts = ort.SessionOptions()
    opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
    opts.intra_op_num_threads = max(1, intra_threads)
    opts.inter_op_num_threads = 1
    opts.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL

    available = ort.get_available_providers()
    providers: List[str] = []
    if prefer_coreml and "CoreMLExecutionProvider" in available:
        providers.append("CoreMLExecutionProvider")
    if "CPUExecutionProvider" in available:
        providers.append("CPUExecutionProvider")
    if not providers:
        providers = available
    return ort.InferenceSession(str(onnx_path), sess_options=opts, providers=providers)


def _atomic_export_and_optimize_onnx(
    module: torch.nn.Module,
    dummy_inputs: Tuple[torch.Tensor, torch.Tensor],
    output_name: str,
    target_path: Path,
    *,
    num_heads: int = 0,
    hidden_size: int = 0,
    quantize_int8: bool = False,
) -> Path:
    """Export to a temp directory, apply ORT transformer fusion (and optional INT8), then atomically replace."""
    target_path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=str(target_path.parent), prefix=".onnx-build-") as tmp_dir:
        raw_path = Path(tmp_dir) / "raw.onnx"
        opt_path = Path(tmp_dir) / "opt.onnx"
        final_tmp = Path(tmp_dir) / "final.onnx"

        with warnings.catch_warnings():
            warnings.simplefilter("ignore", category=UserWarning)
            if hasattr(torch.jit, "TracerWarning"):
                warnings.simplefilter("ignore", category=torch.jit.TracerWarning)
            with torch.inference_mode():
                torch.onnx.export(
                    module,
                    dummy_inputs,
                    str(raw_path),
                    input_names=["input_ids", "attention_mask"],
                    output_names=[output_name],
                    dynamic_axes={
                        "input_ids": {0: "batch", 1: "seq"},
                        "attention_mask": {0: "batch", 1: "seq"},
                        output_name: {0: "batch"},
                    },
                    opset_version=17,
                    do_constant_folding=True,
                    dynamo=False,
                )

        current_path = raw_path
        if num_heads > 0 and hidden_size > 0:
            try:
                from onnxruntime.transformers import optimizer as ort_opt

                optimized = ort_opt.optimize_model(
                    str(raw_path),
                    model_type="bert",
                    num_heads=num_heads,
                    hidden_size=hidden_size,
                )
                optimized.save_model_to_file(str(opt_path))
                current_path = opt_path
            except Exception as opt_err:
                logger.debug("ORT transformer graph fusion skipped (%s); using raw ONNX graph.", opt_err)

        if quantize_int8:
            import onnx
            from onnxruntime.quantization import QuantType, quantize_dynamic

            quantize_dynamic(
                str(current_path),
                str(final_tmp),
                weight_type=QuantType.QUInt8,
                op_types_to_quantize=["MatMul", "Gemm"],
                extra_options={
                    "MatMulConstBOnly": True,
                    "DefaultTensorType": onnx.TensorProto.FLOAT,
                },
            )
            current_path = final_tmp

        os.replace(str(current_path), str(target_path))
    return target_path


def load_or_build_embedding_onnx_session(
    st_model: Any,
    model_name: str,
    pooling_mode: str,
    *,
    intra_threads: int = 8,
    prefer_coreml: bool = False,
) -> Optional[Any]:
    """Load cached fused FP32 ONNX session for a SentenceTransformer model, exporting once if missing."""
    if not is_onnxruntime_available():
        return None
    try:
        auto_model = st_model[0].auto_model
        tokenizer = st_model.tokenizer
        cfg = getattr(auto_model, "config", None)
        num_heads = int(getattr(cfg, "num_attention_heads", 0) or 0)
        hidden_size = int(getattr(cfg, "hidden_size", 0) or 0)
        cache_path = _cache_file_path(model_name, f"embed_{pooling_mode}_fp32")

        if not cache_path.is_file():
            logger.info("Exporting fused ONNX embedding model for %s -> %s...", model_name, cache_path.name)
            # Ensure eager attention for clean ORT Attention graph fusion
            prev_attn = getattr(cfg, "_attn_implementation", None)
            if cfg is not None and hasattr(auto_model, "set_attn_implementation"):
                try:
                    auto_model.set_attn_implementation("eager")
                except Exception:
                    pass
            try:
                wrapper = _EmbeddingOnnxWrapper(auto_model, pooling_mode).eval()
                dummy = tokenizer(["semantix warmup"], return_tensors="pt")
                _atomic_export_and_optimize_onnx(
                    wrapper,
                    (dummy["input_ids"], dummy["attention_mask"]),
                    "embedding",
                    cache_path,
                    num_heads=num_heads,
                    hidden_size=hidden_size,
                    quantize_int8=False,
                )
            finally:
                if prev_attn and hasattr(auto_model, "set_attn_implementation"):
                    try:
                        auto_model.set_attn_implementation(prev_attn)
                    except Exception:
                        pass

        sess = _create_ort_session(cache_path, intra_threads=intra_threads, prefer_coreml=prefer_coreml)
        logger.info("Loaded ONNX Runtime embedding session for %s (threads=%d).", model_name, intra_threads)
        return sess
    except Exception as e:
        logger.warning("ONNX embedding session unavailable for %s (falling back to PyTorch): %s", model_name, e)
        return None


def load_or_build_reranker_onnx_session(
    cross_encoder: Any,
    model_name: str,
    *,
    revision: Optional[str] = None,
    quantize_int8: bool = True,
    intra_threads: int = 16,
    prefer_coreml: bool = False,
) -> Optional[Tuple[Any, str]]:
    """Load cached fused ONNX session for a CrossEncoder model, exporting once if missing."""
    if not is_onnxruntime_available():
        return None
    try:
        hf_model = getattr(cross_encoder, "model", None)
        tokenizer = getattr(cross_encoder, "tokenizer", None)
        if hf_model is None or tokenizer is None:
            return None
        cfg = getattr(hf_model, "config", None)
        num_heads = int(getattr(cfg, "num_attention_heads", 0) or 0)
        hidden_size = int(getattr(cfg, "hidden_size", 0) or 0)
        variant = "rerank_int8" if quantize_int8 else "rerank_fp32"
        cache_path = _cache_file_path(model_name, variant, revision=revision)

        if not cache_path.is_file():
            logger.info("Exporting fused ONNX reranker model (%s) for %s...", variant, model_name)
            prev_attn = getattr(cfg, "_attn_implementation", None)
            if cfg is not None and hasattr(hf_model, "set_attn_implementation"):
                try:
                    hf_model.set_attn_implementation("eager")
                except Exception:
                    pass
            try:
                hf_model.eval()
                dummy = tokenizer(["query"], ["passage"], return_tensors="pt")
                _atomic_export_and_optimize_onnx(
                    hf_model,
                    (dummy["input_ids"], dummy["attention_mask"]),
                    "logits",
                    cache_path,
                    num_heads=num_heads,
                    hidden_size=hidden_size,
                    quantize_int8=quantize_int8,
                )
            finally:
                if prev_attn and hasattr(hf_model, "set_attn_implementation"):
                    try:
                        hf_model.set_attn_implementation(prev_attn)
                    except Exception:
                        pass

        sess = _create_ort_session(cache_path, intra_threads=intra_threads, prefer_coreml=prefer_coreml)
        precision_label = "onnx_int8" if quantize_int8 else "onnx_fp32"
        logger.info("Loaded ONNX Runtime reranker session for %s (%s, threads=%d).", model_name, precision_label, intra_threads)
        return sess, precision_label
    except Exception as e:
        logger.warning("ONNX reranker session unavailable for %s (falling back to PyTorch): %s", model_name, e)
        return None


def normalize_rows_np(arr: np.ndarray) -> np.ndarray:
    arr32 = np.asarray(arr, dtype=np.float32)
    norms = np.linalg.norm(arr32, axis=-1, keepdims=True)
    norms = np.where(norms == 0.0, 1.0, norms)
    return arr32 / norms
