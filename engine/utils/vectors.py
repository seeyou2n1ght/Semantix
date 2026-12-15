from typing import Sequence, Union

import numpy as np


def cosine_similarity(v1: Union[Sequence[float], np.ndarray], v2: Union[Sequence[float], np.ndarray]) -> float:
    """Shared geometry for recall evidence and diversity ranking."""
    if v1 is None or v2 is None or len(v1) == 0 or len(v2) == 0:
        return 0.0
    a = np.asarray(v1, dtype=np.float32)
    b = np.asarray(v2, dtype=np.float32)
    norm = float(np.linalg.norm(a) * np.linalg.norm(b))
    if norm == 0.0:
        return 0.0
    return float(np.dot(a, b) / norm)
