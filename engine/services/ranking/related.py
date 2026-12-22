from typing import List, Optional
import numpy as np
from services.ranking.features import CandidateFeatures
from services.ranking.labels import LabelResolver
from config import ranking_config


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
    ) -> List[CandidateFeatures]:
        if not features or top_k <= 0:
            return []

        for feat in features:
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

            feat.relevance_score = min(1.0, relevance + bonus)

        sorted_feats = sorted(features, key=lambda f: f.relevance_score, reverse=True)

        base_min = (
            ranking_config.RELATED_MIN_RELEVANCE
            if is_reranked
            else ranking_config.RELATED_FAST_MIN_RELEVANCE
        )
        link_min = (
            ranking_config.RELATED_DIRECT_LINK_THRESHOLD
            if is_reranked
            else ranking_config.RELATED_FAST_DIRECT_LINK_THRESHOLD
        )

        selected: List[CandidateFeatures] = []
        selected_vecs: List[np.ndarray] = []
        deferred: List[CandidateFeatures] = []

        for feat in sorted_feats:
            min_thresh = link_min if feat.is_direct_link else base_min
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
