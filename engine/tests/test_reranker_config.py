"""Model selection and truthful availability without model downloads."""
from types import SimpleNamespace

import pytest

from config.model_config import (
    DEFAULT_RERANKER_MODEL,
    DEFAULT_RERANKER_REVISION,
    LEGACY_RERANKER_MODEL,
    RERANKER_MAX_LENGTH,
    get_reranker_model,
)
from services import reranker_service as reranking
from services.reranker_service import RerankerService


def test_explicit_model_selection(monkeypatch):
    monkeypatch.delenv("SEMANTIX_RERANKER_MODEL", raising=False)
    monkeypatch.delenv("SEMANTIX_MODEL_PROFILE", raising=False)
    monkeypatch.setattr(reranking.device_manager, "get_preferred_device", lambda: "cuda")
    assert RerankerService().model_name == DEFAULT_RERANKER_MODEL
    monkeypatch.setattr(reranking.device_manager, "get_preferred_device", lambda: "cpu")
    assert RerankerService().model_name == LEGACY_RERANKER_MODEL
    monkeypatch.setenv("SEMANTIX_RERANKER_MODEL", LEGACY_RERANKER_MODEL)
    monkeypatch.setattr(reranking.device_manager, "get_preferred_device", lambda: "cuda")
    assert RerankerService().model_name == LEGACY_RERANKER_MODEL
    monkeypatch.setenv("SEMANTIX_RERANKER_MODEL", "unknown/model")
    with pytest.raises(ValueError, match="SEMANTIX_RERANKER_MODEL"):
        get_reranker_model()


@pytest.mark.parametrize("fail_cpu", [False, True])
def test_loader_cpu_fallback_retains_selected_model_and_bounds(monkeypatch, fail_cpu):
    calls = []
    def encoder(model, **kwargs):
        calls.append((model, kwargs))
        if kwargs["device"] != "cpu" or fail_cpu:
            raise RuntimeError("controlled load failure")
        return SimpleNamespace()
    monkeypatch.setattr(reranking, "CrossEncoder", encoder)
    monkeypatch.setattr(reranking.device_manager, "get_preferred_device", lambda: "cuda")
    monkeypatch.setattr(reranking.device_manager, "mark_fallback", lambda *a: None)
    service = RerankerService()
    service._load_model()
    assert [c[0] for c in calls] == [DEFAULT_RERANKER_MODEL] * 2
    assert all(c[1]["max_length"] == RERANKER_MAX_LENGTH == 512 and c[1]["trust_remote_code"] is False for c in calls)
    assert all(c[1]["revision"] == DEFAULT_RERANKER_REVISION and c[1]["model_kwargs"]["use_safetensors"] for c in calls)
    assert service.status == ("error" if fail_cpu else "ready")
    if fail_cpu:
        monkeypatch.setattr(service, "start_loading", lambda: pytest.fail("permanent failure retried"))
        assert service.predict_scores("q", ["p"]) is None
        assert service.active_device is None
    else:
        assert service.active_device == "cpu"


@pytest.mark.parametrize("state", ["not_loaded", "loading", "error", "ready"])
def test_health_exposes_reranker_state_without_breaking_semantic_health(monkeypatch, state):
    import main
    monkeypatch.setattr(main, "embedding_service", SimpleNamespace(is_ready=True, load_error=None, active_device="cpu", model_name="unchanged"))
    monkeypatch.setattr(main, "reranker_service", SimpleNamespace(status=state, is_ready=state == "ready", active_device="cpu" if state == "ready" else None, model_name=DEFAULT_RERANKER_MODEL, model_revision=DEFAULT_RERANKER_REVISION))
    result = main.health_check()
    assert result["status"] == "ok"
    assert result["reranker_status"] == state
    assert result["reranker_model"] == DEFAULT_RERANKER_MODEL
    if state != "ready":
        assert "degraded semantic" in result["message"]
    else:
        assert "degraded" not in result["message"]


@pytest.mark.parametrize("failure", [None, "embedding", "reranker"])
def test_downloader_uses_shared_selection_and_reports_partial_failure(monkeypatch, capsys, failure):
    import scripts.download_models as downloader
    monkeypatch.setenv("SEMANTIX_RERANKER_MODEL", LEGACY_RERANKER_MODEL)
    def embedding(model, **kwargs):
        if failure == "embedding": raise RuntimeError("controlled")
    def reranker(model, **kwargs):
        assert model == LEGACY_RERANKER_MODEL
        assert kwargs["max_length"] == 512 and kwargs["trust_remote_code"] is False
        if failure == "reranker": raise RuntimeError("controlled")
    monkeypatch.setattr(downloader, "SentenceTransformer", embedding)
    monkeypatch.setattr(downloader, "CrossEncoder", reranker)
    assert downloader.download_models(use_mirror=False) is (failure is None)
    output = capsys.readouterr().out
    assert ("所有依赖模型已完成预下载" in output) is (failure is None)


def test_cpu_inference_failure_marks_service_unavailable(monkeypatch):
    service = RerankerService()
    def fail(*args, **kwargs):
        raise RuntimeError("controlled CPU inference failure")
    service._model = SimpleNamespace(predict=fail)
    service.active_device = "cpu"
    assert service.predict_scores("query", ["passage"]) is None
    assert service.status == "error" and not service.is_ready
    assert service.load_error is not None
    monkeypatch.setattr(service, "start_loading", lambda: pytest.fail("failed inference retried"))
    assert service.predict_scores("query", ["passage"]) is None


def test_auto_profile_and_default_reranker_never_leak_v2_m3_on_cpu_or_mps(monkeypatch):
    from config.model_config import (
        CPU_LIGHT_EMBEDDING_MODEL,
        GPU_M3_EMBEDDING_MODEL,
        resolve_model_profile,
    )

    monkeypatch.delenv("SEMANTIX_MODEL_PROFILE", raising=False)
    monkeypatch.delenv("SEMANTIX_EMBEDDING_MODEL", raising=False)
    monkeypatch.delenv("SEMANTIX_RERANKER_MODEL", raising=False)

    monkeypatch.delenv("SEMANTIX_USE_FP16", raising=False)
    for non_cuda in ("cpu", "mps", ""):
        prof = resolve_model_profile(non_cuda)
        assert prof.name == "cpu_light"
        assert prof.embedding_model == CPU_LIGHT_EMBEDDING_MODEL
        assert prof.reranker_model == LEGACY_RERANKER_MODEL
        assert prof.embedding_dim == 512
        assert prof.use_fp16_on_gpu is False

    cuda_prof = resolve_model_profile("cuda")
    assert cuda_prof.name == "gpu_m3"
    assert cuda_prof.embedding_model == GPU_M3_EMBEDDING_MODEL
    assert cuda_prof.reranker_model == DEFAULT_RERANKER_MODEL
    assert cuda_prof.embedding_dim == 1024
    assert cuda_prof.use_fp16_on_gpu is True

    # Default (no device argument) stays conservative on CPU light reranker
    assert get_reranker_model() == LEGACY_RERANKER_MODEL

    monkeypatch.setenv("SEMANTIX_MODEL_PROFILE", "cpu_light")
    forced_cpu = resolve_model_profile("cuda")
    assert forced_cpu.name == "cpu_light"
    assert forced_cpu.embedding_dim == 512


def test_start_loading_if_cached_defers_missing_model_and_refreshes_profile(monkeypatch):
    monkeypatch.delenv("SEMANTIX_TESTING", raising=False)
    monkeypatch.delenv("SEMANTIX_RERANKER_MODEL", raising=False)
    monkeypatch.setenv("SEMANTIX_MODEL_PROFILE", "cpu_light")
    monkeypatch.setattr(reranking.device_manager, "get_preferred_device", lambda: "cpu")

    # Temporarily bypass pytest guard inside start_loading_if_cached by patching sys.modules check via helper
    service = RerankerService()
    assert service.model_name == LEGACY_RERANKER_MODEL

    started = []
    monkeypatch.setattr(service, "start_loading", lambda: started.append(service.model_name))
    monkeypatch.setattr(reranking, "sys", SimpleNamespace(modules={}))

    # Uncached model: startup defers download (no start_loading call)
    monkeypatch.setattr(reranking, "is_model_cached", lambda model, revision=None: False)
    assert service.start_loading_if_cached() is False
    assert started == []

    # Cached model: startup preloads immediately
    monkeypatch.setattr(reranking, "is_model_cached", lambda model, revision=None: True)
    assert service.start_loading_if_cached() is True
    assert started == [LEGACY_RERANKER_MODEL]

    # _load_model refreshes model_name & revision if profile changed after __init__
    loaded = []
    monkeypatch.setattr(reranking, "CrossEncoder", lambda model, **kwargs: (loaded.append(model) or SimpleNamespace()))
    monkeypatch.setenv("SEMANTIX_MODEL_PROFILE", "gpu_m3")
    service._load_model()
    assert service.model_name == DEFAULT_RERANKER_MODEL
    assert service.model_revision == DEFAULT_RERANKER_REVISION
    assert loaded == [DEFAULT_RERANKER_MODEL]


def test_is_model_cached_requires_config_and_weights(monkeypatch, tmp_path):
    from config.model_config import is_model_cached
    import huggingface_hub

    # Local directory is treated as cached
    local_dir = tmp_path / "local_model"
    local_dir.mkdir()
    assert is_model_cached(str(local_dir)) is True

    # Config alone without weights (interrupted download) -> False
    cfg_file = tmp_path / "config.json"
    cfg_file.write_text("{}", encoding="utf-8")
    weight_file = tmp_path / "model.safetensors"
    weight_file.write_bytes(b"weights")

    monkeypatch.setattr(
        huggingface_hub,
        "try_to_load_from_cache",
        lambda repo_id, filename, revision=None, cache_dir=None: str(cfg_file) if filename == "config.json" else None,
    )
    assert is_model_cached("BAAI/bge-reranker-base") is False

    monkeypatch.setattr(
        huggingface_hub,
        "try_to_load_from_cache",
        lambda repo_id, filename, revision=None, cache_dir=None: (
            str(cfg_file) if filename == "config.json"
            else (str(weight_file) if filename == "model.safetensors" else None)
        ),
    )
    assert is_model_cached("BAAI/bge-reranker-base") is True


def test_downloader_honors_explicit_profile_and_skip_reranker(monkeypatch):
    import scripts.download_models as downloader

    # Even with stale v2-m3 env override, explicit --profile cpu_light never downloads v2-m3
    monkeypatch.setenv("SEMANTIX_RERANKER_MODEL", DEFAULT_RERANKER_MODEL)
    monkeypatch.setattr(
        downloader.device_manager,
        "get_preferred_device",
        lambda: pytest.fail("explicit profile must not probe hardware"),
    )

    downloaded_embed = []
    downloaded_rerank = []
    monkeypatch.setattr(downloader, "SentenceTransformer", lambda model, **kwargs: downloaded_embed.append(model))
    monkeypatch.setattr(downloader, "CrossEncoder", lambda model, **kwargs: downloaded_rerank.append(model))

    assert downloader.download_models(use_mirror=False, profile="cpu_light", include_reranker=True) is True
    assert downloaded_embed == ["BAAI/bge-small-zh-v1.5"]
    assert downloaded_rerank == [LEGACY_RERANKER_MODEL]

    downloaded_embed.clear()
    downloaded_rerank.clear()
    assert downloader.download_models(use_mirror=False, profile="cpu_light", include_reranker=False) is True
    assert downloaded_embed == ["BAAI/bge-small-zh-v1.5"]
    assert downloaded_rerank == []
