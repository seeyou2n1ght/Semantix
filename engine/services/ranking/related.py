from typing import List
from services.ranking.features import CandidateFeatures
from services.ranking.labels import LabelResolver
from config import ranking_config


class RelatedRanker:
    """
    Related 强相关流精排器：
    聚焦当前思考点，综合语义匹配、精排 Logits 与词面特征，输出高度相关的笔记。
    针对有/无 Reranker 区分独立拒答门控，防止纯 Bi-Encoder 余弦底噪误召回。
    """

    @staticmethod
    def rank(
        features: List[CandidateFeatures],
        top_k: int = 4,
        rerank_weight: float = ranking_config.RELATED_RERANK_WEIGHT,
        semantic_weight: float = ranking_config.RELATED_SEMANTIC_WEIGHT,
        lexical_weight: float = ranking_config.RELATED_LEXICAL_WEIGHT,
        is_reranked: bool = True,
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
            if feat.is_same_folder:
                bonus += ranking_config.RELATED_SAME_FOLDER_BOOST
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
        for feat in sorted_feats:
            min_thresh = link_min if feat.is_direct_link else base_min
            if feat.relevance_score >= min_thresh:
                selected.append(feat)
            if len(selected) >= top_k:
                break

        for feat in selected:
            feat.labels = LabelResolver.resolve_related_labels(feat)

        return selected
