import logging
from typing import List, Set, Optional
import numpy as np
from services.ranking.features import CandidateFeatures
from services.ranking.mmr import select_by_mmr
from services.ranking.labels import LabelResolver
from config import ranking_config

logger = logging.getLogger("semantix")


class DiscoverRanker:
    """
    Discover 意外关联流精排器：
    硬排除已直接建链与 Related 已选笔记，结合相关性底线、与 Related 的语义距离惩罚、
    非 Hub 2-hop 共同引用与稀有标签桥梁奖励，以及 MMR 多样性打散（完全不依赖目录层级假设）。
    """

    @staticmethod
    def rank(
        all_features: List[CandidateFeatures],
        related_selected: List[CandidateFeatures],
        current_path: Optional[str] = None,
        top_k: int = 4,
        min_relevance: Optional[float] = None,
        hard_duplicate_threshold: float = ranking_config.DISCOVER_HARD_DUPLICATE_THRESHOLD,
        alpha_related_penalty: float = ranking_config.DISCOVER_ALPHA_RELATED_PENALTY,
        mmr_lambda: float = ranking_config.DISCOVER_DEFAULT_MMR_LAMBDA,
        is_reranked: bool = True,
    ) -> List[CandidateFeatures]:
        if not all_features or top_k <= 0:
            return []
        effective_min_rel = (
            min_relevance
            if min_relevance is not None
            else (
                ranking_config.DISCOVER_MIN_RELEVANCE
                if is_reranked
                else ranking_config.DISCOVER_FAST_MIN_RELEVANCE
            )
        )

        # 1. 排除当前笔记路径与已入选 Related 的笔记路径 (硬排除)
        excluded_paths: Set[str] = set()
        if current_path:
            excluded_paths.add(current_path)
        for r in related_selected:
            excluded_paths.add(r.candidate.path)

        # Related 已选卡片的归一化向量矩阵（单次向量化点积，避免嵌套 Python 循环重复转 ndarray）
        related_vectors = [r.candidate.vector for r in related_selected if r.candidate.vector is not None and len(r.candidate.vector) > 0]
        related_norm_matrix: Optional[np.ndarray] = None
        if related_vectors:
            mat = np.asarray(related_vectors, dtype=np.float32)
            norms = np.linalg.norm(mat, axis=1, keepdims=True)
            norms = np.where(norms == 0.0, 1.0, norms)
            related_norm_matrix = mat / norms

        filtered_pool: List[CandidateFeatures] = []

        for feat in all_features:
            if feat.candidate.path in excluded_paths:
                continue
            # 已直接双链的笔记属于 Related / 原生反链范畴，硬排除出 Discover
            if feat.is_direct_link:
                continue

            # 2. Relevance Gate：相关性硬门槛 (新颖度绝不能补偿不相关)
            relevance = feat.relevance_score if feat.relevance_score > 0 else (
                0.5 * feat.rerank_norm + 0.5 * feat.semantic_norm
            )
            if relevance < effective_min_rel:
                continue
            if is_reranked and feat.rerank_norm < ranking_config.DISCOVER_MIN_RERANK_NORM:
                continue
            if feat.semantic_norm < ranking_config.DISCOVER_MIN_SEMANTIC and feat.shared_links_count == 0:
                continue

            # 3. 计算与 Related 已选集合的最大相似度
            if related_norm_matrix is not None and feat.candidate.vector is not None and len(feat.candidate.vector) > 0:
                cand_vec = np.asarray(feat.candidate.vector, dtype=np.float32)
                cand_norm = float(np.linalg.norm(cand_vec))
                if cand_norm > 0.0:
                    sims = related_norm_matrix @ (cand_vec / cand_norm)
                    max_sim = float(np.max(sims))
                else:
                    max_sim = 0.0
            else:
                max_sim = 0.0
            feat.max_sim_to_related = max_sim

            # 4. Hard Duplicate Filter：若与 Related 某一卡片过于相似，直接剔除
            if max_sim >= hard_duplicate_threshold:
                continue

            # 5. 计算 Discover 分数：Relevance - Related 重复度惩罚 + 拓扑/稀有标签桥梁奖励
            bridge_bonus = 0.0
            if feat.shared_links_count > 0:
                bridge_bonus += min(
                    ranking_config.DISCOVER_BRIDGE_SHARED_LINKS_MAX,
                    ranking_config.DISCOVER_BRIDGE_SHARED_LINKS_UNIT * feat.shared_links_count,
                )

            if feat.rare_shared_tags_count > 0:
                bridge_bonus += min(
                    ranking_config.DISCOVER_BRIDGE_RARE_TAG_MAX,
                    ranking_config.DISCOVER_BRIDGE_RARE_TAG_UNIT * feat.rare_shared_tags_count,
                )

            feat.bridge_score = bridge_bonus

            base_discover_score = (
                relevance
                - alpha_related_penalty * max_sim
                + bridge_bonus
            )
            feat.discover_score = min(1.0, max(0.01, base_discover_score))
            filtered_pool.append(feat)

        if not filtered_pool:
            return []

        # 6. 使用 MMR 在候选池内部进行多样性贪心选择
        selected = select_by_mmr(
            candidates=filtered_pool,
            get_vector=lambda f: f.candidate.vector,
            get_score=lambda f: f.discover_score,
            top_k=top_k,
            lambda_param=mmr_lambda,
        )

        # 7. 赋予 Discover 机器标签
        for feat in selected:
            feat.labels = LabelResolver.resolve_discover_labels(feat)

        return selected
