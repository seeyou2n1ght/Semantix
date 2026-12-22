from typing import Dict, List, Optional
import re
import numpy as np
from services.ranking.features import CandidateFeatures
from services.ranking.labels import LabelResolver
from config import ranking_config

_CJK_CHAR_RE = re.compile(r"[\u4e00-\u9fff]")
_ASCII_LETTER_RE = re.compile(r"[a-zA-Z]")


def is_ascii_query(query_text: Optional[str]) -> bool:
    """True for Latin/ASCII queries without CJK characters (tolerates stray fullwidth punctuation)."""
    if not query_text or not query_text.strip():
        return False
    return bool(_ASCII_LETTER_RE.search(query_text)) and not bool(_CJK_CHAR_RE.search(query_text))


def _normalize_vector(vec) -> Optional[np.ndarray]:
    if vec is None or len(vec) == 0:
        return None
    arr = np.asarray(vec, dtype=np.float32)
    norm = float(np.linalg.norm(arr))
    if norm <= 0.0:
        return None
    return arr / norm


class RelatedRanker:
    """
    Related 强相关流精排器：
    聚焦当前思考点，综合语义匹配、精排 Logits 与词面特征，输出高度相关的笔记。
    针对有/无 Reranker 区分独立拒答门控，并对高阈值近重复候选做顺延去冗余。
    """

    @staticmethod
    def rank(
        features: List[CandidateFeatures],
        top_k: int = 4,
        rerank_weight: float = ranking_config.RELATED_RERANK_WEIGHT,
        semantic_weight: float = ranking_config.RELATED_SEMANTIC_WEIGHT,
        lexical_weight: float = ranking_config.RELATED_LEXICAL_WEIGHT,
        is_reranked: bool = True,
        near_duplicate_threshold: float = ranking_config.RELATED_NEAR_DUPLICATE_THRESHOLD,
        min_relevance: Optional[float] = None,
        direct_link_threshold: Optional[float] = None,
        fast_lexical_guard: bool = False,
        min_rerank_norm: Optional[float] = None,
        query_text: Optional[str] = None,
        extra_bonus_by_path: Optional[Dict[str, float]] = None,
    ) -> List[CandidateFeatures]:
        if not features or top_k <= 0:
            return []

        query_is_ascii = is_ascii_query(query_text)
        cross_lingual_ids: set[int] = set()

        for feat in features:
            cand_sample = (feat.candidate.snippet or feat.candidate.title or "")
            # Cross-lingual renormalization only applies when reranker logits are available;
            # in fast mode (rr_norm == sem_norm), renormalizing would inflate 0.85*sem to 1.0*sem
            # and cause high false positives on out-of-vault English negative queries.
            is_cross_lingual = (
                is_reranked
                and query_is_ascii
                and feat.lexical_norm == 0.0
                and bool(_CJK_CHAR_RE.search(cand_sample))
            )
            if is_cross_lingual:
                cross_lingual_ids.add(id(feat))
                # Cross-lingual ASCII->CJK queries naturally have lexical_norm=0; renormalize weights
                # so relevant bilingual notes do not lose 15% of their score ceiling.
                non_lex_total = rerank_weight + semantic_weight
                if non_lex_total > 0:
                    eff_rr_w = rerank_weight / non_lex_total
                    eff_sem_w = semantic_weight / non_lex_total
                else:
                    eff_rr_w, eff_sem_w = 0.55, 0.45
                relevance = eff_rr_w * feat.rerank_norm + eff_sem_w * feat.semantic_norm
            else:
                relevance = (
                    rerank_weight * feat.rerank_norm
                    + semantic_weight * feat.semantic_norm
                    + lexical_weight * feat.lexical_norm
                )
            bonus = 0.0
            if feat.tag_overlap > 0:
                bonus += min(
                    feat.tag_overlap * ranking_config.RELATED_TAG_OVERLAP_BOOST,
                    ranking_config.RELATED_MAX_TAG_BOOST,
                )
            if extra_bonus_by_path:
                bonus += float(extra_bonus_by_path.get(feat.candidate.path, 0.0))

            feat.relevance_score = min(1.0, relevance + bonus)

        sorted_feats = sorted(features, key=lambda f: f.relevance_score, reverse=True)

        base_min = (
            min_relevance
            if min_relevance is not None
            else (
                ranking_config.RELATED_MIN_RELEVANCE
                if is_reranked
                else ranking_config.RELATED_FAST_MIN_RELEVANCE
            )
        )
        link_min = (
            direct_link_threshold
            if direct_link_threshold is not None
            else (
                ranking_config.RELATED_DIRECT_LINK_THRESHOLD
                if is_reranked
                else ranking_config.RELATED_FAST_DIRECT_LINK_THRESHOLD
            )
        )
        resolved_min_rerank = (
            float(min_rerank_norm)
            if min_rerank_norm is not None
            else (ranking_config.RELATED_MIN_RERANK_NORM if is_reranked else 0.0)
        )

        selected: List[CandidateFeatures] = []
        selected_vecs: List[np.ndarray] = []
        deferred: List[CandidateFeatures] = []

        for feat in sorted_feats:
            if is_reranked and resolved_min_rerank > 0.0 and not (feat.is_direct_link and min_rerank_norm is None):
                eff_min_rr = resolved_min_rerank
                if (
                    id(feat) in cross_lingual_ids
                    and feat.semantic_norm >= ranking_config.SEARCH_CROSS_LINGUAL_MIN_SEMANTIC
                ):
                    eff_min_rr = min(eff_min_rr, ranking_config.SEARCH_CROSS_LINGUAL_MIN_RERANK_NORM)
                if feat.rerank_norm < eff_min_rr:
                    continue
            min_thresh = link_min if feat.is_direct_link else base_min
            if (
                not is_reranked
                and fast_lexical_guard
                and feat.lexical_norm >= ranking_config.SEARCH_FAST_LEXICAL_FLOOR
            ):
                min_thresh = min(min_thresh, ranking_config.SEARCH_FAST_LEXICAL_MIN_RELEVANCE)
            if feat.relevance_score < min_thresh:
                continue

            cand_vec = _normalize_vector(feat.candidate.vector)
            is_near_dup = False
            if cand_vec is not None and selected_vecs and near_duplicate_threshold < 1.0:
                for sv in selected_vecs:
                    if len(sv) == len(cand_vec) and float(np.dot(sv, cand_vec)) >= near_duplicate_threshold:
                        is_near_dup = True
                        break

            if is_near_dup:
                deferred.append(feat)
                continue

            selected.append(feat)
            if cand_vec is not None:
                selected_vecs.append(cand_vec)
            if len(selected) >= top_k:
                break

        # 若去冗余后数量不足 top_k，从顺延池补足，避免候选较少时平白丢卡
        if len(selected) < top_k and deferred:
            for feat in deferred:
                selected.append(feat)
                if len(selected) >= top_k:
                    break

        for feat in selected:
            feat.labels = LabelResolver.resolve_related_labels(feat)

        return selected
