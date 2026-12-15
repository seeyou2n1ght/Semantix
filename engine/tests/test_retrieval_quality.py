"""Retrieval quality tests for v2 dual-passage reranking, adaptive streams, and note scan."""
import os
import sys
from unittest.mock import MagicMock

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from services.radar_service import RadarPipeline
from services.retrieval_service import RetrievalCandidate


def test_dual_passage_reranking_promotes_lexical_hit_chunk(monkeypatch):
    import services.radar_service as radar

    alt = RetrievalCandidate(
        "long.md", "Long", "Exact match: C++ RAII unique_ptr", [0.8, 0.6],
        0.60, 12.0, 5, [], [], "long.md", source_text="Exact match: C++ RAII unique_ptr",
    )
    primary = RetrievalCandidate(
        "long.md", "Long", "Generic overview paragraph", [0.9, 0.43],
        0.78, 0.0, 0, [], [], "long.md", source_text="Generic overview paragraph",
        alt_lexical_passage=alt,
    )
    retrieval = MagicMock()
    retrieval.retrieve_candidates.return_value = [primary]
    monkeypatch.setattr(radar.embedding_service, "encode_query", lambda _: [1.0, 0.0])
    # Reranker scores primary low (-2.0) and alt high (+4.5)
    monkeypatch.setattr(radar.reranker_service, "predict_scores", lambda q, texts: [-2.0, 4.5])

    res = RadarPipeline(retrieval).execute("v", "C++ unique_ptr", query_mode="search")
    assert len(res["related"]) == 1
    assert res["related"][0]["matched_chunk_index"] == 5
    assert "unique_ptr" in res["related"][0]["snippet"]
    assert res["discover"] == []


def test_note_scan_aggregates_consensus_and_runs_global_mmr(monkeypatch):
    import services.radar_service as radar

    pipeline = RadarPipeline(MagicMock())
    call_count = {"n": 0}

    def fake_execute(**kwargs):
        call_count["n"] += 1
        if call_count["n"] == 1:
            return {
                "related": [{"id": "a.md", "path": "a.md", "title": "A", "snippet": "alpha", "source_text": "alpha", "score": 0.70, "labels": [], "matched_chunk_index": 0, "matched_terms": []}],
                "discover": [{"id": "d1.md", "path": "d1.md", "title": "D1", "snippet": "d1", "source_text": "d1", "score": 0.60, "labels": [], "matched_chunk_index": 0, "matched_terms": []}],
                "query_terms": ["alpha"],
                "warnings": [],
            }
        return {
            "related": [
                {"id": "a.md", "path": "a.md", "title": "A", "snippet": "alpha", "source_text": "alpha", "score": 0.72, "labels": [], "matched_chunk_index": 0, "matched_terms": []},
                {"id": "b.md", "path": "b.md", "title": "B", "snippet": "beta", "source_text": "beta", "score": 0.74, "labels": [], "matched_chunk_index": 0, "matched_terms": []},
            ],
            "discover": [
                {"id": "d2.md", "path": "d2.md", "title": "D2", "snippet": "d2", "source_text": "d2", "score": 0.58, "labels": [], "matched_chunk_index": 0, "matched_terms": []},
            ],
            "query_terms": ["beta"],
            "warnings": [],
        }

    monkeypatch.setattr(pipeline, "execute", fake_execute)
    monkeypatch.setattr(radar.embedding_service, "encode", lambda texts: [[1.0, 0.0] for _ in texts])

    res = pipeline.execute_note_scan("v", ["part 1", "part 2"], top_k_related=2, top_k_discover=2)
    # a.md matched in 2 parts: 0.72 + 0.04 consensus bonus = 0.76 > b.md (0.74)
    assert res["related"][0]["path"] == "a.md"
    assert res["related"][0]["score"] == 0.76
    assert {c["path"] for c in res["discover"]} == {"d1.md", "d2.md"}
    assert res["query_terms"] == ["alpha", "beta"]
