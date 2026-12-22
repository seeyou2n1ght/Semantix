from typing import List
from services.ranking.features import CandidateFeatures
from config import ranking_config


class LabelResolver:
    """
    负责在分流后赋予机器标签码 (Label Codes)，解耦后端业务规则与前端 UI 多语言文本。
    遵循单徽章预算法则 (Badge Budget <= 1)，并明确区分 Related（直接关联）与 Discover（发现理由）。
    """

    @staticmethod
    def resolve_related_labels(feat: CandidateFeatures) -> List[str]:
        if feat.is_title_mentioned and feat.relevance_score >= ranking_config.LABEL_MISSING_LINK_MIN_REL:
            return ["MISSING_LINK"]
        if feat.tag_overlap > 0:
            return ["TOPIC_TAG"]
        return []

    @staticmethod
    def resolve_discover_labels(feat: CandidateFeatures) -> List[str]:
        if feat.shared_links_count > 0 and not feat.is_direct_link:
            if feat.concept_bridge_target:
                return [f"CONCEPT_BRIDGE:{feat.concept_bridge_target}"]
            return ["CONCEPT_BRIDGE"]
        if feat.is_title_mentioned and feat.relevance_score >= ranking_config.LABEL_MISSING_LINK_MIN_REL:
            return ["MISSING_LINK"]
        if feat.rare_shared_tags_count > 0 or feat.tag_overlap > 0:
            return ["TOPIC_TAG"]
        if (
            feat.is_island
            and feat.max_sim_to_related < ranking_config.DISCOVER_ISLAND_MAX_SIM_TO_RELATED
            and feat.discover_score >= ranking_config.LABEL_ISLAND_WAKE_MIN_DISCOVER
        ):
            return ["ISLAND_WAKE"]
        return []
