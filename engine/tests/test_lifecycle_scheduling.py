"""Unit tests for backend lifecycle management, trailing debounce scheduling, and fault handling."""
import json
import os
import sys
import threading
import time
from datetime import datetime, timedelta
from types import SimpleNamespace

from fastapi.testclient import TestClient

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import main as engine_main
from services.index_service import IndexService
from storage.lancedb_storage import LanceDBStorage


def test_trailing_fts_rebuild_fires_after_cooldown(tmp_path):
    storage = LanceDBStorage(str(tmp_path / "fts_debounce"), dim=2)
    rebuilt = threading.Event()
    calls = []

    def fake_rebuild():
        calls.append(time.monotonic())
        if len(calls) >= 2:
            rebuilt.set()

    storage.rebuild_fts_index = fake_rebuild
    try:
        storage.mark_fts_dirty()
        storage.maybe_rebuild_fts_index(min_interval_seconds=0.15)
        assert len(calls) == 1

        # Second dirty write during cooldown must be deferred rather than dropped.
        storage.mark_fts_dirty()
        storage.maybe_rebuild_fts_index(min_interval_seconds=0.15)
        assert len(calls) == 1
        assert rebuilt.wait(timeout=1.5), "Deferred trailing FTS rebuild did not fire after cooldown"
        assert len(calls) == 2
    finally:
        storage.close()


def test_trailing_idf_refresh_fires_after_cooldown(tmp_path):
    storage = LanceDBStorage(str(tmp_path / "idf_debounce"), dim=2)
    service = IndexService(storage, SimpleNamespace(encode=lambda chunks: [[1.0, 0.0] for _ in chunks]))
    refreshed = threading.Event()
    seen_vaults = []

    def fake_compute(vid):
        seen_vaults.append(vid)
        if len(seen_vaults) >= 2:
            refreshed.set()
        return {"total_docs": 1, "idf_terms": 1, "domain_terms": 0}

    service.compute_vault_lexical_stats = fake_compute
    try:
        service.mark_vault_lexical_dirty("v1")
        service.maybe_refresh_vault_lexical_stats(min_interval_seconds=0.15)
        assert seen_vaults == ["v1"]

        service.mark_vault_lexical_dirty("v2")
        service.maybe_refresh_vault_lexical_stats(min_interval_seconds=0.15)
        assert seen_vaults == ["v1"]
        assert refreshed.wait(timeout=1.5), "Deferred trailing IDF refresh did not fire after cooldown"
        assert seen_vaults == ["v1", "v2"]
    finally:
        service.close()
        storage.close()


def test_prune_expired_tokens_removes_only_expired():
    now = datetime.now()
    store = {
        "expired": {"vault_id": "v1", "expires_at": now - timedelta(seconds=1)},
        "valid": {"vault_id": "v1", "expires_at": now + timedelta(minutes=5)},
    }
    engine_main._prune_expired_tokens(store)
    assert list(store.keys()) == ["valid"]


def test_radar_stream_emits_structured_error_event(monkeypatch):
    def boom(**kwargs):
        raise RuntimeError("simulated stream failure")

    monkeypatch.setattr(engine_main.radar_pipeline, "execute_stream", boom)
    client = TestClient(engine_main.app)
    resp = client.post(
        "/search/radar/stream",
        json={
            "vault_id": "v_err",
            "context_id": "ctx_err",
            "context": {"text": "test stream error"},
        },
    )
    assert resp.status_code == 200
    lines = [json.loads(line) for line in resp.text.strip().splitlines() if line.strip()]
    assert len(lines) == 1
    assert lines[0]["stage"] == "error"
    assert lines[0]["context_id"] == "ctx_err"
    assert "simulated stream failure" in lines[0]["error"]


def test_embedding_and_reranker_onnx_only_without_pytorch_model():
    import numpy as np
    from services.embedding_service import EmbeddingService
    from services.reranker_service import RerankerService

    class DummyTokenizer:
        def __call__(self, texts, text_pair=None, **kwargs):
            n = len(texts)
            return {
                "input_ids": np.ones((n, 4), dtype=np.int64),
                "attention_mask": np.ones((n, 4), dtype=np.int64),
            }

    class DummyOnnxEmbed:
        def run(self, _out, feed):
            n = feed["input_ids"].shape[0]
            return [np.tile(np.array([[3.0, 4.0]], dtype=np.float32), (n, 1))]

    class DummyOnnxRerank:
        def run(self, _out, feed):
            n = feed["input_ids"].shape[0]
            return [np.array([1.25] * n, dtype=np.float32)]

    emb = EmbeddingService()
    emb._model = None
    emb._onnx_session = DummyOnnxEmbed()
    emb._tokenizer = DummyTokenizer()
    emb._max_seq_length = 128
    emb._loading = False
    emb.precision = "onnx_fp32"
    assert emb.is_ready is True
    vecs = emb.encode(["hello", "world"])
    assert len(vecs) == 2
    assert abs(vecs[0][0] - 0.6) < 1e-5 and abs(vecs[0][1] - 0.8) < 1e-5

    rr = RerankerService()
    rr._model = None
    rr._onnx_session = DummyOnnxRerank()
    rr._tokenizer = DummyTokenizer()
    rr._max_length = 128
    rr._loading = False
    rr.precision = "onnx_int8"
    assert rr.is_ready is True
    scores = rr.predict_pair_scores([["q", "p1"], ["q", "p2"]])
    assert scores == [1.25, 1.25]


def test_maintenance_timestamp_persists_across_reopen(tmp_path):
    db_dir = str(tmp_path / "maint_ts")
    s1 = LanceDBStorage(db_dir, dim=2)
    assert s1.get_last_maintenance_timestamp() == 0.0
    s1.record_maintenance_timestamp(1700000123)
    s1.close()

    s2 = LanceDBStorage(db_dir, dim=2)
    assert s2.get_last_maintenance_timestamp() == 1700000123.0
    s2.close()


def test_note_scan_endpoint_preempts_when_superseded(monkeypatch):
    from services.reranker_service import SearchPreemptedError

    def preempted_scan(**kwargs):
        raise SearchPreemptedError("superseded")

    monkeypatch.setattr(engine_main.radar_pipeline, "execute_note_scan", preempted_scan)
    client = TestClient(engine_main.app)
    resp = client.post(
        "/search/note-scan",
        json={
            "vault_id": "v_scan",
            "context_id": "ctx_scan",
            "path": "a.md",
            "parts": ["part one", "part two"],
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["warnings"] == ["search_preempted"]
    assert body["related"] == []
    assert body["discover"] == []


def test_reranker_idle_unload_reclaims_and_resets_status():
    from services.reranker_service import RerankerService

    rr = RerankerService()
    rr._model = object()
    rr.active_device = "cpu"
    rr.precision = "int8_ffn"
    rr._loading = False
    rr.last_used_at = time.time() - 5

    # Not idle long enough yet
    assert rr.unload_if_idle(idle_seconds=60) is False
    assert rr.status == "ready"

    # Past idle threshold: unloads cleanly and returns to not_loaded
    rr.last_used_at = time.time() - 120
    assert rr.unload_if_idle(idle_seconds=60) is True
    assert rr.status == "not_loaded"
    assert rr._model is None
    assert rr._onnx_session is None


def test_embedding_high_priority_query_preempts_batch_microbatches():
    from services.embedding_service import EmbeddingService

    emb = EmbeddingService()
    emb._model = object()
    emb.active_device = "cpu"
    emb._loading = False
    order = []
    first_chunk_started = threading.Event()
    allow_first_chunk_finish = threading.Event()

    def fake_encode_locked(texts):
        tag = "query" if texts == ["q"] else f"batch:{len(texts)}"
        order.append(tag)
        if tag.startswith("batch:") and not first_chunk_started.is_set():
            first_chunk_started.set()
            allow_first_chunk_finish.wait(timeout=2.0)
        return [[float(len(t)), 0.0] for t in texts]

    emb._encode_locked = fake_encode_locked

    batch_done = threading.Event()
    query_done = threading.Event()

    def run_batch():
        emb.encode([f"doc{'x' * i}" for i in range(96)], priority="normal")
        batch_done.set()

    def run_query():
        emb.encode(["q"], priority="high")
        query_done.set()

    t_batch = threading.Thread(target=run_batch)
    t_batch.start()
    assert first_chunk_started.wait(timeout=1.0)

    t_query = threading.Thread(target=run_query)
    t_query.start()
    # Wait until high-priority query has registered itself in _pending_queries before releasing slice 1.
    deadline = time.monotonic() + 1.0
    while emb._pending_queries == 0 and time.monotonic() < deadline:
        time.sleep(0.002)
    assert emb._pending_queries == 1
    allow_first_chunk_finish.set()

    t_query.join(timeout=2.0)
    t_batch.join(timeout=2.0)
    assert query_done.is_set() and batch_done.is_set()
    # Deterministic guarantee: query must run immediately after slice 1, before slices 2 & 3.
    assert order == ["batch:32", "query", "batch:32", "batch:32"]


