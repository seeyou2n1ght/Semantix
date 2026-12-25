from concurrent.futures import ThreadPoolExecutor
import logging
import os
import time
from collections import Counter
from typing import Callable, Iterator, List, Dict, Any, Optional, Set, Tuple
from services.embedding_service import embedding_service
from services.reranker_service import reranker_service, SearchPreemptedError
from services.retrieval_service import RetrievalService, RetrievalCandidate
from services.graph_service import vault_graph_service
from services.ranking.features import FeatureBuilder, CandidateFeatures
from services.ranking.related import RelatedRanker, is_ascii_query
from services.ranking.discover import DiscoverRanker
from services.ranking.snippet_focus import select_focused_segment
from config import ranking_config

logger = logging.getLogger("semantix")
_NOTE_SCAN_EXECUTOR = ThreadPoolExecutor(max_workers=4, thread_name_prefix="semantix-notescan")


def shutdown_executors() -> None:
    """Release module-level note-scan thread pool during graceful engine shutdown."""
    _NOTE_SCAN_EXECUTOR.shutdown(wait=False, cancel_futures=True)


class RadarPipeline:
    """
    统一双流检索与排序管线：
    Embedding -> 双路召回 -> RRF 聚合 -> 阈值保底与按需双块精排 -> 场景自适应分流（focus / search）。
    """

    def __init__(self, retrieval_svc: RetrievalService):
        self.retrieval_svc = retrieval_svc

    @staticmethod
    def _build_card_dict(
        f: CandidateFeatures,
        channel: str,
        *,
        query_text: str,
        display_query_terms: List[str],
        idf_map: Optional[Dict[str, float]],
        matched_terms: List[str],
        include_labels: bool = True,
    ) -> Dict[str, Any]:
        score = f.relevance_score if channel == "related" else f.discover_score
        raw_source = f.candidate.source_text or f.candidate.snippet
        focus_text, focused_snippet = select_focused_segment(
            raw_source,
            query_text=query_text,
            matched_terms=matched_terms,
            query_terms=display_query_terms,
            idf_map=idf_map,
        )
        return {
            "id": f.candidate.path,
            "path": f.candidate.path,
            "title": f.candidate.title,
            "snippet": focused_snippet or f.candidate.snippet,
            "source_text": f.candidate.source_text,
            "focus_text": focus_text or None,
            "score": round(float(score), 4),
            "labels": f.labels if include_labels else [],
            "matched_chunk_index": f.candidate.matched_chunk_index,
            "matched_terms": matched_terms,
        }

    def _get_vault_graph_signals(self, vault_id: str) -> Tuple[Set[str], Optional[Set[str]], bool]:
        storage = getattr(self.retrieval_svc, "storage", None)
        if storage is None or not isinstance(self.retrieval_svc, RetrievalService):
            return set(), None, False
        try:
            hub_targets, rare_tags, has_multi_tld = vault_graph_service.get_vault_signal_stats(storage, vault_id)
            return hub_targets, rare_tags, has_multi_tld
        except Exception:
            return set(), None, False

    def _get_vault_idf_map(self, vault_id: str) -> Optional[Dict[str, float]]:
        storage = getattr(self.retrieval_svc, "storage", None)
        if storage is None or not hasattr(storage, "get_vault_lexical_snapshot"):
            return None
        try:
            snapshot = storage.get_vault_lexical_snapshot(vault_id)
            return getattr(snapshot, "idf", None)
        except Exception:
            return None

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
        current_tags: Optional[List[str]] = None,
        hub_targets: Optional[Set[str]] = None,
        rare_tags: Optional[Set[str]] = None,
        has_multi_tld: bool = False,
        query_text: Optional[str] = None,
    ) -> List[RetrievalCandidate]:
        """
        构造精排候选池：
        1. 取 RRF 头部 rerank_limit 篇；
        2. 阈值触发式尾部替补：保护未入选但纯向量 Top-K 且达标的候选（纯 ASCII 主动搜索适当放宽以保护跨语言召回）；
        3. Focus 模式下从池外额外补录最多 DISCOVER_EXTRA_RERANK_BUDGET 篇非 Hub 2-hop / 稀有标签候选。
        """
        if len(candidates) <= rerank_limit:
            return list(candidates)

        shortlist = list(candidates[:rerank_limit])
        shortlist_paths = {c.path for c in shortlist}
        overflow = candidates[rerank_limit:]

        is_ascii_search = query_mode == "search" and is_ascii_query(query_text)
        guard_top_k = (
            ranking_config.SEARCH_ASCII_SEMANTIC_GUARD_TOP_K
            if is_ascii_search
            else ranking_config.SHORTLIST_SEMANTIC_GUARD_TOP_K
        )
        guard_min_cos = (
            ranking_config.SEARCH_ASCII_SEMANTIC_GUARD_MIN_COSINE
            if is_ascii_search
            else ranking_config.SHORTLIST_SEMANTIC_GUARD_MIN_COSINE
        )

        # 阈值触发式尾部替补（避免纯语义高分笔记因词面弱而饿死在池外）
        vec_top_overflow = sorted(
            overflow, key=lambda c: c.semantic_score, reverse=True
        )[:guard_top_k]
        guard_candidates = [
            c for c in vec_top_overflow
            if c.semantic_score >= guard_min_cos
        ]
        replace_cursor = len(shortlist) - 1
        for gc in guard_candidates:
            if replace_cursor < max(1, rerank_limit - guard_top_k):
                break
            if gc.path in shortlist_paths:
                continue
            if gc.semantic_score > shortlist[replace_cursor].semantic_score + ranking_config.SHORTLIST_SEMANTIC_GUARD_MARGIN:
                shortlist_paths.discard(shortlist[replace_cursor].path)
                shortlist[replace_cursor] = gc
                shortlist_paths.add(gc.path)
                replace_cursor -= 1

        # Focus 模式：为 Discover 独立补录非 Hub 2-hop / 稀有标签候选（与目录层级解耦）
        if query_mode == "focus" and ranking_config.DISCOVER_EXTRA_RERANK_BUDGET > 0:
            curr_dir = os.path.dirname(current_path).replace("\\", "/").strip("/") if current_path else ""
            curr_tld = curr_dir.split("/")[0] if curr_dir else ""
            hub_set = hub_targets or set()
            curr_links_norm = {
                os.path.splitext(p)[0].replace("\\", "/").strip("/").lower()
                for p in (current_links or []) if p
            }
            curr_links_filtered = {
                t for t in curr_links_norm
                if t not in hub_set and os.path.basename(t) not in hub_set
            }
            curr_links_unresolved = {
                os.path.splitext(os.path.basename(p))[0].lower()
                for p in (current_links or [])
                if p and "/" not in p.replace("\\", "/")
            }
            curr_links_unresolved = {t for t in curr_links_unresolved if t not in hub_set}
            curr_tags_norm = {t.lstrip("#").lower() for t in (current_tags or []) if t}
            curr_rare_tags = (curr_tags_norm & rare_tags) if rare_tags is not None else curr_tags_norm

            def _discover_priority(c: RetrievalCandidate) -> Tuple[int, float]:
                c_links_norm = {
                    os.path.splitext(p)[0].replace("\\", "/").strip("/").lower()
                    for p in (c.links or []) if p
                }
                c_links_unresolved = {
                    os.path.splitext(os.path.basename(p))[0].lower()
                    for p in (c.links or [])
                    if p and "/" not in p.replace("\\", "/")
                }
                has_bridge = bool(
                    (curr_links_filtered and (curr_links_filtered & c_links_norm))
                    or (curr_links_unresolved and (curr_links_unresolved & c_links_unresolved))
                )
                c_tags_norm = {t.lstrip("#").lower() for t in (c.tags or []) if t}
                has_rare_tag = bool(curr_rare_tags and (curr_rare_tags & c_tags_norm))
                priority = (2 if has_bridge else 0) + (1 if has_rare_tag else 0)
                tie = 0.0
                if has_multi_tld and curr_tld:
                    c_dir = os.path.dirname(c.path).replace("\\", "/").strip("/")
                    c_tld = c_dir.split("/")[0] if c_dir else ""
                    if c_tld and c_tld != curr_tld:
                        tie = 0.03
                return (priority, c.semantic_score + tie)

            remaining = [c for c in candidates if c.path not in shortlist_paths]
            remaining_scored = [(c, _discover_priority(c)) for c in remaining]
            remaining_scored.sort(key=lambda item: item[1], reverse=True)
            extra = [
                c for c, (priority, _) in remaining_scored
                if priority > 0 or c.semantic_score >= ranking_config.DISCOVER_EXTRA_MIN_SEMANTIC or c.lexical_score > 0
            ][: ranking_config.DISCOVER_EXTRA_RERANK_BUDGET]
            shortlist.extend(extra)

        return shortlist

    def _format_rerank_passage(self, candidate: RetrievalCandidate) -> str:
        passage = candidate.source_text or candidate.snippet
        snippet = self._truncate_head_tail(
            passage, ranking_config.RERANK_PASSAGE_MAX_CHARS
        )
        return f"[{candidate.full_path or candidate.title}]\n{snippet}"

    def _run_rerank_with_dual_passage(
        self,
        rerank_query: str,
        pool: List[RetrievalCandidate],
        dual_passage_limit: Optional[int] = None,
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> Tuple[Optional[List[float]], List[RetrievalCandidate]]:
        """
        对候选池执行 CrossEncoder 精排；对核心候选池内存在显著强词面块的文档执行按需双块精排并取高分块。
        """
        pairs_meta: List[Tuple[int, bool]] = []  # (pool_idx, is_alt)
        texts: List[str] = []
        max_dual_idx = len(pool) if dual_passage_limit is None else dual_passage_limit
        for idx, c in enumerate(pool):
            pairs_meta.append((idx, False))
            texts.append(self._format_rerank_passage(c))
            alt = c.alt_lexical_passage
            if (
                idx < max_dual_idx
                and alt is not None
                and alt.lexical_score > 0
                and alt.lexical_score > c.lexical_score * 1.15
                and alt.snippet != c.snippet
            ):
                pairs_meta.append((idx, True))
                texts.append(self._format_rerank_passage(alt))

        if cancel_check is not None:
            try:
                raw_scores = reranker_service.predict_scores(rerank_query, texts, cancel_check=cancel_check)
            except TypeError:
                raw_scores = reranker_service.predict_scores(rerank_query, texts)
        else:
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
                    alt.semantic_score = max(alt.semantic_score, pool[pool_idx].semantic_score)
                    winning_pool[pool_idx] = alt

        return [float(s if s is not None else -10.0) for s in best_scores], winning_pool

    def _rank_recalled_candidates(
        self,
        *,
        vault_id: str,
        query_text: str,
        structured_query_text: str,
        normalized_mode: str,
        candidates: List[RetrievalCandidate],
        display_query_terms: List[str],
        warnings: List[str],
        started: float,
        embedded: float,
        recalled: float,
        current_path: Optional[str],
        current_tags: Optional[List[str]],
        current_links: Optional[List[str]],
        top_k_related: int,
        top_k_discover: int,
        ranking_mode: str,
        mmr_lambda: float,
        vectors_out: Optional[Dict[str, List[float]]],
        cancel_check: Optional[Callable[[], bool]],
    ) -> Dict[str, Any]:
        local_warnings = list(warnings)
        candidate_count = len(candidates)
        if not candidates:
            return {
                "related": [],
                "discover": [],
                "query_terms": display_query_terms,
                "query_mode": normalized_mode,
                "warnings": local_warnings,
            }

        # 3. 精排（含阈值触发式保底、按需双块竞争、Focus 模式 Discover 独立补录）
        hub_targets, rare_tags, has_multi_tld = (
            self._get_vault_graph_signals(vault_id)
            if normalized_mode == "focus"
            else (set(), None, False)
        )
        rerank_scores: Optional[List[float]] = None
        ranked_candidates = list(candidates)
        if ranking_mode != "fast":
            if normalized_mode == "search":
                rerank_limit = (
                    ranking_config.SEARCH_RERANK_LIMIT_HIGH_QUALITY
                    if ranking_mode == "high_quality"
                    else ranking_config.SEARCH_RERANK_LIMIT_BALANCED
                )
            else:
                rerank_limit = (
                    ranking_config.RERANK_LIMIT_HIGH_QUALITY
                    if ranking_mode == "high_quality"
                    else ranking_config.RERANK_LIMIT_BALANCED
                )
            dual_passage_limit = (
                ranking_config.RERANK_DUAL_PASSAGE_LIMIT_HIGH_QUALITY
                if ranking_mode == "high_quality"
                else ranking_config.RERANK_DUAL_PASSAGE_LIMIT_BALANCED
            )
            pool_for_rerank = self._select_rerank_shortlist(
                candidates=ranked_candidates,
                rerank_limit=rerank_limit,
                query_mode=normalized_mode,
                current_path=None if normalized_mode == "search" else current_path,
                current_links=None if normalized_mode == "search" else current_links,
                current_tags=None if normalized_mode == "search" else current_tags,
                hub_targets=hub_targets,
                rare_tags=rare_tags,
                has_multi_tld=has_multi_tld,
                query_text=query_text,
            )
            rerank_query = self._truncate_head_tail(
                structured_query_text, ranking_config.RERANK_QUERY_MAX_CHARS
            )
            try:
                rerank_scores, winning_pool = self._run_rerank_with_dual_passage(
                    rerank_query,
                    pool_for_rerank,
                    dual_passage_limit=dual_passage_limit,
                    cancel_check=cancel_check,
                )
                if rerank_scores is not None:
                    ranked_candidates = winning_pool
            except SearchPreemptedError:
                raise
            except Exception as e:
                logger.error("Reranking failed (%s), fallback to base semantic.", e)
                rerank_scores = None
            if rerank_scores is None:
                local_warnings.append("reranker_unavailable")

        is_reranked = rerank_scores is not None
        reranked = time.perf_counter()

        # 4. 特征构建
        features = FeatureBuilder.build_features(
            candidates=ranked_candidates,
            current_path=None if normalized_mode == "search" else current_path,
            current_tags=None if normalized_mode == "search" else current_tags,
            current_links=None if normalized_mode == "search" else current_links,
            rerank_scores=rerank_scores,
            query_text=query_text,
            hub_targets=hub_targets,
            rare_tags=rare_tags,
        )

        # 5. 场景自适应分流
        if normalized_mode == "search":
            search_limit = max(top_k_related, top_k_related + top_k_discover)
            search_min_rel = (
                ranking_config.SEARCH_MIN_RELEVANCE
                if is_reranked
                else ranking_config.SEARCH_FAST_MIN_RELEVANCE
            )
            related_selected = RelatedRanker.rank(
                features=features,
                top_k=search_limit,
                is_reranked=is_reranked,
                min_relevance=search_min_rel,
                fast_lexical_guard=True,
                min_rerank_norm=ranking_config.SEARCH_MIN_RERANK_NORM,
                query_text=query_text,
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
            (reranked - recalled) * 1000, (time.perf_counter() - reranked) * 1000, local_warnings,
        )

        idf_map = self._get_vault_idf_map(vault_id)
        include_labels = normalized_mode != "search"

        if vectors_out is not None:
            for f in discover_selected:
                if f.candidate.vector:
                    vectors_out[f.candidate.path] = f.candidate.vector

        return {
            "related": [
                self._build_card_dict(
                    f, "related",
                    query_text=query_text,
                    display_query_terms=display_query_terms,
                    idf_map=idf_map,
                    matched_terms=f.candidate.matched_terms,
                    include_labels=include_labels,
                )
                for f in related_selected
            ],
            "discover": [
                self._build_card_dict(
                    f, "discover",
                    query_text=query_text,
                    display_query_terms=display_query_terms,
                    idf_map=idf_map,
                    matched_terms=f.candidate.matched_terms,
                    include_labels=include_labels,
                )
                for f in discover_selected
            ],
            "query_terms": display_query_terms,
            "query_mode": normalized_mode,
            "warnings": local_warnings,
        }

    def _recall_candidates_stage(
        self,
        *,
        vault_id: str,
        query_text: str,
        normalized_mode: str,
        current_path: Optional[str],
        title: Optional[str],
        heading: Optional[str],
        current_tags: Optional[List[str]],
        current_links: Optional[List[str]],
        exclude_paths: Optional[List[str]],
        enable_adaptive_filtering: bool,
        custom_stopwords: Optional[List[str]],
        suppressed_display_terms: Optional[List[str]],
        precomputed_query_vector: Optional[List[float]],
    ) -> Tuple[str, List[RetrievalCandidate], List[str], List[str], float, float, float]:
        warnings: List[str] = []
        started = time.perf_counter()
        structured_query_text = (
            query_text
            if normalized_mode == "search"
            else self._build_structured_query(query_text, title=title, heading=heading)
        )

        prestarted_fts = None
        if precomputed_query_vector is None and isinstance(self.retrieval_svc, RetrievalService):
            prestarted_fts = self.retrieval_svc.start_fts_recall(
                vault_id=vault_id,
                query_text=query_text,
                exclude_paths=exclude_paths,
                candidate_limit=ranking_config.RECALL_CANDIDATE_LIMIT,
                custom_stopwords=custom_stopwords,
                title=None if normalized_mode == "search" else title,
                heading=None if normalized_mode == "search" else heading,
                query_mode=normalized_mode,
                suppressed_display_terms=suppressed_display_terms,
            )

        try:
            query_vector = (
                precomputed_query_vector
                if precomputed_query_vector is not None
                else embedding_service.encode_query(structured_query_text)
            )
        except Exception:
            if prestarted_fts is not None:
                prestarted_fts.cancel()
            raise
        embedded = time.perf_counter()

        meta_out: Dict[str, Any] = {}
        retrieve_kwargs: Dict[str, Any] = dict(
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
            query_mode=normalized_mode,
            suppressed_display_terms=suppressed_display_terms,
        )
        if prestarted_fts is not None:
            retrieve_kwargs["prestarted_fts"] = prestarted_fts
        if isinstance(self.retrieval_svc, RetrievalService) and normalized_mode != "search":
            retrieve_kwargs["current_path"] = current_path
            retrieve_kwargs["current_links"] = current_links
            retrieve_kwargs["current_tags"] = current_tags
        candidates = self.retrieval_svc.retrieve_candidates(**retrieve_kwargs)
        recalled = time.perf_counter()
        display_query_terms = meta_out.get("query_terms", [])
        return structured_query_text, candidates, display_query_terms, warnings, started, embedded, recalled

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
        suppressed_display_terms: Optional[List[str]] = None,
        query_mode: str = "focus",
        precomputed_query_vector: Optional[List[float]] = None,
        vectors_out: Optional[Dict[str, List[float]]] = None,
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> Dict[str, Any]:
        normalized_mode = "search" if query_mode == "search" else "focus"
        if not query_text or not query_text.strip():
            return {"related": [], "discover": [], "query_terms": [], "query_mode": normalized_mode, "warnings": []}

        structured_query_text, candidates, display_query_terms, warnings, started, embedded, recalled = (
            self._recall_candidates_stage(
                vault_id=vault_id,
                query_text=query_text,
                normalized_mode=normalized_mode,
                current_path=current_path,
                title=title,
                heading=heading,
                current_tags=current_tags,
                current_links=current_links,
                exclude_paths=exclude_paths,
                enable_adaptive_filtering=enable_adaptive_filtering,
                custom_stopwords=custom_stopwords,
                suppressed_display_terms=suppressed_display_terms,
                precomputed_query_vector=precomputed_query_vector,
            )
        )
        return self._rank_recalled_candidates(
            vault_id=vault_id,
            query_text=query_text,
            structured_query_text=structured_query_text,
            normalized_mode=normalized_mode,
            candidates=candidates,
            display_query_terms=display_query_terms,
            warnings=warnings,
            started=started,
            embedded=embedded,
            recalled=recalled,
            current_path=current_path,
            current_tags=current_tags,
            current_links=current_links,
            top_k_related=top_k_related,
            top_k_discover=top_k_discover,
            ranking_mode=ranking_mode,
            mmr_lambda=mmr_lambda,
            vectors_out=vectors_out,
            cancel_check=cancel_check,
        )

    def execute_stream(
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
        suppressed_display_terms: Optional[List[str]] = None,
        query_mode: str = "focus",
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> Iterator[Dict[str, Any]]:
        """Two-stage progressive generator: runs recall once, yields Stage 1 fast results, then Stage 2 reranked results."""
        normalized_mode = "search" if query_mode == "search" else "focus"
        if not query_text or not query_text.strip():
            yield {"stage": "final", "related": [], "discover": [], "query_terms": [], "query_mode": normalized_mode, "warnings": []}
            return

        # Run embedding + Vector/FTS/Graph recall once and reuse across Stage 1 and Stage 2.
        structured_query_text, candidates, display_query_terms, warnings, started, embedded, recalled = (
            self._recall_candidates_stage(
                vault_id=vault_id,
                query_text=query_text,
                normalized_mode=normalized_mode,
                current_path=current_path,
                title=title,
                heading=heading,
                current_tags=current_tags,
                current_links=current_links,
                exclude_paths=exclude_paths,
                enable_adaptive_filtering=enable_adaptive_filtering,
                custom_stopwords=custom_stopwords,
                suppressed_display_terms=suppressed_display_terms,
                precomputed_query_vector=None,
            )
        )

        stage1 = self._rank_recalled_candidates(
            vault_id=vault_id,
            query_text=query_text,
            structured_query_text=structured_query_text,
            normalized_mode=normalized_mode,
            candidates=candidates,
            display_query_terms=display_query_terms,
            warnings=warnings,
            started=started,
            embedded=embedded,
            recalled=recalled,
            current_path=current_path,
            current_tags=current_tags,
            current_links=current_links,
            top_k_related=top_k_related,
            top_k_discover=top_k_discover,
            ranking_mode="fast",
            mmr_lambda=mmr_lambda,
            vectors_out=None,
            cancel_check=None,
        )
        if ranking_mode == "fast" or not candidates:
            yield {"stage": "final", **stage1}
            return

        yield {"stage": "recall", **stage1}
        if cancel_check is not None and cancel_check():
            return

        stage2 = self._rank_recalled_candidates(
            vault_id=vault_id,
            query_text=query_text,
            structured_query_text=structured_query_text,
            normalized_mode=normalized_mode,
            candidates=candidates,
            display_query_terms=display_query_terms,
            warnings=warnings,
            started=started,
            embedded=embedded,
            recalled=recalled,
            current_path=current_path,
            current_tags=current_tags,
            current_links=current_links,
            top_k_related=top_k_related,
            top_k_discover=top_k_discover,
            ranking_mode=ranking_mode,
            mmr_lambda=mmr_lambda,
            vectors_out=None,
            cancel_check=cancel_check,
        )
        yield {"stage": "final", **stage2}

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
        suppressed_display_terms: Optional[List[str]] = None,
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> Dict[str, Any]:
        """
        单次批量全篇扫描：
        1. 单次批量向量化所有分段；
        2. 分段轻量召回并按路径聚合多段共识度与最佳匹配段落；
        3. 跨全篇去重候选池执行单次统一 CrossEncoder 精排与全局 MMR。
        """
        started = time.perf_counter()
        bounded_parts = [p.strip() for p in parts if p and p.strip()][:20]
        if not bounded_parts:
            return {"related": [], "discover": [], "query_terms": [], "query_mode": "focus", "warnings": []}

        if len(bounded_parts) == 1:
            return self.execute(
                vault_id=vault_id,
                query_text=bounded_parts[0],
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
                suppressed_display_terms=suppressed_display_terms,
                query_mode="focus",
                cancel_check=cancel_check,
            )

        all_warnings: List[str] = []
        term_counts: Counter = Counter()
        term_first_seen: Dict[str, int] = {}

        # 1. 单次批量向量化所有分段（真实 RetrievalService 下同时预启动各分段 FTS 召回，实现流水线重叠）
        structured_parts = [
            self._build_structured_query(part, title=title) for part in bounded_parts
        ]
        per_part_limit = ranking_config.NOTE_SCAN_PART_RECALL_LIMIT
        use_parallel_scan = isinstance(self.retrieval_svc, RetrievalService) and len(bounded_parts) > 1
        prestarted_fts_list: List[Any] = [None] * len(bounded_parts)
        if use_parallel_scan:
            prestarted_fts_list = [
                self.retrieval_svc.start_fts_recall(
                    vault_id=vault_id,
                    query_text=part,
                    exclude_paths=exclude_paths,
                    candidate_limit=per_part_limit,
                    custom_stopwords=custom_stopwords,
                    title=title,
                    heading=None,
                    query_mode="focus",
                    suppressed_display_terms=suppressed_display_terms,
                )
                for part in bounded_parts
            ]
        try:
            if hasattr(embedding_service, "encode_queries"):
                part_vectors: List[Optional[List[float]]] = list(embedding_service.encode_queries(structured_parts))
            else:
                part_vectors = [embedding_service.encode_query(sp) for sp in structured_parts]
        except Exception:
            for fut in prestarted_fts_list:
                if fut is not None:
                    fut.cancel()
            raise
        embedded = time.perf_counter()
        if cancel_check is not None and cancel_check():
            for fut in prestarted_fts_list:
                if fut is not None:
                    fut.cancel()
            raise SearchPreemptedError("Note scan preempted after embedding")

        # 2. 分段轻量召回（真实 RetrievalService 下并行拉取，并在首段附带单次图谱桥接召回，按原分段顺序确定性归并）
        valid_parts = [
            (idx, part, structured_part, part_vec, fts_fut)
            for idx, (part, structured_part, part_vec, fts_fut) in enumerate(
                zip(bounded_parts, structured_parts, part_vectors, prestarted_fts_list)
            )
            if part_vec is not None
        ]

        def _recall_one_part(item: Tuple[int, str, str, List[float], Any]):
            part_idx, part_txt, structured_part_txt, p_vec, fts_fut = item
            p_warnings: List[str] = []
            m_out: Dict[str, Any] = {}
            call_kwargs: Dict[str, Any] = dict(
                vault_id=vault_id,
                query_vector=p_vec,
                query_text=part_txt,
                enable_adaptive_filtering=True,
                custom_stopwords=custom_stopwords,
                exclude_paths=exclude_paths,
                candidate_limit=per_part_limit,
                warnings=p_warnings,
                title=title,
                heading=None,
                meta_out=m_out,
                suppressed_display_terms=suppressed_display_terms,
            )
            if fts_fut is not None:
                call_kwargs["prestarted_fts"] = fts_fut
            if part_idx == 0 and isinstance(self.retrieval_svc, RetrievalService):
                call_kwargs["current_path"] = current_path
                call_kwargs["current_links"] = current_links
                call_kwargs["current_tags"] = current_tags
            p_cands = self.retrieval_svc.retrieve_candidates(**call_kwargs)
            return structured_part_txt, p_cands, p_warnings, m_out

        if use_parallel_scan and len(valid_parts) > 1:
            part_results = list(_NOTE_SCAN_EXECUTOR.map(_recall_one_part, valid_parts))
        else:
            part_results = [_recall_one_part(item) for item in valid_parts]

        merged_by_path: Dict[str, Dict[str, Any]] = {}
        for structured_part, part_candidates, part_warnings, meta_out in part_results:
            for w in part_warnings:
                if w not in all_warnings:
                    all_warnings.append(w)
            for term in meta_out.get("query_terms", []):
                term_counts[term] += 1
                term_first_seen.setdefault(term, len(term_first_seen))

            for cand in part_candidates:
                entry = merged_by_path.get(cand.path)
                if entry is None:
                    merged_by_path[cand.path] = {
                        "candidate": cand,
                        "hits": 1,
                        "best_query": structured_part,
                        "best_rrf": cand.rrf_score,
                        "best_sem": cand.semantic_score,
                        "part_candidates": [cand],
                    }
                else:
                    entry["hits"] += 1
                    entry["part_candidates"].append(cand)
                    is_better = (
                        cand.rrf_score > entry["best_rrf"] + 1e-6
                        or (abs(cand.rrf_score - entry["best_rrf"]) <= 1e-6 and cand.semantic_score > entry["best_sem"])
                    )
                    if is_better:
                        entry["candidate"] = cand
                        entry["best_query"] = structured_part
                        entry["best_rrf"] = cand.rrf_score
                        entry["best_sem"] = cand.semantic_score
        recalled = time.perf_counter()

        display_query_terms = [
            term for term, _ in sorted(
                term_counts.items(),
                key=lambda kv: (-kv[1], term_first_seen[kv[0]]),
            )
        ][:4]

        if not merged_by_path:
            return {
                "related": [],
                "discover": [],
                "query_terms": display_query_terms,
                "query_mode": "focus",
                "warnings": all_warnings,
            }

        # 按共识加权 RRF 排序，形成全篇统一去重候选池（保留 matched_terms 惰性求值至最终入选卡片）
        merged_entries = list(merged_by_path.values())
        for entry in merged_entries:
            cand = entry["candidate"]
            consensus_rrf_bonus = min(0.015, 0.004 * (entry["hits"] - 1))
            entry["consensus_rrf"] = cand.rrf_score + consensus_rrf_bonus
        merged_entries.sort(key=lambda e: (e["consensus_rrf"], e["best_sem"]), reverse=True)
        candidates = [entry["candidate"] for entry in merged_entries]
        hits_by_path = {entry["candidate"].path: entry["hits"] for entry in merged_entries}
        best_query_by_path = {entry["candidate"].path: entry["best_query"] for entry in merged_entries}
        part_cands_by_path = {entry["candidate"].path: entry["part_candidates"] for entry in merged_entries}

        if cancel_check is not None and cancel_check():
            raise SearchPreemptedError("Note scan preempted before reranking")
        # 3. 单次统一去重 CrossEncoder 精排（每个唯一候选与其最佳匹配分段配对）
        hub_targets, rare_tags, has_multi_tld = self._get_vault_graph_signals(vault_id)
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
                query_mode="focus",
                current_path=current_path,
                current_links=current_links,
                current_tags=current_tags,
                hub_targets=hub_targets,
                rare_tags=rare_tags,
                has_multi_tld=has_multi_tld,
            )
            dual_passage_limit = (
                ranking_config.RERANK_DUAL_PASSAGE_LIMIT_HIGH_QUALITY
                if ranking_mode == "high_quality"
                else ranking_config.RERANK_DUAL_PASSAGE_LIMIT_BALANCED
            )
            try:
                if hasattr(reranker_service, "predict_pair_scores"):
                    pairs_meta: List[Tuple[int, bool]] = []
                    pairs: List[List[str]] = []
                    for idx, c in enumerate(pool_for_rerank):
                        q_str = self._truncate_head_tail(
                            best_query_by_path[c.path], ranking_config.RERANK_QUERY_MAX_CHARS
                        )
                        pairs_meta.append((idx, False))
                        pairs.append([q_str, self._format_rerank_passage(c)])
                        alt = c.alt_lexical_passage
                        if (
                            idx < dual_passage_limit
                            and alt is not None
                            and alt.lexical_score > 0
                            and alt.lexical_score > c.lexical_score * 1.15
                            and alt.snippet != c.snippet
                        ):
                            pairs_meta.append((idx, True))
                            pairs.append([q_str, self._format_rerank_passage(alt)])
                    try:
                        raw_scores = reranker_service.predict_pair_scores(pairs, cancel_check=cancel_check)
                    except TypeError:
                        raw_scores = reranker_service.predict_pair_scores(pairs)
                    if raw_scores is not None:
                        if len(raw_scores) != len(pairs):
                            raise ValueError("Reranker score count does not match note-scan candidate count")
                        best_scores: List[Optional[float]] = [None] * len(pool_for_rerank)
                        winning_pool = list(pool_for_rerank)
                        for score, (pool_idx, is_alt) in zip(raw_scores, pairs_meta):
                            prev = best_scores[pool_idx]
                            if prev is None or score > prev:
                                best_scores[pool_idx] = score
                                if is_alt and pool_for_rerank[pool_idx].alt_lexical_passage is not None:
                                    alt = pool_for_rerank[pool_idx].alt_lexical_passage
                                    alt.rrf_score = pool_for_rerank[pool_idx].rrf_score
                                    alt.hit_count = pool_for_rerank[pool_idx].hit_count
                                    alt.semantic_score = max(alt.semantic_score, pool_for_rerank[pool_idx].semantic_score)
                                    winning_pool[pool_idx] = alt
                        rerank_scores = [float(s if s is not None else -10.0) for s in best_scores]
                        candidates = winning_pool
                else:
                    fallback_query = self._truncate_head_tail(
                        structured_parts[0], ranking_config.RERANK_QUERY_MAX_CHARS
                    )
                    try:
                        rerank_scores = reranker_service.predict_scores(
                            fallback_query,
                            [self._format_rerank_passage(c) for c in pool_for_rerank],
                            cancel_check=cancel_check,
                        )
                    except TypeError:
                        rerank_scores = reranker_service.predict_scores(
                            fallback_query, [self._format_rerank_passage(c) for c in pool_for_rerank]
                        )
                    if rerank_scores is not None:
                        if len(rerank_scores) != len(pool_for_rerank):
                            raise ValueError("Reranker score count does not match note-scan candidate count")
                        candidates = pool_for_rerank
            except SearchPreemptedError:
                raise
            except Exception as e:
                logger.error("Note-scan reranking failed (%s), fallback to base semantic.", e)
                rerank_scores = None
            if rerank_scores is None and "reranker_unavailable" not in all_warnings:
                all_warnings.append("reranker_unavailable")
        reranked = time.perf_counter()

        is_reranked = rerank_scores is not None
        combined_query_preview = " ".join(bounded_parts[:4])[:800]

        # 4. 统一特征构建 + 共识度加权（注入 RelatedRanker 以保留近重复去重） + 严格互斥双流 + 全局 MMR
        features = FeatureBuilder.build_features(
            candidates=candidates,
            current_path=current_path,
            current_tags=current_tags,
            current_links=current_links,
            rerank_scores=rerank_scores,
            query_text=combined_query_preview,
            hub_targets=hub_targets,
            rare_tags=rare_tags,
        )

        consensus_bonus_by_path = {
            path: min(
                ranking_config.NOTE_SCAN_CONSENSUS_MAX,
                ranking_config.NOTE_SCAN_CONSENSUS_STEP * (hits - 1),
            )
            for path, hits in hits_by_path.items()
            if hits > 1
        }
        related_selected = RelatedRanker.rank(
            features=features,
            top_k=top_k_related,
            is_reranked=is_reranked,
            extra_bonus_by_path=consensus_bonus_by_path,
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
            "Note scan stages parts=%d mode=%s merged=%d ranked=%d embed_ms=%.2f recall_ms=%.2f rerank_ms=%.2f rank_ms=%.2f warnings=%s",
            len(bounded_parts), ranking_mode, len(merged_by_path), len(features),
            (embedded - started) * 1000, (recalled - embedded) * 1000,
            (reranked - recalled) * 1000, (time.perf_counter() - reranked) * 1000, all_warnings,
        )

        def _materialize_merged_terms(path: str) -> List[str]:
            merged_terms: List[str] = []
            for pc in part_cands_by_path.get(path, ()):
                for mt in pc.matched_terms:
                    if mt not in merged_terms:
                        merged_terms.append(mt)
                        if len(merged_terms) >= 6:
                            return merged_terms
            return merged_terms

        idf_map = self._get_vault_idf_map(vault_id)

        return {
            "related": [
                self._build_card_dict(
                    f, "related",
                    query_text=best_query_by_path.get(f.candidate.path, combined_query_preview),
                    display_query_terms=display_query_terms,
                    idf_map=idf_map,
                    matched_terms=_materialize_merged_terms(f.candidate.path),
                )
                for f in related_selected
            ],
            "discover": [
                self._build_card_dict(
                    f, "discover",
                    query_text=best_query_by_path.get(f.candidate.path, combined_query_preview),
                    display_query_terms=display_query_terms,
                    idf_map=idf_map,
                    matched_terms=_materialize_merged_terms(f.candidate.path),
                )
                for f in discover_selected
            ],
            "query_terms": display_query_terms,
            "query_mode": "focus",
            "warnings": all_warnings,
        }
