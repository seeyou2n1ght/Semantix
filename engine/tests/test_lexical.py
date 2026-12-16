import os
import sys
from unittest.mock import MagicMock

sys.path.append(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from services.lexical import (
    query_terms,
    matching_terms,
    highlight_terms,
    register_domain_terms,
    select_weighted_query_terms,
    lexical_idf_coverage,
)
from services.index_service import IndexService
from services.retrieval_service import RetrievalService
from storage.lancedb_storage import LanceDBStorage


def test_noise_and_token_boundaries():
    assert query_terms("因为 所以 the AND 123 !!!") == []
    assert query_terms("API api 量子纠缠", [" API "]) == ["量子", "纠缠"]
    assert matching_terms("partial ART artful 量子纠缠", ["art", "量子", "不存在"]) == ["art", "量子"]
    assert matching_terms("API知识图谱", ["api", "知识", "图谱"]) == ["api", "知识", "图谱"]

    # Vault domain dictionary injection preserves custom compounds without hardcoded glossaries
    register_domain_terms(["树莓派", "阿里云"])
    assert highlight_terms(
        "树莓派内网穿透与阿里云",
        "树莓派连接阿里云进行内网穿透",
        query_terms("树莓派内网穿透与阿里云"),
    )[:2] == ["树莓派", "阿里云"]
    assert highlight_terms("数据库检索", "数据库支持检索", query_terms("数据库检索")) == ["数据库", "检索"]


def test_tech_symbols_and_idf_query_reduction():
    cpp_terms = query_terms("C++ 与 C# 还有 Next.js 以及 C 语言")
    assert "tokcpp" in cpp_terms
    assert "tokcsharp" in cpp_terms
    assert "toknextjs" in cpp_terms
    assert "c" in cpp_terms
    # C++ and C# do not collide with plain C
    assert matching_terms("学习 C++ 与 C#", ["c"], include_single_ascii=True) == []
    assert matching_terms("学习 C 语言指针", ["c"], include_single_ascii=True) == ["c"]
    assert highlight_terms("C++ 内存管理", "深入理解 C++ RAII", cpp_terms) == ["C++"]

    vault_idf = {"今天": 0.4, "整理": 0.4, "计划": 0.5, "分布式": 2.8, "幂等性": 3.2}
    long_text = "今天 整理 计划 问题 方法 流程 总结 安排 记录 复盘 **幂等性** 与 `分布式` 架构设计"
    fts_terms, display_terms = select_weighted_query_terms(long_text, vault_idf=vault_idf, max_terms=6, trigger_terms=6)
    assert len(fts_terms) == 6
    assert "幂等性" in fts_terms[:3]
    assert "分布式" in fts_terms[:3]
    assert "幂等性" in display_terms[:3]

    # Single generic match gets low coverage compared to core term match
    cov_generic = lexical_idf_coverage("今天 整理 计划", ["今天", "幂等性", "分布式"], vault_idf)
    cov_core = lexical_idf_coverage("分布式 幂等性", ["今天", "幂等性", "分布式"], vault_idf)
    assert cov_core > cov_generic * 2


def test_request_filters_and_card_evidence(tmp_path, monkeypatch):
    """Real FTS + deterministic vectors: vault isolation and continuous IDF coverage."""
    storage = LanceDBStorage(str(tmp_path / "lexical"))
    embedding = MagicMock()
    embedding.encode.side_effect = lambda chunks: [[0.1] * storage.dim for _ in chunks]
    idx_svc = IndexService(storage, embedding)
    idx_svc.upsert_documents([
        {"vault_id": vault, "path": "QuartzPlanet.md", "text": "因为 QuartzPlanet ART partial 知识图谱"}
        for vault in ["a", "b"]
    ])
    storage.rebuild_fts_index()
    idx_svc.compute_vault_lexical_stats("a")
    service = RetrievalService(storage)

    def retrieve(vault="a", text="因为 QuartzPlanet", **kwargs):
        return service.retrieve_candidates(vault, [0.1] * storage.dim, text, **kwargs)

    recalled = retrieve()
    assert len(recalled) == 1
    assert recalled[0].lexical_score > 0
    assert recalled[0].lexical_evidence_strength > 0.9
    assert recalled[0].matched_terms == ["quartzplanet"]

    custom = retrieve(custom_stopwords=["QUARTZPLANET"])
    assert custom[0].lexical_score == 0
    assert custom[0].matched_terms == []
    assert custom[0].lexical_evidence_strength == 0

    other_vault = retrieve("b")
    assert len(other_vault) == 1
    assert other_vault[0].lexical_score > 0


def test_api_passes_filters_and_returns_evidence(monkeypatch):
    from fastapi.testclient import TestClient
    import main
    from services.radar_service import RadarPipeline
    from services.retrieval_service import RetrievalCandidate
    import services.radar_service as radar

    candidate = RetrievalCandidate(
        "a.md", "A", "API", [1.0], 0.99, 1.0, 0, [], [], "a.md", matched_terms=["api"]
    )
    retrieval = MagicMock()
    retrieval.retrieve_candidates.return_value = [candidate]
    monkeypatch.setattr(main, "radar_pipeline", RadarPipeline(retrieval))
    encode = MagicMock(return_value=[1.0])
    monkeypatch.setattr(radar.embedding_service, "encode_query", encode)
    response = TestClient(main.app).post("/search/radar", json={
        "vault_id": "a", "context_id": "ctx", "context": {"text": "因为 API"},
        "ranking_mode": "fast", "query_mode": "search", "custom_stopwords": ["example"]
    })
    assert response.status_code == 200
    body = response.json()
    assert body["context_id"] == "ctx"
    assert body["query_mode"] == "search"
    assert body["related"][0]["matched_terms"] == ["api"]
    assert body["discover"] == []
    assert body["warnings"] == []
    encode.assert_called_once_with("因为 API")


def test_api_reports_degradation_and_total_failure(monkeypatch):
    from fastapi.testclient import TestClient
    import main

    pipeline = MagicMock()
    pipeline.execute.return_value = {
        "related": [], "discover": [], "query_terms": [], "query_mode": "focus",
        "warnings": ["lexical_unavailable"],
    }
    monkeypatch.setattr(main, "radar_pipeline", pipeline)
    client = TestClient(main.app)
    payload = {"vault_id": "a", "context_id": "ctx", "context": {"text": "docker"}}
    response = client.post("/search/radar", json=payload)
    assert response.status_code == 200
    assert response.json()["warnings"] == ["lexical_unavailable"]
    pipeline.execute.side_effect = RuntimeError("No retrieval channel is available")
    assert client.post("/search/radar", json=payload).status_code == 500


def test_focus_display_terms_suppress_oov_fragments_and_cap_to_four():
    vault_idf = {
        "rpigpio": 2.9,
        "lgpiod": 3.1,
        "gpio": 2.6,
        "微雪": 2.8,
        "树莓派": 2.4,
        "集成": 2.7,
        "社会": 2.5,
        "生产者": 2.6,
        "消费者": 2.7,
        "浪潮": 2.5,
        "持仓": 2.8,
        "芝士": 3.0,
        "科技": 2.4,
    }
    # Case 1: OOV CJK verb-complement fragment "升级成" must not outrank real terms or appear in display_terms
    _, display1 = select_weighted_query_terms(
        "树莓派从 rpigpio 升级成 lgpiod 后 gpio 和 微雪 电子纸驱动正常",
        vault_idf=vault_idf,
        query_mode="focus",
    )
    assert len(display1) <= 4
    assert "升级成" not in display1
    assert set(display1).issubset({"rpigpio", "lgpiod", "gpio", "微雪", "树莓派"})

    # Case 2: Low-signal phrases ("依旧会", "所有人") suppressed in focus mode while core concepts kept
    _, display2 = select_weighted_query_terms(
        "在 AI 浪潮下，所有人依旧会成为生产者或消费者，影响社会结构",
        vault_idf=vault_idf,
        query_mode="focus",
    )
    assert len(display2) <= 4
    assert "依旧会" not in display2
    assert "所有人" not in display2
    assert "生产者" in display2 and "消费者" in display2

    # Case 3: "降到" suppressed while genuine in-vault nouns like "集成" and tech tokens like "15k" stay
    _, display3 = select_weighted_query_terms(
        "持仓降到 15k，保留芝士科技集成方案",
        vault_idf=vault_idf,
        query_mode="focus",
    )
    assert len(display3) <= 4
    assert "降到" not in display3
    assert "芝士" in display3 and "持仓" in display3

    # Real in-vault noun ending in 成/会 ("集成", "社会") is NOT suppressed
    _, display4 = select_weighted_query_terms(
        "模块 集成 与 社会 协作 机制",
        vault_idf=vault_idf,
        query_mode="focus",
    )
    assert "集成" in display4
    assert "社会" in display4


def test_template_and_vault_boilerplate_headings_suppressed_in_focus_only(tmp_path):
    storage = LanceDBStorage(str(tmp_path / "boilerplate"))
    embedding = MagicMock()
    embedding.encode.side_effect = lambda chunks: [[0.1] * storage.dim for _ in chunks]
    idx_svc = IndexService(storage, embedding)

    docs = [
        {
            "vault_id": "v1",
            "path": f"99_DailyNote/2025/2025-11-0{i}.md",
            "text": f"## Note\n讨论树莓派与微雪第{i}次测试\n\n## Event\n下午开会\n\n## 晨间复盘\n记录想法{i}",
        }
        for i in range(1, 6)
    ]
    idx_svc.upsert_documents(docs)
    stats = idx_svc.compute_vault_lexical_stats("v1")
    assert stats["total_docs"] == 5

    boilerplate = storage.get_vault_boilerplate_headings("v1")
    assert "note" in boilerplate
    assert "event" in boilerplate
    assert "晨间复盘" in boilerplate

    vault_idf = storage.get_vault_idf("v1")
    # Focus mode suppresses template/boilerplate headings from chips and structural boost
    _, focus_display = select_weighted_query_terms(
        "Note Event 晨间复盘 树莓派 微雪 驱动",
        vault_idf=vault_idf,
        heading="Note",
        boilerplate_headings=boilerplate,
        query_mode="focus",
    )
    assert "note" not in focus_display
    assert "event" not in focus_display
    assert "晨间复盘" not in focus_display
    assert "树莓派" in focus_display or "微雪" in focus_display

    # Explicit search mode preserves user-typed terms even if they match template headings
    search_fts, search_display = select_weighted_query_terms(
        "Event 复盘",
        vault_idf=vault_idf,
        boilerplate_headings=boilerplate,
        query_mode="search",
    )
    assert "event" in search_fts
    assert "event" in search_display
    storage.close()


def test_related_and_search_do_not_spam_island_wake_labels():
    from services.ranking.features import CandidateFeatures
    from services.ranking.labels import LabelResolver
    from services.retrieval_service import RetrievalCandidate

    cand = RetrievalCandidate(
        "99_DailyNote/2025-11-04.md", "2025-11-04", "snippet", [1.0], 0.9, 1.0, 0, [], [], "99_DailyNote > 2025-11-04"
    )
    feat = CandidateFeatures(
        candidate=cand, semantic_norm=0.9, rerank_norm=0.9, lexical_norm=0.8,
        is_direct_link=False, is_same_folder=True, tag_overlap=0,
        is_island=True, is_cross_domain=False,
    )
    feat.relevance_score = 0.85
    feat.discover_score = 0.6
    assert LabelResolver.resolve_related_labels(feat) == []
    assert LabelResolver.resolve_discover_labels(feat) == []

    cross_feat = CandidateFeatures(
        candidate=cand, semantic_norm=0.6, rerank_norm=0.6, lexical_norm=0.2,
        is_direct_link=False, is_same_folder=False, tag_overlap=0,
        is_island=True, is_cross_domain=True,
    )
    cross_feat.relevance_score = 0.45
    cross_feat.discover_score = 0.6
    assert LabelResolver.resolve_related_labels(cross_feat) == []
    assert LabelResolver.resolve_discover_labels(cross_feat) == ["ISLAND_WAKE"]
