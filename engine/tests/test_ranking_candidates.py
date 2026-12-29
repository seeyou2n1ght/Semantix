"""Unit tests for v2 ranking candidates, continuous IDF lexical scoring, and adaptive stream policies."""
import pytest

from services.ranking.normalizer import ScoreNormalizer
from services.ranking.features import FeatureBuilder
from services.ranking.related import RelatedRanker
from services.retrieval_service import RetrievalCandidate
from storage.lancedb_storage import LanceDBStorage


def test_combine_lexical_with_coverage_scales_proportionately():
    scores = [10.0, 20.0, 30.0]
    coverages = [1.0, 0.5, 0.0]
    combined = ScoreNormalizer.combine_lexical_with_coverage(scores, coverages)
    assert combined[0] == pytest.approx((10.0 / 30.0) * 1.0)
    assert combined[1] == pytest.approx((20.0 / 30.0) * (0.25 + 0.75 * 0.5))
    assert combined[2] == 0.0

    with pytest.raises(ValueError):
        ScoreNormalizer.combine_lexical_with_coverage([1.0], [1.0, 0.5])


def test_fast_mode_applies_stricter_cosine_gate_than_reranked():
    low_cos = RetrievalCandidate("low.md", "Low", "snippet", [1.0, 0.0], 0.45, 0.0, 0, [], [], "low.md")
    high_cos = RetrievalCandidate("high.md", "High", "snippet", [1.0, 0.0], 0.72, 0.0, 0, [], [], "high.md")
    features = FeatureBuilder.build_features([low_cos, high_cos], rerank_scores=None)

    # Without reranker (fast mode), low cosine noise (0.45) is rejected while 0.72 passes
    selected_fast = RelatedRanker.rank(features, top_k=4, is_reranked=False)
    assert [f.candidate.path for f in selected_fast] == ["high.md"]


def test_storage_dimension_mismatch_guard_and_explicit_recreate(tmp_path):
    db_dir = str(tmp_path / "dim_guard")
    s512 = LanceDBStorage(db_dir, dim=512)
    s512.close()

    with pytest.raises(RuntimeError, match="Incompatible vector dimension"):
        LanceDBStorage(db_dir, dim=1024, allow_dim_mismatch=False)

    s1024 = LanceDBStorage(db_dir, dim=1024, allow_dim_mismatch=True)
    assert s1024.schema_incompatible_reason is not None
    with pytest.raises(RuntimeError, match="Incompatible vector dimension"):
        s1024.replace_documents([], {"v": {"a.md"}})

    s1024.recreate_table_for_dim(1024)
    assert s1024.schema_incompatible_reason is None
    assert s1024.table.schema.field("vector").type.list_size == 1024
    s1024.close()
