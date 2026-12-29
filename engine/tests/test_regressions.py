"""Regression tests for storage maintenance, schema recovery, lexical IDF, indexing isolation, and note-scan."""
import os
from types import SimpleNamespace
from unittest.mock import MagicMock

import numpy as np
from fastapi.testclient import TestClient

from services.embedding_service import EmbeddingService
from services.index_service import IndexService
from services.lexical import lexical_idf_coverage, select_weighted_query_terms
from services.radar_service import RadarPipeline
from services.ranking.features import FeatureBuilder
from services.retrieval_service import RetrievalCandidate
from storage.lancedb_storage import LanceDBStorage
from utils.chunker import split_into_chunks


def _dir_bytes(path: str) -> int:
    total = 0
    for root, _dirs, files in os.walk(path):
        for fname in files:
            total += os.path.getsize(os.path.join(root, fname))
    return total


def test_lexical_idf_coverage_ignores_unmatchable_single_cjk_denominator():
    idf = {"分布式": 2.5, "幂等性": 3.0}
    cov_clean = lexical_idf_coverage("分布式 幂等性 设计", ["分布式", "幂等性"], idf)
    cov_with_single_cjk = lexical_idf_coverage("分布式 幂等性 设计", ["用", "做", "分布式", "幂等性"], idf)
    assert cov_clean == cov_with_single_cjk == 1.0


def test_ascii_title_mention_requires_word_boundary():
    cand = RetrievalCandidate(
        path="Notes/Art.md",
        title="Art",
        snippet="Visual art notes",
        vector=[1.0, 0.0],
        semantic_score=0.8,
        lexical_score=0.0,
        matched_chunk_index=0,
        tags=[],
        links=[],
        full_path="Notes > Art",
    )
    feats_sub = FeatureBuilder.build_features([cand], query_text="reading an article about architecture")
    assert feats_sub[0].is_title_mentioned is False

    feats_exact = FeatureBuilder.build_features([cand], query_text="exploring modern art history")
    assert feats_exact[0].is_title_mentioned is True


def test_chunker_tilde_fences_and_trailing_short_paragraph_merge():
    md = (
        "# Section\n\n"
        + ("A" * 160)
        + "\n\nShort trailing note.\n\n"
        "~~~python\n"
        "x = 1\n\n"
        "y = 2\n"
        "~~~\n"
    )
    chunks = split_into_chunks(md, max_child_length=400, overlap=50, min_child_length=120)
    assert len(chunks) == 2
    assert "Short trailing note." in chunks[0][1]
    assert chunks[1][1].startswith("~~~python") and chunks[1][1].endswith("~~~")


def test_upsert_documents_batches_across_docs_and_isolates_failure():
    calls = []

    class FakeEmbed:
        def encode(self, texts):
            calls.append(list(texts))
            if any("BOOM" in t for t in texts):
                raise RuntimeError("simulated encoding failure")
            return [[1.0, 0.0] for _ in texts]

    replaced = {}

    class FakeStorage:
        def tokenize_for_fts(self, text):
            return text

        def replace_documents(self, rows, paths_by_vault):
            replaced["rows"] = rows
            replaced["paths"] = paths_by_vault

    svc = IndexService(storage=FakeStorage(), embedding_svc=FakeEmbed())

    res = svc.upsert_documents([
        {"vault_id": "v1", "path": "a.md", "text": "alpha content here"},
        {"vault_id": "v1", "path": "b.md", "text": "beta content here"},
    ])
    assert res["success_docs"] == 2
    assert res["failed_docs"] == []
    assert len(calls) == 1
    assert len(calls[0]) == 2

    calls.clear()
    replaced.clear()
    res2 = svc.upsert_documents([
        {"vault_id": "v1", "path": "ok.md", "text": "healthy content"},
        {"vault_id": "v1", "path": "bad.md", "text": "contains BOOM token"},
    ])
    assert res2["success_docs"] == 1
    assert res2["failed_docs"] == ["bad.md"]
    assert replaced["paths"] == {"v1": {"ok.md"}}


def test_embedding_service_query_cache_and_batch_queries():
    encode_calls = []

    class FakeST:
        def encode(self, texts, **kwargs):
            encode_calls.append(list(texts))
            return np.ones((len(texts), 4), dtype=np.float32)

    svc = EmbeddingService(model_name="custom/test-model")
    svc._model = FakeST()
    svc.active_device = "cpu"
    svc.query_prefix = ""

    v1 = svc.encode_query("hello world")
    v2 = svc.encode_query("hello world")
    assert v1 == v2
    assert len(encode_calls) == 1

    batch = svc.encode_queries(["hello world", "second query", "third query"])
    assert len(batch) == 3
    assert len(encode_calls) == 2
    assert encode_calls[1] == ["second query", "third query"]


def test_gpu_embedding_cache_keeps_whole_batch_context(monkeypatch):
    svc = EmbeddingService()
    svc.active_device = "cuda"
    svc.query_prefix = ""
    infer = MagicMock(side_effect=lambda texts, **kw: [[len(texts), i] for i in range(len(texts))])
    monkeypatch.setattr(svc, "_encode_locked", infer)
    assert svc.encode_query("q") == [1, 0]
    expected = [[3, 0], [3, 1], [3, 2]]
    assert svc.encode_queries(["q", "r", "q"]) == expected
    assert svc.encode_query("r") == [1, 0]
    assert svc.encode_queries(["q", "r", "q"]) == expected
    assert infer.call_count == 3
    svc._query_cache.popitem()
    assert svc.encode_queries(["q", "r", "q"]) == expected
    assert infer.call_count == 4
    assert infer.call_args.args[0] == ["q", "r", "q"]


def test_optimize_database_does_not_bloat_on_repeated_runs(tmp_path):
    """Repeated optimize_database calls must not fabricate duplicate FTS indices or grow disk usage."""
    db_dir = str(tmp_path / "opt_no_bloat")
    storage = LanceDBStorage(db_dir, dim=4)
    idx = IndexService(storage, SimpleNamespace(encode=lambda chunks: [[0.5, 0.5, 0.5, 0.5] for _ in chunks]))
    idx.upsert_documents([
        {"vault_id": "v", "path": f"doc_{i}.md", "text": f"Economic theory note {i} about Confucian ethics and markets."}
        for i in range(12)
    ])
    storage.rebuild_fts_index()

    res1 = storage.optimize_database(retention_days=7)
    size_after_1 = _dir_bytes(db_dir)
    res2 = storage.optimize_database(retention_days=7)
    size_after_2 = _dir_bytes(db_dir)
    res3 = storage.optimize_database(retention_days=7)
    size_after_3 = _dir_bytes(db_dir)

    assert size_after_2 <= size_after_1, f"Run 2 bloated DB: {size_after_1} -> {size_after_2}"
    assert size_after_3 <= size_after_2, f"Run 3 bloated DB: {size_after_2} -> {size_after_3}"
    assert res2["compacted"] is False
    assert res3["compacted"] is False
    assert res1["bytes_before"] > 0 and res1["bytes_after"] > 0

    storage.delete_by_paths("v", ["doc_0.md"])
    size_after_del = _dir_bytes(db_dir)
    res4 = storage.optimize_database(retention_days=7)
    size_after_4 = _dir_bytes(db_dir)
    assert res4["compacted"] is False
    assert size_after_4 <= size_after_del, f"Small deletion triggered premature bloat: {size_after_del} -> {size_after_4}"

    fts_hits = storage.table.search("confucian", query_type="fts").where("vault_id = 'v'").to_list()
    assert len(fts_hits) >= 1
    vec_hits = storage.table.search([0.5, 0.5, 0.5, 0.5]).where("vault_id = 'v'").limit(5).to_list()
    assert len(vec_hits) == 5

    try:
        storage.optimize_database(retention_days=7, grace_seconds=0)
        raise AssertionError("Expected ValueError for grace_seconds=0")
    except ValueError:
        pass
    size_before_manual = _dir_bytes(db_dir)
    res_manual = storage.optimize_database(retention_days=7, grace_seconds=60)
    size_after_manual = _dir_bytes(db_dir)
    assert res_manual["grace_seconds"] == 60
    assert size_after_manual <= size_before_manual
    storage.close()


def test_manual_maintenance_reclaim_now_api_contract(monkeypatch):
    """POST /maintenance/run with reclaim_now=True invokes 60s safe grace window while syncing retention_days."""
    import main as main_mod

    optimize = MagicMock(return_value={
        "bytes_before": 150_000_000,
        "bytes_after": 70_000_000,
        "versions_removed": 20,
        "compacted": False,
        "grace_seconds": 60,
    })
    monkeypatch.setattr(main_mod.storage, "optimize_database", optimize)
    monkeypatch.setattr(main_mod.storage, "get_storage_metrics", lambda: 70_000_000)
    monkeypatch.setitem(main_mod.METRICS, "current_retention_days", 7)

    client = TestClient(main_mod.app)
    res = client.post("/maintenance/run", json={"retention_days": 14, "reclaim_now": True})
    assert res.status_code == 200
    body = res.json()
    optimize.assert_called_once_with(retention_days=14, grace_seconds=60)
    assert main_mod.METRICS["current_retention_days"] == 14
    assert body["grace_seconds"] == 60
    assert body["bytes_before"] == 150_000_000
    assert body["bytes_after"] == 70_000_000
    assert body["versions_removed"] == 20


def test_recreate_schema_two_step_guard_and_recovery(tmp_path, monkeypatch):
    """Schema-recreate refuses healthy DB (409) and cleanly recovers dim-mismatched DB via two-step token."""
    import main as main_mod

    db_dir = str(tmp_path / "schema_recover")
    old_storage = LanceDBStorage(db_dir, dim=2)
    old_idx = IndexService(old_storage, SimpleNamespace(encode=lambda chunks: [[1.0, 0.0] for _ in chunks]))
    old_idx.upsert_documents([{"vault_id": "v", "path": "old.md", "text": "legacy 2d vector"}])
    old_storage.close()

    mismatched_storage = LanceDBStorage(db_dir, dim=4, allow_dim_mismatch=True)
    assert mismatched_storage.schema_incompatible_reason is not None

    monkeypatch.setattr(main_mod, "storage", mismatched_storage)
    monkeypatch.setattr(
        main_mod,
        "index_service",
        IndexService(mismatched_storage, SimpleNamespace(encode=lambda chunks: [[0.25] * 4 for _ in chunks])),
    )
    monkeypatch.setattr(main_mod.embedding_service, "configured_dim", 4)
    main_mod._pending_recreate_requests.clear()

    client = TestClient(main_mod.app)

    req_res = client.post("/index/recreate-schema/request")
    assert req_res.status_code == 200
    body = req_res.json()
    token = body["confirmation_token"]
    assert token and body["target_dim"] == 4

    bad_res = client.post("/index/recreate-schema/confirm", json={"confirmation_token": "invalid-token"})
    assert bad_res.status_code == 400
    assert mismatched_storage.schema_incompatible_reason is not None

    ok_res = client.post("/index/recreate-schema/confirm", json={"confirmation_token": token})
    assert ok_res.status_code == 200
    assert ok_res.json()["dim"] == 4
    assert mismatched_storage.schema_incompatible_reason is None

    healthy_res = client.post("/index/recreate-schema/request")
    assert healthy_res.status_code == 409

    up = main_mod.index_service.upsert_documents([{"vault_id": "v", "path": "new.md", "text": "fresh 4d vector"}])
    assert up["success_docs"] == 1 and up["failed_docs"] == []
    mismatched_storage.close()


def test_compute_vault_lexical_stats_uses_fts_tokens_fast_path(tmp_path, monkeypatch):
    """compute_vault_lexical_stats reads pre-tokenized fts_tokens without invoking jieba on raw text."""
    import services.index_service as idx_mod

    storage = LanceDBStorage(str(tmp_path / "fast_idf"), dim=4)
    idx = IndexService(storage, SimpleNamespace(encode=lambda chunks: [[0.5] * 4 for _ in chunks]))
    idx.upsert_documents([
        {"vault_id": "v", "path": "a.md", "text": "Rust borrow checker memory safety"},
        {"vault_id": "v", "path": "b.md", "text": "Python asyncio event loop concurrency"},
        {"vault_id": "v", "path": "c.md", "text": "Rust tokio async runtime"},
    ])

    def _forbid_raw_tokenize(*_args, **_kwargs):
        raise AssertionError("query_terms must not be called when fts_tokens is present")

    monkeypatch.setattr(idx_mod, "query_terms", _forbid_raw_tokenize)
    stats = idx.compute_vault_lexical_stats("v")
    assert stats["total_docs"] == 3
    idf = storage.get_vault_idf("v")
    assert "rust" in idf and "tokio" in idf
    assert idf["tokio"] > idf["rust"]
    storage.close()


def test_chinese_discourse_stopwords_excluded_from_context_chips():
    """Pure Chinese conjunctions like '之所以' must not leak into Context Chips."""
    text = "她发现华人之所以强调儒家思想，是要用儒家思想来进行关系计算，其目的是要进行信用评级。"
    fts_terms, chips = select_weighted_query_terms(text, vault_idf={}, max_terms=6)
    assert "之所以" not in fts_terms
    assert "之所以" not in chips
    assert any(term in chips for term in ("儒家", "思想", "儒家思想", "信用", "评级", "华人"))


def test_note_scan_runs_single_unified_rerank_across_many_parts(monkeypatch):
    """Multi-part note scan runs at most ONE unified rerank pass and keeps Related/Discover disjoint."""
    import services.radar_service as radar

    retrieval = MagicMock()

    def _make_cand(path: str, folder: str, sem: float, vec):
        return RetrievalCandidate(
            path=path,
            full_path=f"{folder}/{path}",
            title=path.replace(".md", ""),
            snippet=f"snippet for {path}",
            source_text=f"snippet for {path}",
            matched_chunk_index=0,
            tags=[],
            links=[],
            semantic_score=sem,
            lexical_score=0.2,
            rrf_score=sem * 0.04,
            vector=vec,
        )

    part_calls = {"n": 0}

    def fake_retrieve(**kwargs):
        idx = part_calls["n"]
        part_calls["n"] += 1
        cands = [
            _make_cand("shared.md", "A", 0.72, [1.0, 0.0]),
            _make_cand("bridge.md", "B", 0.56, [0.0, 1.0]),
            _make_cand("bridge2.md", "C", 0.54, [-1.0, 0.0]),
        ]
        if idx == 0:
            cands.append(_make_cand("local.md", "A", 0.73, [0.95, 0.31]))
        return cands

    retrieval.retrieve_candidates.side_effect = fake_retrieve
    monkeypatch.setattr(radar.embedding_service, "_encode_locked", lambda texts, **kwargs: [[1.0, 0.0] for _ in texts])

    rerank_calls = {"count": 0, "pairs": 0}

    def fake_predict_pairs(pairs, **kwargs):
        rerank_calls["count"] += 1
        rerank_calls["pairs"] = len(pairs)
        return [2.0 if "shared" in p[1] or "local" in p[1] else 0.4 for p in pairs]

    monkeypatch.setattr(radar.reranker_service, "predict_pair_scores", fake_predict_pairs)

    pipeline = RadarPipeline(retrieval)
    parts = [f"Paragraph {i} about economic institutions and incentives." for i in range(10)]
    res = pipeline.execute_note_scan("v", parts, current_path="A/curr.md", top_k_related=2, top_k_discover=2)

    assert rerank_calls["count"] == 1
    assert rerank_calls["pairs"] == 4
    assert res["related"][0]["path"] == "shared.md"
    related_paths = {c["path"] for c in res["related"]}
    discover_paths = {c["path"] for c in res["discover"]}
    assert related_paths.isdisjoint(discover_paths)
