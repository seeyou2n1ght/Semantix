from typing import List
from services.ranking.features import CandidateFeatures
from config import ranking_config


class LabelResolver:
    """
    负责在分流后赋予机器标签码 (Label Codes)，解耦后端业务规则与前端 UI 多语言文本。
    遵循单徽章预算法则 (Badge Budget <= 1)，通过优先级仲裁输出唯一的最高认知价值徽章。
    """

    @staticmethod
    def _resolve(
        feat: CandidateFeatures,
        island_score: float,
        island_threshold: float,
        allow_island: bool = False,
    ) -> List[str]:
        if feat.is_title_mentioned and feat.relevance_score >= ranking_config.LABEL_MISSING_LINK_MIN_REL:
            return ["MISSING_LINK"]
        if feat.shared_links_count > 0 and not feat.is_direct_link:
            if feat.concept_bridge_target:
                return [f"CONCEPT_BRIDGE:{feat.concept_bridge_target}"]
            return ["CONCEPT_BRIDGE"]
        if feat.is_cross_domain and feat.relevance_score >= ranking_config.LABEL_CROSS_DOMAIN_MIN_REL:
            return ["CROSS_DOMAIN"]
        if feat.tag_overlap > 0:
            return ["TOPIC_TAG"]
        if allow_island and feat.is_island and feat.is_cross_domain and island_score >= island_threshold:
            return ["ISLAND_WAKE"]
        return []

    @staticmethod
    def resolve_related_labels(feat: CandidateFeatures) -> List[str]:
        return LabelResolver._resolve(feat, feat.relevance_score, 0.50, allow_island=False)

    @staticmethod
    def resolve_discover_labels(feat: CandidateFeatures) -> List[str]:
        return LabelResolver._resolve(feat, feat.discover_score, 0.45, allow_island=True)
