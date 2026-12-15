import logging
import os
import time
from typing import List, Dict, Any, Optional, Tuple
from services.embedding_service import embedding_service
from services.reranker_service import reranker_service
from services.retrieval_service import RetrievalService, RetrievalCandidate
from services.ranking.features import FeatureBuilder, CandidateFeatures
from services.ranking.related import RelatedRanker
from services.ranking.discover import DiscoverRanker
from services.ranking.mmr import select_by_mmr
from config import ranking_config

logger = logging.getLogger("semantix")


class RadarPipeline:
    """
    统一双流检索与排序管线：
    Embedding -> 双路召回 -> RRF 聚合 -> 阈值保底与按需双块精排 -> 场景自适应分流（focus / search）。
    """

    def __init__(self, retrieval_svc: RetrievalService):
        self.retrieval_svc = retrieval_svc

    @staticmethod
    def _build_structured_query(
        query_text: str, title: Optional[str] = None, heading: Optional[str] = None
    ) -> str:
        if not (title or heading):
            return query_text
        file_basename = title.strip() if title else ""
        if file_basename.lower().endswith(".md"):
            file_basename = file_basename[:-3]
        heading_part = f" [{heading.strip()}]" if heading and heading.strip() else ""
        prefix = (
            f"[{file_basename}]{heading_part}\n"
            if file_basename
            else (f"{heading_part.strip()}\n" if heading_part else "")
        )
        return f"{prefix}{query_text}"

    @staticmethod
    def _truncate_head_tail(text: str, max_chars: int) -> str:
        """保留首尾关键语义，避免长查询后半段问题被直接切掉。"""
        if len(text) <= max_chars:
            return text
        head_len = int(max_chars * 0.65)
        tail_len = max(40, max_chars - head_len - 5)
        return f"{text[:head_len].rstrip()} ... {text[-tail_len:].lstrip()}"

    @staticmethod
    def _select_rerank_shortlist(
        candidates: List[RetrievalCandidate],
        rerank_limit: int,
        query_mode: str,
        current_path: Optional[str] = None,
        current_links: Optional[List[str]] = None,
    ) -> List[RetrievalCandidate]:
        """
        构造精排候选池：
        1. 取 RRF 头部 rerank_limit 篇；
        2. 阈值触发式尾部替补：保护未入选但纯向量 Top-3 且余弦 >= 0.65 的高语义候选；
        3. Focus 模式下从池外额外补录最多 DISCOVER_EXTRA_RERANK_BUDGET 篇跨目录/2-hop 候选。
        """
        if len(candidates) <= rerank_limit:
            return list(candidates)

        shortlist = list(candidates[:rerank_limit])
        shortlist_paths = {c.path for c in shortlist}
        overflow = candidates[rerank_limit:]

        # 阈值触发式尾部替补（避免纯语义高分笔记因词面弱而饿死在池外）
        vec_top_overflow = sorted(
            overflow, key=lambda c: c.semantic_score, reverse=True
        )[: ranking_config.SHORTLIST_SEMANTIC_GUARD_TOP_K]
        guard_candidates = [
            c for c in vec_top_overflow
            if c.semantic_score >= ranking_config.SHORTLIST_SEMANTIC_GUARD_MIN_COSINE
        ]
        replace_cursor = len(shortlist) - 1
        for gc in guard_candidates:
            if replace_cursor < max(1, rerank_limit - ranking_config.SHORTLIST_SEMANTIC_GUARD_TOP_K):
                break
            if gc.path in shortlist_paths:
                continue
            if gc.semantic_score > shortlist[replace_cursor].semantic_score + 0.05:
                shortlist_paths.discard(shortlist[replace_cursor].path)
                shortlist[replace_cursor] = gc
                shortlist_paths.add(gc.path)
                replace_cursor -= 1

        # Focus 模式：为 Discover 独立补录跨目录 / 2-hop 共同引用候选
        if query_mode == "focus" and ranking_config.DISCOVER_EXTRA_RERANK_BUDGET > 0:
            curr_dir = os.path.dirname(current_path).replace("\\", "/").strip("/") if current_path else ""
            curr_tld = curr_dir.split("/")[0] if curr_dir else ""
            curr_links_norm = {
                os.path.splitext(p)[0].replace("\\", "/").strip("/").lower()
                for p in (current_links or []) if p
            }

            def _discover_priority(c: RetrievalCandidate) -> Tuple[int, float]:
                c_dir = os.path.dirname(c.path).replace("\\", "/").strip("/")
                c_tld = c_dir.split("/")[0] if c_dir else ""
                c_links_norm = {
                    os.path.splitext(p)[0].replace("\\", "/").strip("/").lower()
                    for p in (c.links or []) if p
                }
                has_bridge = bool(curr_links_norm and (curr_links_norm & c_links_norm))
                is_cross = bool(curr_tld and c_tld and curr_tld != c_tld)
                priority = (2 if has_bridge else 0) + (1 if is_cross else 0)
                return (priority, c.semantic_score)

            remaining = [c for c in candidates if c.path not in shortlist_paths]
            remaining.sort(key=_discover_priority, reverse=True)
            extra = [
                c for c in remaining
                if c.semantic_score >= 0.35 or c.lexical_score > 0
            ][: ranking_config.DISCOVER_EXTRA_RERANK_BUDGET]
            shortlist.extend(extra)

        return shortlist

    def _run_rerank_with_dual_passage(
        self,
        rerank_query: str,
        pool: List[RetrievalCandidate],
    ) -> Tuple[Optional[List[float]], List[RetrievalCandidate]]:
        """
        对候选池执行 CrossEncoder 精排；对存在独立强词面块的少数文档执行按需双块精排并取高分块。
        """
        pairs_meta: List[Tuple[int, bool]] = []  # (pool_idx, is_alt)
        texts: List[str] = []
        for idx, c in enumerate(pool):
            pairs_meta.append((idx, False))
            texts.append(f"[{c.full_path or c.title}]\n{c.snippet}")
            if (
                c.alt_lexical_passage is not None
                and c.alt_lexical_passage.lexical_score > 0
                and c.alt_lexical_passage.snippet != c.snippet
            ):
                alt = c.alt_lexical_passage
                pairs_meta.append((idx, True))
                texts.append(f"[{alt.full_path or alt.title}]\n{alt.snippet}")

        raw_scores = reranker_service.predict_scores(rerank_query, texts)
        if raw_scores is None:
            return None, pool
        if len(raw_scores) != len(texts):
            raise ValueError("Reranker score count does not match candidate count")

        best_scores: List[Optional[float]] = [None] * len(pool)
        winning_pool = list(pool)
        for score, (pool_idx, is_alt) in zip(raw_scores, pairs_meta):
            prev = best_scores[pool_idx]
            if prev is None or score > prev:
                best_scores[pool_idx] = score
                if is_alt and pool[pool_idx].alt_lexical_passage is not None:
                    alt = pool[pool_idx].alt_lexical_passage
                    alt.rrf_score = pool[pool_idx].rrf_score
                    alt.hit_count = pool[pool_idx].hit_count
                    winning_pool[pool_idx] = alt

        return [float(s if s is not None else -10.0) for s in best_scores], winning_pool

    def execute(
        self,
        vault_id: str,
        query_text: str,
        current_path: Optional[str] = None,
        title: Optional[str] = None,
        heading: Optional[str] = None,
        current_tags: Optional[List[str]] = None,
        current_links: Optional[List[str]] = None,
        exclude_paths: Optional[List[str]] = None,
        top_k_related: int = 4,
        top_k_discover: int = 4,
        ranking_mode: str = "balanced",
        mmr_lambda: float = 0.65,
        enable_adaptive_filtering: bool = True,
        custom_stopwords: Optional[List[str]] = None,
        query_mode: str = "focus",
    ) -> Dict[str, Any]:
        warnings: List[str] = []
        started = time.perf_counter()
        normalized_mode = "search" if query_mode == "search" else "focus"
        if not query_text or not query_text.strip():
            return {"related": [], "discover": [], "query_terms": [], "query_mode": normalized_mode, "warnings": []}

        # 1. 构建对称上下文 Query（主动搜索模式不拼接当前打开文件的标题前缀，避免干扰）
        structured_query_text = (
            query_text
            if normalized_mode == "search"
            else self._build_structured_query(query_text, title=title, heading=heading)
        )

        query_vector = embedding_service.encode_query(structured_query_text)
        embedded = time.perf_counter()

        # 2. 双路召回与聚合
        meta_out: Dict[str, Any] = {}
        candidates = self.retrieval_svc.retrieve_candidates(
            vault_id=vault_id,
            query_vector=query_vector,
            query_text=query_text,
            enable_adaptive_filtering=enable_adaptive_filtering,
            custom_stopwords=custom_stopwords,
            exclude_paths=exclude_paths,
            candidate_limit=ranking_config.RECALL_CANDIDATE_LIMIT,
            warnings=warnings,
            title=None if normalized_mode == "search" else title,
            heading=None if normalized_mode == "search" else heading,
            meta_out=meta_out,
        )
        recalled = time.perf_counter()
        display_query_terms = meta_out.get("query_terms", [])
        candidate_count = len(candidates)
        if not candidates:
            return {
                "related": [],
                "discover": [],
                "query_terms": display_query_terms,
                "query_mode": normalized_mode,
                "warnings": warnings,
            }

        # 3. 精排（含阈值触发式保底、按需双块竞争、Focus 模式 Discover 独立补录）
        rerank_scores: Optional[List[float]] = None
        if ranking_mode != "fast":
            rerank_limit = (
                ranking_config.RERANK_LIMIT_HIGH_QUALITY
                if ranking_mode == "high_quality"
                else ranking_config.RERANK_LIMIT_BALANCED
            )
            pool_for_rerank = self._select_rerank_shortlist(
                candidates=candidates,
                rerank_limit=rerank_limit,
                query_mode=normalized_mode,
                current_path=None if normalized_mode == "search" else current_path,
                current_links=None if normalized_mode == "search" else current_links,
            )
            rerank_query = self._truncate_head_tail(
                structured_query_text, ranking_config.RERANK_QUERY_MAX_CHARS
            )
            try:
                rerank_scores, winning_pool = self._run_rerank_with_dual_passage(rerank_query, pool_for_rerank)
                if rerank_scores is not None:
                    candidates = winning_pool
            except Exception as e:
                logger.error("Reranking failed (%s), fallback to base semantic.", e)
                rerank_scores = None
            if rerank_scores is None:
                warnings.append("reranker_unavailable")

        is_reranked = rerank_scores is not None
        reranked = time.perf_counter()

        # 4. 特征构建
        features = FeatureBuilder.build_features(
            candidates=candidates,
            current_path=None if normalized_mode == "search" else current_path,
            current_tags=None if normalized_mode == "search" else current_tags,
            current_links=None if normalized_mode == "search" else current_links,
            rerank_scores=rerank_scores,
            query_text=query_text,
        )

        # 5. 场景自适应分流
        if normalized_mode == "search":
            search_limit = max(top_k_related, top_k_related + top_k_discover)
            related_selected = RelatedRanker.rank(
                features=features,
                top_k=search_limit,
                is_reranked=is_reranked,
            )
            discover_selected: List[CandidateFeatures] = []
        else:
            related_selected = RelatedRanker.rank(
                features=features,
                top_k=top_k_related,
                is_reranked=is_reranked,
            )
            discover_selected = DiscoverRanker.rank(
                all_features=features,
                related_selected=related_selected,
                current_path=current_path,
                top_k=top_k_discover,
                mmr_lambda=mmr_lambda,
                is_reranked=is_reranked,
            )

        logger.info(
            "Radar stages mode=%s query_mode=%s candidates=%d ranked=%d embed_ms=%.2f recall_ms=%.2f rerank_ms=%.2f rank_ms=%.2f warnings=%s",
            ranking_mode, normalized_mode, candidate_count, len(features),
            (embedded - started) * 1000, (recalled - embedded) * 1000,
            (reranked - recalled) * 1000, (time.perf_counter() - reranked) * 1000, warnings,
        )

        def to_card_dict(f: CandidateFeatures, channel: str) -> Dict[str, Any]:
            score = f.relevance_score if channel == "related" else f.discover_score
            return {
                "id": f.candidate.path,
                "path": f.candidate.path,
                "title": f.candidate.title,
                "snippet": f.candidate.snippet,
                "source_text": f.candidate.source_text,
                "score": round(float(score), 4),
                "labels": f.labels,
                "matched_chunk_index": f.candidate.matched_chunk_index,
                "matched_terms": f.candidate.matched_terms,
            }

        return {
            "related": [to_card_dict(f, "related") for f in related_selected],
            "discover": [to_card_dict(f, "discover") for f in discover_selected],
            "query_terms": display_query_terms,
            "query_mode": normalized_mode,
            "warnings": warnings,
        }

    def execute_note_scan(
        self,
        vault_id: str,
        parts: List[str],
        current_path: Optional[str] = None,
        title: Optional[str] = None,
        current_tags: Optional[List[str]] = None,
        current_links: Optional[List[str]] = None,
        exclude_paths: Optional[List[str]] = None,
        top_k_related: int = 4,
        top_k_discover: int = 4,
        ranking_mode: str = "balanced",
        mmr_lambda: float = 0.65,
        custom_stopwords: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        """
        单次批量全篇扫描：后端分段聚合多段命中共识度，并对 Discover 合并池执行全局 MMR。
        """
        bounded_parts = [p.strip() for p in parts if p and p.strip()][:20]
        if not bounded_parts:
            return {"related": [], "discover": [], "query_terms": [], "query_mode": "focus", "warnings": []}

        all_warnings: List[str] = []
        related_by_path: Dict[str, Dict[str, Any]] = {}
        discover_by_path: Dict[str, Dict[str, Any]] = {}
        discover_vectors: Dict[str, List[float]] = {}
        collected_terms: List[str] = []

        for part in bounded_parts:
            res = self.execute(
                vault_id=vault_id,
                query_text=part,
                current_path=current_path,
                title=title,
                current_tags=current_tags,
                current_links=current_links,
                exclude_paths=exclude_paths,
                top_k_related=top_k_related,
                top_k_discover=top_k_discover,
                ranking_mode=ranking_mode,
                mmr_lambda=mmr_lambda,
                custom_stopwords=custom_stopwords,
                query_mode="focus",
            )
            for w in res.get("warnings", []):
                if w not in all_warnings:
                    all_warnings.append(w)
            for t in res.get("query_terms", []):
                if t not in collected_terms:
                    collected_terms.append(t)

            for card in res.get("related", []):
                path = card["path"]
                entry = related_by_path.get(path)
                if entry is None:
                    related_by_path[path] = {"card": dict(card), "hits": 1, "max_score": card["score"]}
                else:
                    entry["hits"] += 1
                    if card["score"] > entry["max_score"]:
                        entry["max_score"] = card["score"]
                        entry["card"] = dict(card)

            for card in res.get("discover", []):
                path = card["path"]
                entry = discover_by_path.get(path)
                if entry is None:
                    discover_by_path[path] = {"card": dict(card), "hits": 1, "max_score": card["score"]}
                else:
                    entry["hits"] += 1
                    if card["score"] > entry["max_score"]:
                        entry["max_score"] = card["score"]
                        entry["card"] = dict(card)

        # 多段命中共识度加权（跨段多次命中的核心笔记优于单段偶发高分）
        def _consensus_score(entry: Dict[str, Any]) -> float:
            bonus = min(0.12, 0.04 * (entry["hits"] - 1))
            return min(1.0, round(entry["max_score"] + bonus, 4))

        related_items = []
        for entry in related_by_path.values():
            card = entry["card"]
            card["score"] = _consensus_score(entry)
            related_items.append(card)
        related_items.sort(key=lambda c: c["score"], reverse=True)
        final_related = related_items[:top_k_related]

        all_related_paths = set(related_by_path.keys())
        discover_pool = []
        for path, entry in discover_by_path.items():
            if path in all_related_paths:
                continue
            card = entry["card"]
            card["score"] = _consensus_score(entry)
            discover_pool.append(card)
        discover_pool.sort(key=lambda c: c["score"], reverse=True)

        # 对全篇 Discover 合并池执行全局 MMR（按 snippet 向量保证跨段主题真正打散）
        if len(discover_pool) > top_k_discover:
            try:
                vecs = embedding_service.encode([c["snippet"] or c["title"] for c in discover_pool])
                for c, vec in zip(discover_pool, vecs):
                    discover_vectors[c["path"]] = vec
                final_discover = select_by_mmr(
                    candidates=discover_pool,
                    get_vector=lambda c: discover_vectors.get(c["path"], []),
                    get_score=lambda c: c["score"],
                    top_k=top_k_discover,
                    lambda_param=mmr_lambda,
                )
            except Exception as e:
                logger.warning("Global MMR for note scan fell back to score sort: %s", e)
                final_discover = discover_pool[:top_k_discover]
        else:
            final_discover = discover_pool[:top_k_discover]

        return {
            "related": final_related,
            "discover": final_discover,
            "query_terms": collected_terms[:5],
            "query_mode": "focus",
            "warnings": all_warnings,
        }
