"""Regression tests for CPU/GPU inference acceleration, caching, and lexical/recall fast paths."""
import os
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
import torch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from config.model_config import cpu_int8_enabled, get_cpu_threads
from services.lexical import (
    lexical_idf_coverage,
    matching_terms,
    normalize_tech_symbols,
    precompute_idf_coverage_spec,
    select_weighted_query_terms,
)
from services.reranker_service import RerankerService
from services.retrieval_service import RetrievalService
from services.radar_service import RadarPipeline
from services.index_service import IndexService
from storage.lancedb_storage import LanceDBStorage


def test_cpu_runtime_env_config_parsing(monkeypatch):
    monkeypatch.delenv("SEMANTIX_CPU_INT8", raising=False)
    monkeypatch.delenv("SEMANTIX_CPU_THREADS", raising=False)
    assert cpu_int8_enabled() is True
    assert get_cpu_threads() == 0

    for off_val in ("0", "false", "NO", "off"):
        monkeypatch.setenv("SEMANTIX_CPU_INT8", off_val)
        assert cpu_int8_enabled() is False

    monkeypatch.setenv("SEMANTIX_CPU_INT8", "1")
    assert cpu_int8_enabled() is True

    monkeypatch.setenv("SEMANTIX_CPU_THREADS", "8")
    assert get_cpu_threads() == 8
    monkeypatch.setenv("SEMANTIX_CPU_THREADS", "-3")
    assert get_cpu_threads() == 0
    monkeypatch.setenv("SEMANTIX_CPU_THREADS", "invalid")
    assert get_cpu_threads() == 0


def test_lexical_fast_paths_match_exact_semantics():
    # Technical symbol fast-skip preserves exact replacement behavior
    assert normalize_tech_symbols("普通中文和 English 词汇") == "普通中文和 English 词汇"
    assert normalize_tech_symbols("Learn C++ and Next.js with C#") == "Learn  tokcpp  and  toknextjs  with  tokcsharp "

    vault_idf = {
        "分布式": 2.8,
        "幂等性": 3.4,
        "api": 2.2,
        "tokcpp": 3.1,
        "c": 2.9,
        "今天": 0.4,
        "总结": 0.5,
    }
    sorted_vals = sorted(vault_idf.values())
    idf_stats = (sorted_vals[len(sorted_vals) // 2], sorted_vals[-1])

    # Precomputed idf_stats produces identical weighted query terms
    query = "今天 总结 **幂等性** 与 `分布式` API 和 C++ 架构"
    fts_plain, disp_plain = select_weighted_query_terms(query, vault_idf=vault_idf, query_mode="focus")
    fts_fast, disp_fast = select_weighted_query_terms(
        query, vault_idf=vault_idf, query_mode="focus", idf_stats=idf_stats
    )
    assert fts_fast == fts_plain
    assert disp_fast == disp_plain

    # Precomputed coverage spec + pretokenized fast-path match unoptimized lexical_idf_coverage
    terms = ["分布式", "幂等性", "api", "tokcpp", "c", "oovterm"]
    spec = precompute_idf_coverage_spec(terms, vault_idf, max_idf=idf_stats[1])
    samples = [
        "分布式 系统 幂等性 设计",
        "学习 tokcpp 与 api 接口",
        "partial APIs artful C++",
        "学习 c 语言 指针",
        "完全 不相关 的 文本",
    ]
    for sample in samples:
        expected = lexical_idf_coverage(sample, terms, vault_idf)
        actual_raw = lexical_idf_coverage(sample, terms, vault_idf, precomputed=spec, is_pretokenized=False)
        assert actual_raw == pytest.approx(expected)
        # Pretokenized input already has normalized tech symbols
        norm_sample = normalize_tech_symbols(sample)
        actual_pretok = lexical_idf_coverage(norm_sample, terms, vault_idf, precomputed=spec, is_pretokenized=True)
        assert actual_pretok == pytest.approx(expected)

    assert matching_terms("partial ART artful", ["art"]) == ["art"]
    assert matching_terms("学习 C++ 与 C#", ["c"], include_single_ascii=True) == []
    assert matching_terms("学习 C 语言", ["c"], include_single_ascii=True) == ["c"]


def test_storage_lexical_snapshot_cache_invalidation(tmp_path):
    storage = LanceDBStorage(str(tmp_path / "snap"), dim=2)
    snap0 = storage.get_vault_lexical_snapshot("v1")
    assert snap0["idf"] == {}
    assert snap0["median_idf"] == 2.0
    assert snap0["max_idf"] == 2.0

    storage.set_vault_lexical_stats(
        "v1",
        {"alpha": 1.0, "beta": 3.0, "gamma": 5.0},
        ["alpha"],
        total_docs=10,
        boilerplate_headings=["Note", "TODO"],
        structural_terms=["Alpha", "Beta"],
    )
    snap1 = storage.get_vault_lexical_snapshot("v1")
    assert snap1["median_idf"] == 3.0
    assert snap1["max_idf"] == 5.0
    assert snap1["boilerplate_headings"] == frozenset({"note", "todo"})
    assert snap1["structural_terms"] == frozenset({"alpha", "beta"})
    # Repeated reads reuse the same cached snapshot object without dict copy
    assert storage.get_vault_lexical_snapshot("v1") is snap1

    storage.set_vault_lexical_stats("v1", {"delta": 4.2}, [], total_docs=1)
    snap2 = storage.get_vault_lexical_snapshot("v1")
    assert snap2 is not snap1
    assert snap2["max_idf"] == 4.2
    assert snap2["idf"] == {"delta": 4.2}
    storage.close()


def test_retrieval_lexical_plan_cache_reuses_and_invalidates_snapshot(tmp_path, monkeypatch):
    import services.retrieval_service as retrieval_mod

    storage = LanceDBStorage(str(tmp_path / "lexical-plan"), dim=2)
    storage.set_vault_lexical_stats("v1", {"alpha": 2.0}, [], total_docs=1)
    service = RetrievalService(storage)
    calls = []
    original = retrieval_mod.select_weighted_query_terms

    def tracked(*args, **kwargs):
        calls.append(1)
        return original(*args, **kwargs)

    monkeypatch.setattr(retrieval_mod, "select_weighted_query_terms", tracked)
    def get_plan():
        idf, stats, headings, structural = service._get_lexical_context("v1")
        return service._select_query_terms_cached(
            "alpha", idf, stats, set(), None, None, headings,
            "focus", structural, None,
        )

    first = get_plan()
    second = get_plan()
    assert first == second
    assert len(calls) == 1

    storage.set_vault_lexical_stats("v1", {"beta": 3.0}, [], total_docs=1)
    get_plan()
    assert len(calls) == 2
    storage.close()


def test_reranker_pair_lru_cache_and_invalidation():
    service = RerankerService()
    calls = []

    def fake_predict(pairs, activation_fn):
        calls.append(list(pairs))
        return [float(len(p[0]) + len(p[1])) for p in pairs]

    service._model = SimpleNamespace(predict=fake_predict)
    service.active_device = "cpu"
    service.precision = "fp32"

    # First call computes both pairs
    s1 = service.predict_pair_scores([["q1", "p1"], ["q1", "p2"]])
    assert s1 == [4.0, 4.0]
    assert len(calls) == 1
    assert len(calls[0]) == 2

    # Partial cache hit computes only the unseen pair ("q1", "p3")
    s2 = service.predict_pair_scores([["q1", "p1"], ["q1", "p3"]])
    assert s2 == [4.0, 4.0]
    assert len(calls) == 2
    assert calls[1] == [["q1", "p3"]]

    # Full cache hit performs zero model invocations
    s3 = service.predict_pair_scores([["q1", "p2"], ["q1", "p1"]])
    assert s3 == [4.0, 4.0]
    assert len(calls) == 2

    # Replacing _model invalidates stale cache entries
    service._model = SimpleNamespace(predict=lambda pairs, activation_fn: [99.0 for _ in pairs])
    s4 = service.predict_pair_scores([["q1", "p1"]])
    assert s4 == [99.0]


def test_reranker_length_bucketing_and_ffn_int8_safety(monkeypatch):
    # Length bucketing preserves all indices and groups by ascending length
    batches = RerankerService._build_length_batches([300, 50, 120, 60, 290, 55], max_batch_size=3)
    assert [len(b) for b in batches] == [3, 3]
    assert sorted(i for b in batches for i in b) == [0, 1, 2, 3, 4, 5]
    assert set(batches[0]) == {1, 5, 3}

    # Dynamic split triggers on extreme length skew (>1.8x) once min_split_batch is met
    skewed = [100] * 8 + [250] * 4
    dyn_batches = RerankerService._build_length_batches(
        skewed, max_batch_size=32, max_pad_ratio=1.8, min_split_batch=8
    )
    assert len(dyn_batches) == 2
    assert len(dyn_batches[0]) == 8 and len(dyn_batches[1]) == 4

    # Toy encoder module verifies selective FFN-only INT8 leaves attention & classifier in FP32
    class ToyLayer(torch.nn.Module):
        def __init__(self):
            super().__init__()
            self.attention = torch.nn.Linear(8, 8)
            self.intermediate = torch.nn.Sequential(torch.nn.Linear(8, 16))
            self.output = torch.nn.Sequential(torch.nn.Linear(16, 8))

    class ToyHFModel(torch.nn.Module):
        def __init__(self):
            super().__init__()
            self.roberta = SimpleNamespace(encoder=SimpleNamespace(layer=torch.nn.ModuleList([ToyLayer()])))
            self.classifier = torch.nn.Linear(8, 1)

    toy = SimpleNamespace(model=ToyHFModel())
    monkeypatch.setenv("SEMANTIX_CPU_INT8", "0")
    assert RerankerService._try_apply_cpu_ffn_int8(toy) is False

    monkeypatch.setenv("SEMANTIX_CPU_INT8", "1")
    if RerankerService._select_cpu_qengine():
        assert RerankerService._try_apply_cpu_ffn_int8(toy) is True
        # Attention and classifier remain standard FP32 nn.Linear
        assert type(toy.model.roberta.encoder.layer[0].attention) is torch.nn.Linear
        assert type(toy.model.classifier) is torch.nn.Linear
        # FFN linear layers are dynamically quantized
        assert type(toy.model.roberta.encoder.layer[0].intermediate[0]) is not torch.nn.Linear
        assert type(toy.model.roberta.encoder.layer[0].output[0]) is not torch.nn.Linear


def test_prestarted_fts_overlap_and_parallel_note_scan_determinism(tmp_path, monkeypatch):
    import services.radar_service as radar_mod

    storage = LanceDBStorage(str(tmp_path / "overlap"), dim=4)
    fake_emb = MagicMock()
    fake_emb.encode.side_effect = lambda chunks: [[1.0, 0.0, 0.0, 0.0] for _ in chunks]
    idx_svc = IndexService(storage, fake_emb)
    idx_svc.upsert_documents([
        {"vault_id": "v1", "path": "a.md", "text": "分布式系统 幂等性 设计与重试机制"},
        {"vault_id": "v1", "path": "b.md", "text": "Docker 容器网络与反向代理配置"},
        {"vault_id": "v1", "path": "c.md", "text": "Python FastAPI 并发与缓存优化"},
    ])
    storage.rebuild_fts_index()
    idx_svc.compute_vault_lexical_stats("v1")

    ret_svc = RetrievalService(storage)
    pipeline = RadarPipeline(ret_svc)

    monkeypatch.setattr(radar_mod.embedding_service, "encode_query", lambda _: [1.0, 0.0, 0.0, 0.0])
    monkeypatch.setattr(
        radar_mod.embedding_service,
        "encode_queries",
        lambda texts: [[1.0, 0.0, 0.0, 0.0] for _ in texts],
    )

    # Prestarted FTS overlap produces identical results to non-overlapped precomputed_query_vector path
    res_overlap = pipeline.execute("v1", "分布式 幂等性", ranking_mode="fast", query_mode="focus")
    res_direct = pipeline.execute(
        "v1",
        "分布式 幂等性",
        ranking_mode="fast",
        query_mode="focus",
        precomputed_query_vector=[1.0, 0.0, 0.0, 0.0],
    )
    assert res_overlap["related"] == res_direct["related"]
    assert res_overlap["discover"] == res_direct["discover"]
    assert res_overlap["query_terms"] == res_direct["query_terms"]

    # Parallel multi-part note_scan returns deterministic merged results & lazy matched_terms
    scan1 = pipeline.execute_note_scan(
        "v1",
        ["分布式系统 幂等性", "Docker 容器网络", "Python FastAPI 缓存"],
        ranking_mode="fast",
    )
    scan2 = pipeline.execute_note_scan(
        "v1",
        ["分布式系统 幂等性", "Docker 容器网络", "Python FastAPI 缓存"],
        ranking_mode="fast",
    )
    assert scan1 == scan2
    assert len(scan1["related"]) >= 1
    assert any(card["matched_terms"] for card in scan1["related"])
    storage.close()


def test_inference_backend_env_and_preemption_and_stream_endpoint(monkeypatch):
    from fastapi.testclient import TestClient
    import json
    import main
    from config.model_config import get_inference_backend
    from services.reranker_service import SearchPreemptedError

    monkeypatch.delenv("SEMANTIX_INFERENCE_BACKEND", raising=False)
    assert get_inference_backend() == "auto"
    monkeypatch.setenv("SEMANTIX_INFERENCE_BACKEND", "onnx")
    assert get_inference_backend() == "onnx"
    monkeypatch.setenv("SEMANTIX_INFERENCE_BACKEND", "torch")
    assert get_inference_backend() == "torch"
    monkeypatch.setenv("SEMANTIX_INFERENCE_BACKEND", "invalid_backend")
    with pytest.raises(ValueError, match="SEMANTIX_INFERENCE_BACKEND"):
        get_inference_backend()

    # Preemption cancels reranker before running model
    service = RerankerService()
    called = []
    service._model = SimpleNamespace(predict=lambda pairs, activation_fn: called.append(pairs) or [0.0])
    service.active_device = "cpu"
    with pytest.raises(SearchPreemptedError):
        service.predict_pair_scores([["q", "p"]], cancel_check=lambda: True)
    assert called == []

    # /search/radar/stream emits Stage 1 recall + Stage 2 final NDJSON events
    fake_pipeline = MagicMock()
    fake_pipeline.execute_stream.return_value = iter([
        {"stage": "recall", "related": [], "discover": [], "query_terms": ["alpha"], "query_mode": "focus", "warnings": []},
        {"stage": "final", "related": [], "discover": [], "query_terms": ["alpha"], "query_mode": "focus", "warnings": []},
    ])
    monkeypatch.setattr(main, "radar_pipeline", fake_pipeline)
    client = TestClient(main.app)
    resp = client.post("/search/radar/stream", json={
        "vault_id": "v1", "context_id": "ctx_s", "context": {"text": "alpha concept"}
    })
    assert resp.status_code == 200
    events = [json.loads(line) for line in resp.text.strip().splitlines() if line.strip()]
    assert [e["stage"] for e in events] == ["recall", "final"]
    assert all(e["context_id"] == "ctx_s" for e in events)


def test_vault_graph_bridge_recall_isolation_and_contextual_chunking(tmp_path):
    from services.graph_service import VaultGraphService

    storage = LanceDBStorage(str(tmp_path / "graph"), dim=4)
    encoded_inputs = []
    fake_emb = MagicMock()
    def _record_encode(chunks):
        encoded_inputs.extend(chunks)
        return [[0.5, 0.5, 0.5, 0.5] for _ in chunks]
    fake_emb.encode.side_effect = _record_encode
    idx_svc = IndexService(storage, fake_emb)

    # Long note with 2 sections verifies contextual chunking injects lead context into later chunks
    long_body = (
        "## Intro\n"
        + "量子纠错表面码核心原理与容错阈值分析。" * 10
        + "\n\n## Details\n"
        + "这一方案在超导比特上能够有效压低逻辑错误率。" * 10
    )
    idx_svc.upsert_documents([
        {
            "vault_id": "v1",
            "path": "Physics/Current.md",
            "text": long_body,
            "tags": ["quantum-rare"],
            "links": ["Concepts/SurfaceCode.md"],
        },
        {
            "vault_id": "v1",
            "path": "Hardware/BridgeNote.md",
            "text": "低温稀释制冷机与微波读出线路设计",
            "tags": ["quantum-rare"],
            "links": ["Concepts/SurfaceCode.md"],
        },
        {
            "vault_id": "v2",
            "path": "Hardware/OtherVaultLeak.md",
            "text": "另一个库的笔记绝不能跨库泄漏",
            "tags": ["quantum-rare"],
            "links": ["Concepts/SurfaceCode.md"],
        },
    ])
    # Contextual chunking enriched later chunks with lead topic without mutating stored text
    assert len(encoded_inputs) >= 4
    assert any("量子纠错表面码" in enc and "低温" not in enc and "Details" in enc for enc in encoded_inputs)

    graph = VaultGraphService()
    bridges = graph.find_bridge_paths(
        storage,
        "v1",
        current_path="Physics/Current.md",
        current_links=["Concepts/SurfaceCode.md"],
        current_tags=["quantum-rare"],
        limit=5,
    )
    bridge_paths = [p for p, _ in bridges]
    assert "Hardware/BridgeNote.md" in bridge_paths
    assert "Hardware/OtherVaultLeak.md" not in bridge_paths
    assert "Physics/Current.md" not in bridge_paths
    storage.close()

