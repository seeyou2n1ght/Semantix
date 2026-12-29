from concurrent.futures import Future, ThreadPoolExecutor
from collections import OrderedDict
import logging
import os
from threading import Lock
from typing import List, Dict, Any, Optional, Callable, Tuple
import numpy as np
from services.lexical import (
    select_weighted_query_terms,
    highlight_terms,
    lexical_idf_coverage,
    precompute_idf_coverage_spec,
)
from storage.lancedb_storage import LanceDBStorage
from storage.arrow_rows import recall_rows
from services.graph_service import vault_graph_service
from config import ranking_config
from services.ranking.snippet_focus import truncate_snippet

logger = logging.getLogger("semantix")
_RECALL_EXECUTOR = ThreadPoolExecutor(max_workers=4, thread_name_prefix="semantix-recall")


def shutdown_executors() -> None:
    """Release module-level recall thread pool during graceful engine shutdown."""
    _RECALL_EXECUTOR.shutdown(wait=False, cancel_futures=True)


class RetrievalCandidate:
    """内部候选实体，承载粗排聚合后的完整上下文与特征"""
    def __init__(
        self,
        path: str,
        title: str,
        snippet: str,
        vector: List[float] | np.ndarray,
        semantic_score: float,
        lexical_score: float,
        matched_chunk_index: int,
        tags: List[str],
        links: List[str],
        full_path: str,
        hit_count: int = 1,
        rrf_score: float = 0.0,
        matched_terms: Optional[List[str]] = None,
        source_text: str = "",
        lexical_evidence_strength: float = 1.0,
        lexical_source: str = "",
        alt_lexical_passage: Optional["RetrievalCandidate"] = None,
    ):
        self.path = path
        self.title = title
        self.snippet = snippet
        self.vector = vector
        self.semantic_score = semantic_score
        self.lexical_score = lexical_score
        self.matched_chunk_index = matched_chunk_index
        self.tags = tags
        self.links = links
        self.full_path = full_path
        self.hit_count = hit_count
        self.rrf_score = rrf_score
        self._matched_terms = matched_terms or []
        self._matched_terms_factory: Optional[Callable[[], List[str]]] = None
        self.source_text = source_text
        self.lexical_evidence_strength = lexical_evidence_strength
        self.lexical_source = lexical_source
        self.alt_lexical_passage = alt_lexical_passage

    @property
    def matched_terms(self) -> List[str]:
        """Materialize display evidence only when the candidate is read."""
        if self._matched_terms_factory is not None:
            self._matched_terms = self._matched_terms_factory()
            self._matched_terms_factory = None
        return self._matched_terms

    @matched_terms.setter
    def matched_terms(self, terms: Optional[List[str]]) -> None:
        self._matched_terms = terms if terms is not None else []
        self._matched_terms_factory = None

    def defer_matched_terms(self, query: str, terms: List[str]) -> None:
        snippet = self.snippet
        self._matched_terms_factory = lambda: highlight_terms(query, snippet, terms)


class RetrievalService:
    """
    负责多路召回（Vector + FTS）以及候选分块向笔记级实体的聚合。
    结合 Vault 连续 IDF 做长 Query 瘦身，并保留按需双块精排候选。
    """

    def __init__(self, storage: LanceDBStorage):
        self.storage = storage
        # Query term extraction includes jieba POS segmentation and IDF weighting.
        # Keep a small vault-local plan cache because note scans and repeated
        # searches often reuse the same context while the lexical snapshot is stable.
        self._lexical_plan_cache: OrderedDict[tuple, tuple] = OrderedDict()
        self._lexical_plan_cache_lock = Lock()
        self._lexical_plan_cache_max = 128

    def _select_query_terms_cached(
        self,
        query_text: str,
        vault_idf: Dict[str, float],
        idf_stats: Optional[Tuple[float, float]],
        stopwords: set[str],
        title: Optional[str],
        heading: Optional[str],
        boilerplate_headings: Any,
        query_mode: str,
        vault_structural_terms: Any,
        suppressed_display_terms: Optional[List[str]],
    ) -> Tuple[List[str], List[str]]:
        # The IDF mapping is replaced atomically when lexical stats are refreshed,
        # so its identity is a cheap revision token for this in-process cache.
        key = (
            id(vault_idf),
            query_text or "",
            tuple(sorted(stopwords)),
            title or "",
            heading or "",
            query_mode,
            tuple(suppressed_display_terms or ()),
        )
        with self._lexical_plan_cache_lock:
            cached = self._lexical_plan_cache.get(key)
            if cached is not None and cached[2] is vault_idf:
                self._lexical_plan_cache.move_to_end(key)
                return list(cached[0]), list(cached[1])

        terms, display_terms = select_weighted_query_terms(
            query_text or "",
            vault_idf=vault_idf,
            stopwords=stopwords,
            title=title,
            heading=heading,
            boilerplate_headings=boilerplate_headings,
            query_mode=query_mode,
            vault_structural_terms=vault_structural_terms,
            suppressed_display_terms=suppressed_display_terms,
            idf_stats=idf_stats,
        )
        value = (tuple(terms), tuple(display_terms), vault_idf)
        with self._lexical_plan_cache_lock:
            self._lexical_plan_cache[key] = value
            self._lexical_plan_cache.move_to_end(key)
            while len(self._lexical_plan_cache) > self._lexical_plan_cache_max:
                self._lexical_plan_cache.popitem(last=False)
        return list(value[0]), list(value[1])

    def _create_snippet(self, parent_text: str, child_text: str) -> str:
        target = child_text.strip() if child_text and child_text.strip() else parent_text
        return truncate_snippet(target)

    @staticmethod
    def _apply_doc_diversity_guard(
        rows: List[Dict[str, Any]],
        max_per_doc: int = ranking_config.MAX_CHUNKS_PER_DOC_RECALL,
        target_limit: int = ranking_config.RECALL_CANDIDATE_LIMIT,
    ) -> List[Dict[str, Any]]:
        if target_limit <= 0:
            return []
        counts: Dict[str, int] = {}
        guarded: List[Dict[str, Any]] = []
        for r in rows:
            path = r.get("path", "")
            if path not in counts and len(counts) >= target_limit:
                continue
            if counts.get(path, 0) < max_per_doc:
                counts[path] = counts.get(path, 0) + 1
                guarded.append(r)
        return guarded

    def _recall_documents(
        self,
        fetch_rows: Callable[[str, int], List[Dict[str, Any]]],
        filter_expr: str,
        candidate_limit: int,
        warnings: Optional[List[str]] = None,
        channel: str = "recall",
    ) -> List[Dict[str, Any]]:
        rows: List[Dict[str, Any]] = []
        seen_paths: set[str] = set()
        # Short note-scan recalls do not need the full global overfetch budget.
        # Two chunks per document is the diversity bound, so 2x the requested
        # document count keeps enough refill headroom while avoiding oversized
        # Arrow reads for small candidate pools.
        fetch_limit = min(
            ranking_config.RECALL_OVERFETCH_LIMIT,
            max(candidate_limit, candidate_limit * ranking_config.MAX_CHUNKS_PER_DOC_RECALL),
        )
        for _ in range(ranking_config.RECALL_MAX_ROUNDS):
            scoped_filter = filter_expr
            if seen_paths:
                excluded = ", ".join(
                    f"'{self.storage._escape_sql_string(p)}'" for p in sorted(seen_paths)
                )
                scoped_filter += f" AND path NOT IN ({excluded})"
            try:
                batch = fetch_rows(scoped_filter, fetch_limit)
            except Exception:
                if not rows:
                    raise
                if warnings is not None:
                    warnings.append(f"{channel}_refill_incomplete")
                logger.warning("%s recall refill failed; retaining collected candidates", channel)
                break
            rows.extend(batch)
            seen_paths.update(row["path"] for row in batch)
            if len(seen_paths) >= candidate_limit or len(batch) < fetch_limit:
                break
        return self._apply_doc_diversity_guard(rows, target_limit=candidate_limit)

    def _build_filter_expr(self, vault_id: str, exclude_paths: Optional[List[str]] = None) -> str:
        where_clauses = [f"vault_id = '{self.storage._escape_sql_string(vault_id)}'"]
        if exclude_paths:
            formatted = ", ".join([f"'{self.storage._escape_sql_string(p)}'" for p in exclude_paths])
            where_clauses.append(f"path NOT IN ({formatted})")
        return " AND ".join(where_clauses)

    def _get_lexical_context(self, vault_id: str) -> Tuple[Dict[str, float], Optional[Tuple[float, float]], Any, Any]:
        if hasattr(self.storage, "get_vault_lexical_snapshot"):
            snap = self.storage.get_vault_lexical_snapshot(vault_id)
            return (
                snap["idf"],
                (snap["median_idf"], snap["max_idf"]),
                snap["boilerplate_headings"],
                snap["structural_terms"],
            )
        vault_idf = self.storage.get_vault_idf(vault_id) if hasattr(self.storage, "get_vault_idf") else {}
        boilerplate_headings = (
            self.storage.get_vault_boilerplate_headings(vault_id)
            if hasattr(self.storage, "get_vault_boilerplate_headings")
            else set()
        )
        vault_structural_terms = (
            self.storage.get_vault_structural_terms(vault_id)
            if hasattr(self.storage, "get_vault_structural_terms")
            else set()
        )
        return vault_idf, None, boilerplate_headings, vault_structural_terms

    def _execute_fts_channel(
        self,
        terms: List[str],
        filter_expr: str,
        candidate_limit: int,
    ) -> Tuple[List[Dict[str, Any]], bool, List[str]]:
        if not terms:
            return [], False, []
        local_warnings: List[str] = []
        try:
            fts_search_str = " ".join(terms)

            def fetch_fts(scoped_filter: str, limit: int) -> List[Dict[str, Any]]:
                return recall_rows(
                    self.storage.table.search(fts_search_str, query_type="fts")
                    .limit(limit)
                    .where(scoped_filter)
                    .to_arrow(),
                    vector_views=True,
                )

            rows = self._recall_documents(fetch_fts, filter_expr, candidate_limit, local_warnings, "lexical")
            return rows, True, local_warnings
        except Exception as e:
            logger.debug("FTS search unavailable or failed (%s), proceeding with vector-only.", e)
            local_warnings.append("lexical_unavailable")
            return [], False, local_warnings

    def start_fts_recall(
        self,
        vault_id: str,
        query_text: str = "",
        exclude_paths: Optional[List[str]] = None,
        candidate_limit: int = 40,
        custom_stopwords: Optional[List[str]] = None,
        title: Optional[str] = None,
        heading: Optional[str] = None,
        query_mode: str = "focus",
        suppressed_display_terms: Optional[List[str]] = None,
    ) -> Optional[Future]:
        """Asynchronously run lexical term extraction + FTS recall so it overlaps with query embedding."""
        if (
            self.storage.table is None
            or getattr(self.storage, "schema_incompatible_reason", None)
            or candidate_limit <= 0
        ):
            return None
        filter_expr = self._build_filter_expr(vault_id, exclude_paths)
        stops = set(custom_stopwords or [])

        def _task():
            vault_idf, idf_stats, boilerplate_headings, vault_structural_terms = self._get_lexical_context(vault_id)
            terms, display_terms = self._select_query_terms_cached(
                query_text, vault_idf, idf_stats, stops, title, heading,
                boilerplate_headings, query_mode, vault_structural_terms,
                suppressed_display_terms,
            )
            fts_rows, fts_succeeded, fts_warnings = self._execute_fts_channel(
                terms, filter_expr, candidate_limit
            )
            return terms, display_terms, fts_rows, fts_succeeded, fts_warnings, vault_idf, idf_stats

        return _RECALL_EXECUTOR.submit(_task)

    def _recall_bridge_rows(
        self, filter_expr: str, query_vector: List[float], paths: List[str], warnings: List[str],
    ) -> List[Dict[str, Any]]:
        """Keep each bridge's closest chunk. A long note cannot consume another note's quota."""
        remaining = dict.fromkeys(paths)
        best = {}
        # Each successful round removes at least one path, usually all of them.
        while remaining:
            escaped = ", ".join(f"'{self.storage._escape_sql_string(p)}'" for p in remaining)
            try:
                rows = recall_rows(
                    self.storage.table.search(query_vector).metric("cosine").bypass_vector_index()
                    .where(f"{filter_expr} AND path IN ({escaped})")
                    .limit(len(remaining) * ranking_config.MAX_CHUNKS_PER_DOC_RECALL).to_arrow(),
                    vector_views=True,
                )
            except Exception as exc:
                logger.warning("Graph bridge lookup failed (%s)", type(exc).__name__)
                break
            previous = len(remaining)
            for row in rows:
                path = row["path"]
                if path in remaining:
                    best[path] = row
                    del remaining[path]
            if len(remaining) == previous:
                break
        if remaining:
            warnings.append("graph_refill_incomplete")
        return [best[path] for path in paths if path in best]

    def retrieve_candidates(
        self,
        vault_id: str,
        query_vector: List[float],
        query_text: str = "",
        exclude_paths: Optional[List[str]] = None,
        candidate_limit: int = 40,
        min_similarity: float = 0.0,
        enable_adaptive_filtering: bool = True,
        custom_stopwords: Optional[List[str]] = None,
        warnings: Optional[List[str]] = None,
        title: Optional[str] = None,
        heading: Optional[str] = None,
        meta_out: Optional[Dict[str, Any]] = None,
        query_mode: str = "focus",
        suppressed_display_terms: Optional[List[str]] = None,
        prestarted_fts: Optional[Future] = None,
        current_path: Optional[str] = None,
        current_links: Optional[List[str]] = None,
        current_tags: Optional[List[str]] = None,
    ) -> List[RetrievalCandidate]:
        """
        执行 Vector 与 FTS 独立召回并通过标准 Reciprocal Rank Fusion (RRF) 融合。
        使用 Vault 连续 IDF 进行长 Query 瘦身与词面覆盖率计算。
        """
        if self.storage.table is None:
            raise RuntimeError("Search index is unavailable")
        if getattr(self.storage, "schema_incompatible_reason", None):
            raise RuntimeError(self.storage.schema_incompatible_reason)
        if candidate_limit <= 0:
            return []
        warnings = warnings if warnings is not None else []

        try:
            filter_expr = self._build_filter_expr(vault_id, exclude_paths)

            def _run_vector_channel():
                local_warnings: List[str] = []
                try:
                    def fetch_vector(scoped_filter: str, limit: int) -> List[Dict[str, Any]]:
                        # Existing vaults may have an IVF_HNSW_SQ index. Always request exact
                        # distances, including refills, without dropping or rewriting that index.
                        vec_query = (
                            self.storage.table.search(query_vector).metric("cosine")
                            .bypass_vector_index().limit(limit)
                        )
                        if min_similarity > 0:
                            vec_query = vec_query.distance_range(upper_bound=1.0 - min_similarity)
                        return recall_rows(vec_query.where(scoped_filter).to_arrow(), vector_views=True)

                    rows = self._recall_documents(fetch_vector, filter_expr, candidate_limit, local_warnings, "vector")
                    return rows, False, local_warnings
                except Exception as e:
                    logger.warning("Vector retrieval failed (%s)", e)
                    local_warnings.append("vector_unavailable")
                    return [], True, local_warnings

            if prestarted_fts is not None:
                # FTS + lexical extraction already started while query was embedding;
                # run vector recall immediately on current thread and join FTS.
                vector_rows, vector_failed, vec_warnings = _run_vector_channel()
                terms, display_terms, fts_rows, fts_succeeded, fts_warnings, vault_idf, idf_stats = (
                    prestarted_fts.result()
                )
                if meta_out is not None:
                    meta_out["query_terms"] = display_terms
            else:
                stops = set(custom_stopwords or [])
                vault_idf, idf_stats, boilerplate_headings, vault_structural_terms = self._get_lexical_context(vault_id)
                terms, display_terms = self._select_query_terms_cached(
                    query_text, vault_idf, idf_stats, stops, title, heading,
                    boilerplate_headings, query_mode, vault_structural_terms,
                    suppressed_display_terms,
                )
                if meta_out is not None:
                    meta_out["query_terms"] = display_terms

                if terms:
                    vec_future = _RECALL_EXECUTOR.submit(_run_vector_channel)
                    fts_future = _RECALL_EXECUTOR.submit(
                        self._execute_fts_channel, terms, filter_expr, candidate_limit
                    )
                    vector_rows, vector_failed, vec_warnings = vec_future.result()
                    fts_rows, fts_succeeded, fts_warnings = fts_future.result()
                else:
                    vector_rows, vector_failed, vec_warnings = _run_vector_channel()
                    fts_rows, fts_succeeded, fts_warnings = [], False, []

            warnings.extend(vec_warnings)
            warnings.extend(fts_warnings)

            if vector_failed and not fts_succeeded:
                raise RuntimeError("No retrieval channel is available")

            # 3. 执行 RRF 融合与文档分块聚合
            candidates = self._fuse_and_aggregate(
                vector_rows=vector_rows,
                fts_rows=fts_rows,
                min_similarity=min_similarity,
                query_vector=query_vector,
            )

            # 3b. 第 3 路召回（Focus 模式内存知识图谱桥接扩散）：将未命中前两路的高价值 2-hop 共引 / 稀有标签跨界笔记补入候选池
            if query_mode != "search" and (current_links or current_tags):
                existing_paths = {c.path for c in candidates}
                bridge_hits = vault_graph_service.find_bridge_paths(
                    self.storage,
                    vault_id,
                    current_path=current_path,
                    current_links=current_links,
                    current_tags=current_tags,
                    exclude_paths=exclude_paths,
                    already_recalled=existing_paths,
                    limit=ranking_config.DISCOVER_EXTRA_RERANK_BUDGET,
                )
                if bridge_hits:
                    bridge_scores = dict(bridge_hits)
                    bridge_rows = self._recall_bridge_rows(
                        filter_expr, query_vector, list(bridge_scores), warnings,
                    )
                    for bc in self._fuse_and_aggregate(bridge_rows, [], query_vector=query_vector):
                        # Graph matches stay eligible for Discover without dominating Related.
                        bc.rrf_score = min(0.010, 0.002 * bridge_scores[bc.path])
                        candidates.append(bc)
            max_idf = idf_stats[1] if idf_stats is not None else None
            coverage_spec = precompute_idf_coverage_spec(terms, vault_idf, max_idf=max_idf)
            for candidate in candidates:
                candidate.lexical_evidence_strength = lexical_idf_coverage(
                    candidate.lexical_source,
                    terms,
                    vault_idf,
                    precomputed=coverage_spec,
                    is_pretokenized=True,
                )
                candidate.defer_matched_terms(query_text or "", terms)
                if candidate.alt_lexical_passage is not None:
                    alt = candidate.alt_lexical_passage
                    alt.lexical_evidence_strength = lexical_idf_coverage(
                        alt.lexical_source,
                        terms,
                        vault_idf,
                        precomputed=coverage_spec,
                        is_pretokenized=True,
                    )
                    alt.defer_matched_terms(query_text or "", terms)
            return candidates
        except Exception as e:
            logger.error("Error during candidate retrieval: %s", e)
            raise

    def _fuse_and_aggregate(
        self,
        vector_rows: List[Dict[str, Any]],
        fts_rows: List[Dict[str, Any]],
        min_similarity: float = 0.0,
        rrf_k: float = ranking_config.RRF_K,
        query_vector: Optional[List[float]] = None,
    ) -> List[RetrievalCandidate]:
        """使用标准 Reciprocal Rank Fusion (k=60) 融合向量与词面分，并按文档路径聚合"""
        vec_rank_map: Dict[str, int] = {}
        for idx, row in enumerate(vector_rows):
            key = f"{row['path']}#{row.get('chunk_index', 0)}"
            vec_rank_map[key] = idx + 1

        fts_rank_map: Dict[str, int] = {}
        fts_scores: Dict[str, float] = {}
        for idx, row in enumerate(fts_rows):
            key = f"{row['path']}#{row.get('chunk_index', 0)}"
            fts_rank_map[key] = idx + 1
            fts_scores[key] = float(row.get("_score", 0.0))

        chunk_dict: Dict[str, Dict[str, Any]] = {}
        for r in vector_rows:
            key = f"{r['path']}#{r.get('chunk_index', 0)}"
            chunk_dict[key] = r
        for r in fts_rows:
            key = f"{r['path']}#{r.get('chunk_index', 0)}"
            if key not in chunk_dict:
                chunk_dict[key] = r

        doc_map: Dict[str, Dict[str, Any]] = {}
        passages_by_path: Dict[str, List[RetrievalCandidate]] = {}

        query_vec_unit: Optional[np.ndarray] = None
        if query_vector is not None and len(query_vector) > 0:
            qv = np.asarray(query_vector, dtype=np.float32)
            q_norm = float(np.linalg.norm(qv))
            if q_norm > 0.0:
                query_vec_unit = qv / q_norm

        # Batch-compute cosine similarity for FTS-only chunks missing _distance in one matrix multiply.
        fallback_sims: Dict[str, float] = {}
        if query_vec_unit is not None:
            q_dim = query_vec_unit.shape[0]
            missing_keys: List[str] = []
            missing_vecs: List[Any] = []
            for key, row in chunk_dict.items():
                if "_distance" not in row:
                    vec = row.get("vector")
                    if vec is not None and len(vec) == q_dim:
                        missing_keys.append(key)
                        missing_vecs.append(vec)
            if missing_vecs:
                mat = np.asarray(missing_vecs, dtype=np.float32)
                norms = np.linalg.norm(mat, axis=1)
                dots = mat @ query_vec_unit
                for k, dot_val, n_val in zip(missing_keys, dots.tolist(), norms.tolist()):
                    fallback_sims[k] = max(0.0, float(dot_val / n_val)) if n_val > 0.0 else 0.0

        for key, row in chunk_dict.items():
            path = row["path"]

            if "_distance" in row:
                similarity = max(0.0, 1.0 - float(row["_distance"]))
            elif key in fallback_sims:
                similarity = fallback_sims[key]
            elif query_vec_unit is not None and row.get("vector") is not None and len(row["vector"]):
                rv = np.asarray(row["vector"], dtype=np.float32)
                r_norm = float(np.linalg.norm(rv))
                similarity = max(0.0, float(np.dot(query_vec_unit, rv) / r_norm)) if r_norm > 0.0 else 0.0
            else:
                similarity = 0.0

            if min_similarity > 0 and key in vec_rank_map and similarity < min_similarity:
                continue

            lexical = fts_scores.get(key, 0.0)

            rrf_score = 0.0
            if key in vec_rank_map:
                rrf_score += 1.0 / (rrf_k + vec_rank_map[key])
            if key in fts_rank_map:
                rrf_score += 1.0 / (rrf_k + fts_rank_map[key])

            full_text = row.get("parent_text", row.get("text", ""))
            chunk_text = row.get("text", "")
            chunk_idx = row.get("chunk_index", 0)
            vector = row.get("vector", [])
            full_path = row.get("full_path", "")
            tags = row.get("tags", [])
            links = row.get("links", [])

            passages_by_path.setdefault(path, []).append(RetrievalCandidate(
                path=path,
                title=os.path.splitext(os.path.basename(path))[0],
                snippet=self._create_snippet(full_text, chunk_text),
                source_text=chunk_text,
                lexical_source=(row.get("fts_tokens") or LanceDBStorage.tokenize_for_fts(
                    f"{os.path.splitext(os.path.basename(path))[0]} {chunk_text}")),
                vector=vector,
                semantic_score=similarity,
                lexical_score=lexical,
                matched_chunk_index=chunk_idx,
                tags=tags,
                links=links,
                full_path=full_path,
                rrf_score=rrf_score,
            ))

            document = doc_map.setdefault(path, {"hit_count": 0, "rrf_score": 0.0})
            document["hit_count"] += 1
            document["rrf_score"] += rrf_score

        for doc in doc_map.values():
            if doc["hit_count"] >= 2:
                hit_bonus = min(
                    ranking_config.HIT_BONUS_MAX,
                    ranking_config.HIT_BONUS_STEP * (doc["hit_count"] - 1),
                )
                doc["rrf_score"] *= (1.0 + hit_bonus)

        candidates = []
        for path, item in doc_map.items():
            passages = passages_by_path[path]
            semantic_best = max(passages, key=lambda p: (p.semantic_score, p.rrf_score))
            lexical_best = max(passages, key=lambda p: (p.lexical_score, p.rrf_score))
            semantic_best.rrf_score = item["rrf_score"]
            semantic_best.hit_count = item["hit_count"]
            if (
                lexical_best.matched_chunk_index != semantic_best.matched_chunk_index
                and lexical_best.lexical_score > 0
            ):
                semantic_best.alt_lexical_passage = lexical_best
            candidates.append(semantic_best)
        candidates.sort(key=lambda c: c.rrf_score, reverse=True)
        return candidates
