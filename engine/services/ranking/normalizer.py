import math
from typing import List
from config import ranking_config


class ScoreNormalizer:
    """
    负责将不同量纲与分布的打分（Cosine 向量相似度、CrossEncoder Logits、BM25 词面分）
    映射至 [0, 1] 的启发式排序特征。
    """

    @staticmethod
    def normalize_cosine(score: float) -> float:
        """余弦相似度归一化至 [0, 1]"""
        return max(0.0, min(1.0, float(score)))

    @staticmethod
    def normalize_rerank_logit(
        logit: float, exponent: float = ranking_config.RERANK_LOGIT_EXPONENT
    ) -> float:
        """
        CrossEncoder logit 映射：标准 Sigmoid + 幂函数拉升 (Power Transform)
        Logit=0 -> prob=0.5 -> score=0.5^0.7 ≈ 0.61
        """
        try:
            prob = 1.0 / (1.0 + math.exp(-logit))
            return math.pow(prob, exponent)
        except OverflowError:
            return 0.0 if logit < 0 else 1.0

    @staticmethod
    def normalize_batch_lexical(scores: List[float], min_denom: float = 0.0) -> List[float]:
        """对批次内的词面/BM25分数做 Max 归一化，支持绝对底板防极弱擦边独占满分。"""
        if not scores:
            return []
        max_s = max(scores)
        if max_s <= 0:
            return [0.0] * len(scores)
        denom = max(max_s, float(min_denom))
        return [max(0.0, s) / denom for s in scores]

    @staticmethod
    def combine_lexical_with_coverage(
        scores: List[float],
        coverages: List[float],
        min_bm25_denom: float = ranking_config.LEXICAL_BM25_NORM_FLOOR,
    ) -> List[float]:
        """将批次 BM25 相对分（带绝对底板）与连续 IDF 覆盖率结合，抑制长查询单泛化/孤词擦边拿满分。"""
        if len(scores) != len(coverages):
            raise ValueError("Lexical scores and IDF coverages must align")
        norm_bm25 = ScoreNormalizer.normalize_batch_lexical(scores, min_denom=min_bm25_denom)
        low_cov = ranking_config.LEXICAL_LOW_COVERAGE_THRESHOLD
        out: List[float] = []
        for bm25, cov in zip(norm_bm25, coverages):
            if cov <= 0 or bm25 <= 0:
                out.append(0.0)
                continue
            factor = 0.25 + 0.75 * cov
            if low_cov > 0 and cov < low_cov:
                factor *= cov / low_cov
            out.append(round(bm25 * factor, 6))
        return out
