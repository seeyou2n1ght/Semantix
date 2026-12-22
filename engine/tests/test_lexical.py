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
        is_direct_link=False, tag_overlap=0,
        is_island=True,
    )
    feat.relevance_score = 0.85
    feat.discover_score = 0.6
    feat.max_sim_to_related = 0.85
    assert LabelResolver.resolve_related_labels(feat) == []
    assert LabelResolver.resolve_discover_labels(feat) == []

    distant_feat = CandidateFeatures(
        candidate=cand, semantic_norm=0.6, rerank_norm=0.6, lexical_norm=0.2,
        is_direct_link=False, tag_overlap=0,
        is_island=True,
    )
    distant_feat.relevance_score = 0.45
    distant_feat.discover_score = 0.6
    distant_feat.max_sim_to_related = 0.50
    assert LabelResolver.resolve_related_labels(distant_feat) == []
    assert LabelResolver.resolve_discover_labels(distant_feat) == ["ISLAND_WAKE"]


def test_golden_focus_chip_quality_pos_structural_and_suppression(tmp_path):
    """Golden chip-quality regression across literary, tech, work, and structural-prior cases."""
    # 1. Literary dialogue quote (The Little Prince): colloquial cues dropped, real entities kept
    lit_idf = {
        "狐狸": 2.8,
        "小王子": 3.0,
        "驯养": 3.2,
        "联系": 1.6,
        "叫做": 1.8,
        "意思": 1.5,
        "明白": 1.7,
    }
    _, lit_display = select_weighted_query_terms(
        "狐狸说，什么叫做驯养？这是早已被人遗忘的事情，它的意思就是建立联系。小王子这才明白狐狸的话。",
        vault_idf=lit_idf,
        vault_structural_terms={"小王子", "狐狸", "驯养"},
        query_mode="focus",
    )
    assert len(lit_display) <= 4
    for noise in ("叫做", "这是", "意思", "明白", "什么", "早已"):
        assert noise not in lit_display
    assert "狐狸" in lit_display
    assert "小王子" in lit_display
    assert "驯养" in lit_display

    # 2. Tech log: adverbs ("正常") and HMM OOV fragments ("升级成", "依旧会") filtered out
    tech_idf = {"rpigpio": 2.9, "lgpiod": 3.1, "gpio": 2.6, "微雪": 2.8, "树莓派": 2.4}
    _, tech_display = select_weighted_query_terms(
        "树莓派从 rpigpio 升级成 lgpiod 后 gpio 和 微雪 电子纸驱动正常，但依旧会偶发超时",
        vault_idf=tech_idf,
        vault_structural_terms={"树莓派", "微雪"},
        query_mode="focus",
    )
    assert len(tech_display) <= 4
    for noise in ("升级成", "依旧会", "正常"):
        assert noise not in tech_display
    assert {"rpigpio", "lgpiod"}.issubset(set(tech_display))

    # 3. Vault structural terms extracted by compute_vault_lexical_stats exclude boilerplate headings
    storage = LanceDBStorage(str(tmp_path / "structural"))
    embedding = MagicMock()
    embedding.encode.side_effect = lambda chunks: [[0.1] * storage.dim for _ in chunks]
    idx_svc = IndexService(storage, embedding)
    docs = [
        {
            "vault_id": "v1",
            "path": f"99_DailyNote/2025-11-0{i}.md",
            "text": f"## Note\n记录 {i}\n\n## Event\n例会 {i}",
            "tags": ["daily"],
            "links": ["book_小王子.md"],
        }
        for i in range(1, 5)
    ] + [
        {
            "vault_id": "v1",
            "path": "30_Resource/book_小王子.md",
            "text": "## 驯养与联系\n狐狸向小王子解释驯养的意义。",
            "tags": ["阅读笔记", "电子纸"],
            "links": ["狐狸寓言.md"],
        }
    ]
    idx_svc.upsert_documents(docs)
    idx_svc.compute_vault_lexical_stats("v1")
    structural = storage.get_vault_structural_terms("v1")
    assert "小王子" in structural
    assert "驯养" in structural
    assert "电子纸" in structural
    assert "note" not in structural
    assert "event" not in structural
    storage.close()

    # 4. Soft suppressed_display_terms: suppresses Focus chips, NEVER blocks explicit Active Search
    work_idf = {"klwc": 3.2, "批次": 2.5, "延迟": 2.4, "汇报": 2.3, "login": 2.6}
    _, focus_before = select_weighted_query_terms(
        "KLWC 升级后批次报告延迟，需要检查 Login 参数并汇报",
        vault_idf=work_idf,
        query_mode="focus",
    )
    assert "汇报" in focus_before or "延迟" in focus_before

    _, focus_suppressed = select_weighted_query_terms(
        "KLWC 升级后批次报告延迟，需要检查 Login 参数并汇报",
        vault_idf=work_idf,
        suppressed_display_terms=["汇报", "延迟"],
        query_mode="focus",
    )
    assert "汇报" not in focus_suppressed
    assert "延迟" not in focus_suppressed
    assert "klwc" in focus_suppressed

    search_fts, search_display = select_weighted_query_terms(
        "汇报 延迟",
        vault_idf=work_idf,
        suppressed_display_terms=["汇报", "延迟"],
        query_mode="search",
    )
    assert "汇报" in search_fts
    assert "汇报" in search_display
    assert "延迟" in search_display


def test_api_forwards_suppressed_display_terms_for_radar_and_note_scan(monkeypatch):
    from fastapi.testclient import TestClient
    import main

    pipeline = MagicMock()
    pipeline.execute.return_value = {
        "related": [], "discover": [], "query_terms": ["klwc"], "query_mode": "focus", "warnings": []
    }
    pipeline.execute_note_scan.return_value = {
        "related": [], "discover": [], "query_terms": ["klwc"], "query_mode": "focus", "warnings": []
    }
    monkeypatch.setattr(main, "radar_pipeline", pipeline)
    client = TestClient(main.app)

    r1 = client.post("/search/radar", json={
        "vault_id": "v1",
        "context_id": "ctx1",
        "context": {"text": "KLWC 汇报"},
        "query_mode": "focus",
        "suppressed_display_terms": ["汇报"],
    })
    assert r1.status_code == 200
    assert pipeline.execute.call_args.kwargs["suppressed_display_terms"] == ["汇报"]

    r2 = client.post("/search/note-scan", json={
        "vault_id": "v1",
        "context_id": "note1",
        "parts": ["KLWC 汇报", "第二段内容"],
        "suppressed_display_terms": ["汇报"],
    })
    assert r2.status_code == 200
    assert pipeline.execute_note_scan.call_args.kwargs["suppressed_display_terms"] == ["汇报"]


def test_focus_chips_filter_in_vault_colloquial_noise_and_deprioritize_singletons():
    # Build a realistic >50-term vault IDF map where max_idf=6.85 represents df==1 singletons
    idf_map = {f"filler{i}": 4.5 for i in range(60)}
    idf_map.update({
        "很久没": 6.85,
        "无所谓": 6.85,
        "很难说": 6.85,
        "骑回来": 6.85,
        "读出来": 6.85,
        "党们": 6.85,
        "早期": 5.0,
        "大型": 5.0,
        "all": 5.0,
        "class": 5.5,
        "header": 5.5,
        "es": 6.85,
        "ai": 4.2,
        "db": 4.8,
        "孤立词": 6.85,
        "流程": 4.6,
        "指标": 4.1,
        "图谱": 5.1,
    })

    # 1. Colloquial 'l', directional complements, '们' suffixes, 't'/'b' POS, and generic ASCII/2-char noise are dropped
    _, chips1 = select_weighted_query_terms(
        "很久没看书了，无所谓也很难说，骑回来读出来给党们看，早期的大型 class header all es 影响了流程与指标以及 AI 和 DB。",
        vault_idf=idf_map,
        query_mode="focus",
    )
    for banned in ("很久没", "无所谓", "很难说", "骑回来", "读出来", "党们", "早期", "大型", "all", "class", "header", "es"):
        assert banned not in chips1, f"Low-signal term leaked into focus chips: {banned}"
    assert any(t in chips1 for t in ("流程", "指标", "ai", "db"))

    # 2. Cross-note linkable terms (df>=2) outrank unemphasized df==1 singletons even when singleton has max_idf
    _, chips2 = select_weighted_query_terms(
        "本文结合知识图谱、流程设计、指标体系与 AI 应用，顺带提及一个孤立词。",
        vault_idf=idf_map,
        query_mode="focus",
    )
    assert "孤立词" not in chips2[:4]
    assert "图谱" in chips2 and "流程" in chips2

