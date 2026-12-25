import pytest
import os
import sys

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from fastapi.testclient import TestClient
from main import app
from services.ranking.normalizer import ScoreNormalizer
from services.ranking.mmr import select_by_mmr, cosine_similarity
from services.ranking.features import CandidateFeatures
from services.retrieval_service import RetrievalCandidate
from services.ranking.related import RelatedRanker
from services.ranking.discover import DiscoverRanker


@pytest.fixture
def client():
    return TestClient(app)


def test_score_normalizer():
    assert ScoreNormalizer.normalize_cosine(1.2) == 1.0
    assert ScoreNormalizer.normalize_cosine(-0.5) == 0.0
    assert 0.0 <= ScoreNormalizer.normalize_rerank_logit(0.0) <= 1.0
    lex = ScoreNormalizer.normalize_batch_lexical([10.0, 20.0, 30.0])
    assert lex == pytest.approx([1 / 3, 2 / 3, 1.0])
    assert ScoreNormalizer.normalize_batch_lexical([12.0]) == [1.0]
    assert ScoreNormalizer.normalize_batch_lexical([12.0, 12.0]) == [1.0, 1.0]


def test_mmr_selection():
    # 构造两个极其相似的向量和一个差异较大的向量
    c1 = {"id": "1", "score": 0.9, "vec": [1.0, 0.0, 0.0]}
    c2 = {"id": "2", "score": 0.88, "vec": [0.99, 0.05, 0.0]} # 和 c1 极似
    c3 = {"id": "3", "score": 0.75, "vec": [0.0, 1.0, 0.0]}   # 正交但依然有分

    selected = select_by_mmr(
        candidates=[c1, c2, c3],
        get_vector=lambda x: x["vec"],
        get_score=lambda x: x["score"],
        top_k=2,
        lambda_param=0.5,
    )
    selected_ids = [item["id"] for item in selected]
    # c1 基础分最高先入选，随后 c3 因多样性优势入选，c2 被抑制
    assert selected_ids == ["1", "3"]


def test_related_and_discover_mutual_exclusivity():
    # 模拟 5 个候选
    candidates = []
    for i in range(5):
        rc = RetrievalCandidate(
            path=f"note_{i}.md",
            title=f"Note {i}",
            snippet=f"Snippet for note {i}",
            vector=[1.0 if j == i else 0.0 for j in range(5)],
            semantic_score=0.8 - i * 0.05,
            lexical_score=float(5 - i),
            matched_chunk_index=0,
            tags=[],
            links=[],
            full_path=f"note_{i}",
        )
        feat = CandidateFeatures(
            candidate=rc,
            semantic_norm=rc.semantic_score,
            rerank_norm=rc.semantic_score,
            lexical_norm=0.5,
            is_direct_link=False,
            tag_overlap=0,
        )
        candidates.append(feat)

    related = RelatedRanker.rank(candidates, top_k=2)
    assert len(related) == 2
    related_paths = {r.candidate.path for r in related}

    discover = DiscoverRanker.rank(
        all_features=candidates,
        related_selected=related,
        top_k=2,
        min_relevance=0.4,
    )
    discover_paths = {d.candidate.path for d in discover}

    # 验证绝对互斥
    assert related_paths.isdisjoint(discover_paths)
    assert len(discover) <= 2


def test_radar_search_empty_query(client):
    payload = {
        "vault_id": "test_vault",
        "context_id": "ctx_123",
        "context": {
            "path": "Inbox/Test.md",
            "title": "Test",
            "heading": "H1",
            "text": "",
            "tags": [],
            "links": [],
        },
        "top_k_related": 4,
        "top_k_discover": 4,
    }
    response = client.post("/search/radar", json=payload)
    assert response.status_code == 200
    data = response.json()
    assert data["context_id"] == "ctx_123"
    assert data["related"] == []
    assert data["discover"] == []


def test_feature_builder_links_and_bridges():
    from services.ranking.features import FeatureBuilder

    # 构造候选 1: 具有与当前笔记反向链接 (候选 links 存了 basename "CurrentNote")
    c1 = RetrievalCandidate(
        path="folder/Candidate1.md",
        title="Candidate 1",
        snippet="Snippet 1",
        vector=[0.1] * 5,
        semantic_score=0.8,
        lexical_score=1.0,
        matched_chunk_index=0,
        tags=["ai"],
        links=["CurrentNote"],  # 历史未解析别名
        full_path="folder > Candidate1",
    )
    # 构造候选 2: 与当前笔记共享同一核心概念出链 (2-hop 共同引用)
    c2 = RetrievalCandidate(
        path="folder/Candidate2.md",
        title="Candidate 2",
        snippet="Snippet 2",
        vector=[0.2] * 5,
        semantic_score=0.75,
        lexical_score=1.0,
        matched_chunk_index=0,
        tags=["tech"],
        links=["System/Architecture.md"],  # 共享核心链接
        full_path="folder > Candidate2",
    )

    feats = FeatureBuilder.build_features(
        candidates=[c1, c2],
        current_path="Daily/CurrentNote.md",
        current_tags=["ai"],
        current_links=["System/Architecture.md"],
    )

    # 验证 c1 成功识别反向链接
    assert feats[0].is_direct_link is True
    assert feats[0].shared_links_count == 0

    # 验证 c2 无直接链接，但 2-hop 共同引用桥梁数精准命中 1
    assert feats[1].is_direct_link is False
    assert feats[1].shared_links_count == 1
    assert feats[1].concept_bridge_target.lower() == "architecture"


def test_related_relevance_rejection_gate():
    # 构造两个低分候选 (相关度 < 0.35) 和一个直接链接候选 (分数为 0.255，在 0.22 ~ 0.35 之间)
    c_low = RetrievalCandidate(
        path="low.md", title="Low", snippet="low", vector=[0.1]*5,
        semantic_score=0.2, lexical_score=0.0, matched_chunk_index=0, tags=[], links=[], full_path="low"
    )
    c_direct = RetrievalCandidate(
        path="direct.md", title="Direct", snippet="direct", vector=[0.1]*5,
        semantic_score=0.36, lexical_score=0.0, matched_chunk_index=0, tags=[], links=[], full_path="direct"
    )

    feat_low = CandidateFeatures(
        candidate=c_low, semantic_norm=0.2, rerank_norm=0.2, lexical_norm=0.0,
        is_direct_link=False, tag_overlap=0
    )
    # relevance = 0.50 * 0.36 + 0.35 * 0.36 = 0.306 (满足 >= 0.30 豁免，但不满足 >= 0.35)
    feat_direct = CandidateFeatures(
        candidate=c_direct, semantic_norm=0.36, rerank_norm=0.36, lexical_norm=0.0,
        is_direct_link=True, tag_overlap=0
    )

    # 仅低分候选时被全部拒答，返回空列表
    res1 = RelatedRanker.rank([feat_low], top_k=2)
    assert len(res1) == 0

    # 直接链接候选超过豁免门槛 (0.30) 时被成功保留
    res2 = RelatedRanker.rank([feat_low, feat_direct], top_k=2)
    assert len(res2) == 1
    assert res2[0].candidate.path == "direct.md"


def test_doc_diversity_guard():
    from services.retrieval_service import RetrievalService
    # 模拟 5 个分块来自同一篇长笔记，3 个来自另一篇
    rows = [
        {"path": "long_doc.md", "chunk_index": i, "_distance": 0.1 * i} for i in range(5)
    ] + [
        {"path": "short_doc.md", "chunk_index": i, "_distance": 0.2 * i} for i in range(3)
    ]

    guarded = RetrievalService._apply_doc_diversity_guard(rows, max_per_doc=2, target_limit=10)
    # long_doc.md 只能保留 2 个，short_doc.md 只能保留 2 个，总计 4 个
    assert len(guarded) == 4
    long_count = sum(1 for r in guarded if r["path"] == "long_doc.md")
    short_count = sum(1 for r in guarded if r["path"] == "short_doc.md")
    assert long_count == 2
    assert short_count == 2


def test_new_label_resolver_single_badge():
    from services.ranking.labels import LabelResolver
    c = RetrievalCandidate(
        path="folder/Note.md", title="Note", snippet="snippet", vector=[0.1]*5,
        semantic_score=0.8, lexical_score=0.0, matched_chunk_index=0, tags=[], links=[], full_path="folder > Note"
    )
    feat = CandidateFeatures(
        candidate=c, semantic_norm=0.8, rerank_norm=0.8, lexical_norm=0.0,
        is_direct_link=False, tag_overlap=1,
        is_title_mentioned=True,
    )
    feat.relevance_score = 0.85

    labels = LabelResolver.resolve_related_labels(feat)
    # 仲裁优先级：MISSING_LINK 优于 TOPIC_TAG，且严格只返回 1 个徽章
    assert len(labels) == 1
    assert labels[0] == "MISSING_LINK"


def test_relative_scores_do_not_emit_deep_echo_label():
    from services.ranking.labels import LabelResolver
    c = RetrievalCandidate(
        path="Notes/Paraphrase.md", title="Paraphrase", snippet="snippet", vector=[0.1]*5,
        semantic_score=0.8, lexical_score=0.0, matched_chunk_index=0,
        tags=[], links=["somewhere.md"], full_path="Notes > Paraphrase"
    )
    feat = CandidateFeatures(c, 0.8, 0.8, 0.0, False, 0)
    feat.relevance_score = 0.8
    feat.discover_score = 0.8
    assert "DEEP_ECHO" not in LabelResolver.resolve_related_labels(feat)
    assert "DEEP_ECHO" not in LabelResolver.resolve_discover_labels(feat)


def test_search_mode_thresholds_and_fast_lexical_guard():
    from config import ranking_config

    # 1. Reranked candidate with rel=0.26: rejected in Focus (>=0.35), accepted in Search (>=0.22)
    c_mid = RetrievalCandidate(
        path="blog_workflow.md", title="Blog Workflow", snippet="Hugo markdown deploy",
        vector=[0.2] * 5, semantic_score=0.50, lexical_score=0.0, matched_chunk_index=0,
        tags=[], links=[], full_path="blog_workflow.md",
    )
    feat_mid = CandidateFeatures(c_mid, semantic_norm=0.50, rerank_norm=0.17, lexical_norm=0.0, is_direct_link=False, tag_overlap=0)
    # relevance = 0.50*0.17 + 0.35*0.50 = 0.26
    focus_res = RelatedRanker.rank([feat_mid], top_k=4, is_reranked=True)
    assert len(focus_res) == 0, "Focus mode must keep strict 0.35 gate"

    search_res = RelatedRanker.rank(
        [feat_mid], top_k=4, is_reranked=True, min_relevance=ranking_config.SEARCH_MIN_RELEVANCE,
    )
    assert [f.candidate.path for f in search_res] == ["blog_workflow.md"]

    # 2. Fast mode exact-lexical hit (sem=0.35, lex=1.0 -> rel=0.4475):
    # rejected in Focus fast (>=0.56), accepted in Search fast with fast_lexical_guard
    c_lex = RetrievalCandidate(
        path="daily_2025.md", title="2025-12-23", snippet="楼下菜地的舅舅",
        vector=[0.3] * 5, semantic_score=0.35, lexical_score=10.0, matched_chunk_index=0,
        tags=[], links=[], full_path="daily_2025.md",
    )
    feat_lex = CandidateFeatures(c_lex, semantic_norm=0.35, rerank_norm=0.35, lexical_norm=1.0, is_direct_link=False, tag_overlap=0)
    # relevance = 0.85*0.35 + 0.15*1.0 = 0.4475
    assert len(RelatedRanker.rank([feat_lex], top_k=4, is_reranked=False)) == 0

    search_fast_res = RelatedRanker.rank(
        [feat_lex], top_k=4, is_reranked=False,
        min_relevance=ranking_config.SEARCH_FAST_MIN_RELEVANCE,
        fast_lexical_guard=True,
    )
    assert [f.candidate.path for f in search_fast_res] == ["daily_2025.md"]

    # 3. Low-lexical noise in Search fast (sem=0.30, lex=0.0 -> rel=0.255) must still be rejected
    c_noise = RetrievalCandidate(
        path="noise.md", title="Noise", snippet="unrelated",
        vector=[0.4] * 5, semantic_score=0.30, lexical_score=0.0, matched_chunk_index=0,
        tags=[], links=[], full_path="noise.md",
    )
    feat_noise = CandidateFeatures(c_noise, semantic_norm=0.30, rerank_norm=0.30, lexical_norm=0.0, is_direct_link=False, tag_overlap=0)
    assert len(RelatedRanker.rank(
        [feat_noise], top_k=4, is_reranked=False,
        min_relevance=ranking_config.SEARCH_FAST_MIN_RELEVANCE,
        fast_lexical_guard=True,
    )) == 0


def test_generic_abstract_terms_filtered_from_display_chips():
    from services.lexical import LOW_SIGNAL_DISPLAY_TERMS
    for term in ("高度", "程度", "概念", "人士"):
        assert term in LOW_SIGNAL_DISPLAY_TERMS


def test_low_coverage_single_term_lexical_damping_and_cross_lingual_search():
    from config import ranking_config
    from services.ranking.normalizer import ScoreNormalizer

    # 1. Low-coverage single-term overlap (cov=0.10) is damped strongly vs solid overlap (cov=0.60)
    damped = ScoreNormalizer.combine_lexical_with_coverage([10.0, 10.0], [0.10, 0.60])
    assert damped[0] < 0.15, f"Expected strong damping for cov=0.10, got {damped[0]}"
    assert damped[1] >= 0.65

    # 2. Pure ASCII query matching CJK candidate (lexical_norm=0): renormalizes weights & allows high-cosine cross-lingual hit
    c_zh = RetrievalCandidate(
        path="30_Resource/流程挖掘.md", title="流程挖掘", snippet="从系统事件日志中发现真实业务流程并进行合规性检查",
        vector=[0.5] * 5, semantic_score=0.58, lexical_score=0.0, matched_chunk_index=0,
        tags=[], links=[], full_path="30_Resource/流程挖掘.md",
    )
    feat_zh = CandidateFeatures(c_zh, semantic_norm=0.58, rerank_norm=0.03, lexical_norm=0.0, is_direct_link=False, tag_overlap=0)
    res_cl = RelatedRanker.rank(
        [feat_zh], top_k=4, is_reranked=True,
        min_relevance=ranking_config.SEARCH_MIN_RELEVANCE,
        min_rerank_norm=ranking_config.SEARCH_MIN_RERANK_NORM,
        query_text="process mining event log conformance checking",
    )
    assert [f.candidate.path for f in res_cl] == ["30_Resource/流程挖掘.md"]
    assert res_cl[0].relevance_score >= ranking_config.SEARCH_MIN_RELEVANCE

    # 3. Same-language low-rerank noise (rr=0.03 < SEARCH_MIN_RERANK_NORM=0.06) is still rejected
    feat_noise = CandidateFeatures(c_zh, semantic_norm=0.58, rerank_norm=0.03, lexical_norm=0.0, is_direct_link=False, tag_overlap=0)
    res_same_lang = RelatedRanker.rank(
        [feat_noise], top_k=4, is_reranked=True,
        min_relevance=ranking_config.SEARCH_MIN_RELEVANCE,
        min_rerank_norm=ranking_config.SEARCH_MIN_RERANK_NORM,
        query_text="无关的中文测试查询",
    )
    assert res_same_lang == []


def test_mmr_sorts_small_pool_and_handles_missing_vectors():
    items = [
        {"id": "low", "score": 0.30, "vec": [1.0, 0.0]},
        {"id": "high", "score": 0.90, "vec": [0.0, 1.0]},
        {"id": "mid", "score": 0.60, "vec": []},
    ]
    # len <= top_k must still sort descending by score
    small = select_by_mmr(items, lambda x: x["vec"], lambda x: x["score"], top_k=4)
    assert [x["id"] for x in small] == ["high", "mid", "low"]

    # len > top_k with missing vector must not crash
    top2 = select_by_mmr(items, lambda x: x["vec"], lambda x: x["score"], top_k=2, lambda_param=0.7)
    assert len(top2) == 2
    assert top2[0]["id"] == "high"


def test_bm25_floor_focus_rerank_floor_fast_cross_lingual_and_stream_single_recall(monkeypatch):
    from unittest.mock import MagicMock
    from config import ranking_config
    from services.radar_service import RadarPipeline
    import services.radar_service as radar_mod

    # 1. BM25 absolute floor caps ultra-weak single-hit lexical score (< LEXICAL_BM25_NORM_FLOOR)
    weak = ScoreNormalizer.combine_lexical_with_coverage([1.5], [1.0])
    assert weak[0] == pytest.approx(1.5 / ranking_config.LEXICAL_BM25_NORM_FLOOR)

    # 2. Focus Related enforces RELATED_MIN_RERANK_NORM by default
    c_neg = RetrievalCandidate("neg.md", "Neg", "中文正文", [1.0, 0.0], 0.70, 10.0, 0, [], [], "neg.md")
    f_neg = CandidateFeatures(c_neg, semantic_norm=0.70, rerank_norm=0.005, lexical_norm=0.90, is_direct_link=False, tag_overlap=0)
    assert RelatedRanker.rank([f_neg], top_k=4, is_reranked=True) == []

    # 3. Fast mode does NOT inflate pure-ASCII cross-lingual score from 0.85*sem to 1.0*sem
    c_en_neg = RetrievalCandidate("zh.md", "中文笔记", "中文正文片段", [1.0, 0.0], 0.45, 0.0, 0, [], [], "zh.md")
    f_fast = CandidateFeatures(c_en_neg, semantic_norm=0.45, rerank_norm=0.45, lexical_norm=0.0, is_direct_link=False, tag_overlap=0)
    res_fast = RelatedRanker.rank(
        [f_fast], top_k=4, is_reranked=False,
        min_relevance=ranking_config.SEARCH_FAST_MIN_RELEVANCE,
        query_text="byzantine empire justinian code",
    )
    assert res_fast == []
    assert f_fast.relevance_score == pytest.approx(0.85 * 0.45)

    # Focus fast mode rejects weak semantic-only noise after the calibrated floor.
    c_weak = RetrievalCandidate("weak.md", "Weak", "中文片段", [0.0, 1.0], 0.70, 0.0, 0, [], [], "weak.md")
    f_weak = CandidateFeatures(c_weak, semantic_norm=0.70, rerank_norm=0.0, lexical_norm=0.0, is_direct_link=False, tag_overlap=0)
    assert RelatedRanker.rank(
        [f_weak], top_k=4, is_reranked=False,
        min_relevance=ranking_config.RELATED_FAST_MIN_RELEVANCE,
    ) == []

    # 4. Shortlist exempts 2-hop unresolved wikilink bridge from DISCOVER_EXTRA_MIN_SEMANTIC
    pool = [
        RetrievalCandidate(f"doc{i}.md", f"Doc{i}", "txt", [1.0, 0.0], 0.60, 0.0, 0, [], [], f"doc{i}.md")
        for i in range(4)
    ]
    bridge_cand = RetrievalCandidate(
        "bridge.md", "Bridge", "txt", [0.0, 1.0], 0.20, 0.0, 0, [], ["SharedConcept"], "bridge.md"
    )
    shortlist = RadarPipeline._select_rerank_shortlist(
        candidates=pool + [bridge_cand],
        rerank_limit=2,
        query_mode="focus",
        current_path="curr.md",
        current_links=["SharedConcept"],
    )
    assert any(c.path == "bridge.md" for c in shortlist)

    # 5. Dual-passage winner preserves max(alt.semantic_score, main.semantic_score)
    alt = RetrievalCandidate("a.md", "A", "alt lexical match", [1.0, 0.0], 0.30, 20.0, 1, [], [], "a.md")
    main_c = RetrievalCandidate("a.md", "A", "main semantic match", [1.0, 0.0], 0.82, 2.0, 0, [], [], "a.md", alt_lexical_passage=alt)
    pipe = RadarPipeline(MagicMock())
    monkeypatch.setattr(radar_mod.reranker_service, "predict_scores", lambda q, texts, cancel_check=None: [0.1, 2.5])
    scores, winning = pipe._run_rerank_with_dual_passage("query", [main_c], dual_passage_limit=4)
    assert scores == [2.5]
    assert winning[0].matched_chunk_index == 1
    assert winning[0].semantic_score == pytest.approx(0.82)

    # 6. execute_stream invokes retrieve_candidates only once across Stage 1 and Stage 2
    mock_rsvc = MagicMock()
    mock_rsvc.retrieve_candidates.return_value = [
        RetrievalCandidate("hit.md", "Hit", "relevant text", [1.0, 0.0], 0.80, 10.0, 0, [], [], "hit.md")
    ]
    monkeypatch.setattr(radar_mod.embedding_service, "encode_query", lambda q: [1.0, 0.0])
    monkeypatch.setattr(radar_mod.reranker_service, "predict_scores", lambda q, texts, cancel_check=None: [1.5])
    stream_pipe = RadarPipeline(mock_rsvc)
    events = list(stream_pipe.execute_stream(vault_id="v1", query_text="relevant", ranking_mode="balanced", query_mode="search"))
    assert [e["stage"] for e in events] == ["recall", "final"]
    assert mock_rsvc.retrieve_candidates.call_count == 1


if __name__ == "__main__":
    pytest.main([__file__])


