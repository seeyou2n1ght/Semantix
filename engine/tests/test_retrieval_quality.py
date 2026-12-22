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

    retrieval = MagicMock()
    a_part1 = RetrievalCandidate(
        path="a.md",
        full_path="notes/a.md",
        title="A",
        snippet="alpha shared concept",
        source_text="alpha shared concept",
        matched_chunk_index=0,
        tags=[],
        links=[],
        semantic_score=0.72,
        lexical_score=0.4,
        rrf_score=0.030,
        vector=[1.0, 0.0],
    )
    d1 = RetrievalCandidate(
        path="d1.md",
        full_path="other/d1.md",
        title="D1",
        snippet="d1 distant bridge",
        source_text="d1 distant bridge",
        matched_chunk_index=0,
        tags=[],
        links=[],
        semantic_score=0.56,
        lexical_score=0.2,
        rrf_score=0.015,
        vector=[0.0, 1.0],
    )
    a_part2 = RetrievalCandidate(
        path="a.md",
        full_path="notes/a.md",
        title="A",
        snippet="alpha shared concept",
        source_text="alpha shared concept",
        matched_chunk_index=0,
        tags=[],
        links=[],
        semantic_score=0.74,
        lexical_score=0.5,
        rrf_score=0.032,
        vector=[1.0, 0.0],
    )
    b_part2 = RetrievalCandidate(
        path="b.md",
        full_path="notes/b.md",
        title="B",
        snippet="beta single part",
        source_text="beta single part",
        matched_chunk_index=0,
        tags=[],
        links=[],
        semantic_score=0.75,
        lexical_score=0.4,
        rrf_score=0.033,
        vector=[0.85, 0.527],
    )
    d2 = RetrievalCandidate(
        path="d2.md",
        full_path="other/d2.md",
        title="D2",
        snippet="d2 another distant bridge",
        source_text="d2 another distant bridge",
        matched_chunk_index=0,
        tags=[],
        links=[],
        semantic_score=0.55,
        lexical_score=0.1,
        rrf_score=0.014,
        vector=[-1.0, 0.0],
    )

    calls = {"retrieve": 0, "rerank": 0}

    def fake_retrieve(**kwargs):
        calls["retrieve"] += 1
        meta_out = kwargs.get("meta_out")
        if calls["retrieve"] == 1:
            if meta_out is not None:
                meta_out["query_terms"] = ["alpha"]
            return [a_part1, d1]
        if meta_out is not None:
            meta_out["query_terms"] = ["beta"]
        return [a_part2, b_part2, d2]

    retrieval.retrieve_candidates.side_effect = fake_retrieve
    monkeypatch.setattr(radar.embedding_service, "encode", lambda texts: [[1.0, 0.0] for _ in texts])

    def fake_predict_pairs(pairs):
        calls["rerank"] += 1
        scores = []
        for _q, passage in pairs:
            if "notes/a.md" in passage:
                scores.append(2.0)  # equal raw relevance with B, but A has 2-part consensus
            elif "notes/b.md" in passage:
                scores.append(2.0)
            else:
                scores.append(0.3)
        return scores

    monkeypatch.setattr(radar.reranker_service, "predict_pair_scores", fake_predict_pairs)

    pipeline = RadarPipeline(retrieval)
    res = pipeline.execute_note_scan(
        "v",
        ["part 1", "part 2"],
        current_path="notes/curr.md",
        top_k_related=2,
        top_k_discover=2,
    )
    assert calls["rerank"] == 1, "note-scan must run at most one unified rerank pass"
    assert res["related"][0]["path"] == "a.md"
    assert {c["path"] for c in res["related"]} == {"a.md", "b.md"}
    assert {c["path"] for c in res["discover"]}.isdisjoint({c["path"] for c in res["related"]})
    assert {c["path"] for c in res["discover"]} <= {"d1.md", "d2.md"}
    assert res["query_terms"] == ["alpha", "beta"]
