"""Tests for dual-stream directory-agnostic optimization and snippet sub-paragraph focus."""
from services.retrieval_service import RetrievalCandidate
from services.ranking.features import CandidateFeatures, FeatureBuilder
from services.ranking.related import RelatedRanker
from services.ranking.discover import DiscoverRanker
from services.ranking.labels import LabelResolver
from services.ranking.snippet_focus import select_focused_segment, split_display_segments


def _make_cand(path: str, vec, sem: float = 0.8, lex: float = 0.5, tags=None, links=None, source_text="body"):
    return RetrievalCandidate(
        path=path,
        title=path.split("/")[-1].replace(".md", ""),
        snippet=source_text,
        vector=vec,
        semantic_score=sem,
        lexical_score=lex,
        matched_chunk_index=0,
        tags=tags or [],
        links=links or [],
        full_path=path,
        source_text=source_text,
    )


def test_related_defers_near_duplicates_but_backfills_if_short():
    # Two near-identical vectors (cos = 1.0) and one distinct vector
    c1 = _make_cand("a.md", [1.0, 0.0, 0.0], sem=0.95)
    c2_dup = _make_cand("b_dup.md", [0.999, 0.01, 0.0], sem=0.92)
    c3_distinct = _make_cand("c.md", [0.0, 1.0, 0.0], sem=0.80)

    feats = [
        CandidateFeatures(c1, 0.95, 0.95, 0.5, is_direct_link=False, tag_overlap=0),
        CandidateFeatures(c2_dup, 0.92, 0.92, 0.5, is_direct_link=False, tag_overlap=0),
        CandidateFeatures(c3_distinct, 0.80, 0.80, 0.5, is_direct_link=False, tag_overlap=0),
    ]

    # When top_k=2, near-duplicate c2_dup yields to distinct c3_distinct
    top2 = RelatedRanker.rank(feats, top_k=2)
    assert [f.candidate.path for f in top2] == ["a.md", "c.md"]

    # When top_k=3, deferred c2_dup backfills so valid cards are not lost
    top3 = RelatedRanker.rank(feats, top_k=3)
    assert [f.candidate.path for f in top3] == ["a.md", "c.md", "b_dup.md"]


def test_discover_hard_excludes_direct_links_and_works_in_flat_vault():
    # Flat vault: all notes in root (no subdirectories)
    c_rel = _make_cand("top.md", [1.0, 0.0, 0.0], sem=0.90)
    c_direct = _make_cand("linked.md", [0.0, 1.0, 0.0], sem=0.85, links=["current.md"])
    c_novel = _make_cand("novel.md", [0.0, 0.0, 1.0], sem=0.75, links=["ConceptA.md"])

    feats = FeatureBuilder.build_features(
        candidates=[c_rel, c_direct, c_novel],
        current_path="current.md",
        current_links=["ConceptA.md"],
        rerank_scores=[3.0, 2.5, 1.5],
        hub_targets=set(),
        rare_tags=set(),
    )
    related = RelatedRanker.rank(feats, top_k=1)
    assert [r.candidate.path for r in related] == ["top.md"]

    discover = DiscoverRanker.rank(feats, related_selected=related, current_path="current.md", top_k=2)
    # Direct link is hard-excluded; flat-vault 2-hop bridge note surfaces cleanly
    assert [d.candidate.path for d in discover] == ["novel.md"]
    assert discover[0].labels == ["CONCEPT_BRIDGE:concepta"]


def test_hub_targets_filtered_from_concept_bridge():
    c_hub_only = _make_cand("other.md", [0.0, 1.0, 0.0], sem=0.7, links=["Home.md"])
    c_real_bridge = _make_cand("real.md", [0.0, 0.0, 1.0], sem=0.7, links=["Home.md", "Attention.md"])

    feats = FeatureBuilder.build_features(
        candidates=[c_hub_only, c_real_bridge],
        current_path="curr.md",
        current_links=["Home.md", "Attention.md"],
        hub_targets={"home"},
        rare_tags=set(),
    )
    assert feats[0].shared_links_count == 0
    assert feats[0].concept_bridge_target is None
    assert feats[1].shared_links_count == 1
    assert feats[1].concept_bridge_target == "attention"


def test_snippet_focus_selects_relevant_subparagraph_and_preserves_code():
    merged_chunk = (
        "今天天气不错，记录一些日常流水账。\n\n"
        "关键结论：LanceDB 0.29.2 的 table.optimize() 在活跃保留窗口内会复制 FTS 索引导致磁盘翻倍。\n\n"
        "下周计划整理桌面文件。"
    )
    focus, snippet = select_focused_segment(
        merged_chunk,
        query_text="为什么 LanceDB 优化后磁盘占用了两倍",
        matched_terms=["LanceDB", "FTS"],
        idf_map={"lancedb": 3.5, "fts": 3.0},
    )
    assert "LanceDB 0.29.2" in focus
    assert "天气不错" not in focus
    assert "整理桌面" not in focus
    assert "LanceDB 0.29.2" in snippet

    # Compact list (>220 chars, >=3 items) splits cleanly by item
    compact_list = "\n".join([
        "- 第一条关于日常会议安排与日程提醒的普通说明文字，长度超过八十个字符以确保触发列表切分边界检查。",
        "- 第二条核心灵感：使用 ONNX Runtime 融合计算图可以将 CPU 向量推理延迟从 16ms 降至 3.4ms。",
        "- 第三条关于周末采购清单与杂项待办事项的记录文本，同样保持足够长度以模拟真实紧凑列表笔记。",
    ])
    segments = split_display_segments(compact_list)
    assert len(segments) == 3
    focus_item, _ = select_focused_segment(
        compact_list,
        query_text="ONNX Runtime 加速 CPU 推理",
        matched_terms=["ONNX", "Runtime"],
    )
    assert "ONNX Runtime" in focus_item
    assert "采购清单" not in focus_item


def test_model_cache_dirs_default_under_engine_models_and_support_override(monkeypatch, tmp_path):
    from config import model_config
    from services import onnx_runtime

    monkeypatch.delenv("SEMANTIX_MODELS_DIR", raising=False)
    hf_dir = model_config.get_hf_cache_dir()
    onnx_dir = onnx_runtime.get_onnx_cache_dir()
    assert hf_dir.name == "hub" and hf_dir.parent.name == "models"
    assert onnx_dir.name == "onnx" and onnx_dir.parent.name == "models"

    custom_root = tmp_path / "custom_models"
    monkeypatch.setenv("SEMANTIX_MODELS_DIR", str(custom_root))
    assert model_config.get_hf_cache_dir() == custom_root / "hub"
    assert onnx_runtime.get_onnx_cache_dir() == custom_root / "onnx"
    assert model_config.embedding_load_options("BAAI/bge-m3")["cache_folder"] == str(custom_root / "hub")
    assert model_config.reranker_load_options("BAAI/bge-reranker-v2-m3")["cache_folder"] == str(custom_root / "hub")
