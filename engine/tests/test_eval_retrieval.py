"""Keep the offline quality gate strict even for Active Search's eight-card output."""
import importlib.util
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location(
    "eval_retrieval", Path(__file__).resolve().parents[2] / "benchmarks" / "eval_retrieval.py"
)
eval_retrieval = importlib.util.module_from_spec(spec)
spec.loader.exec_module(eval_retrieval)


def test_recall_at_four_excludes_fifth_and_duplicate_hits():
    assert eval_retrieval.related_hits_at_4(["a", "a", "b", "c", "d"], {"a", "d"}) == 1


def test_gate_catches_score_drift_and_incomparable_devices():
    from copy import deepcopy

    row = {"id": "q1", "response_sha256": eval_retrieval.response_digest({"score": 0.1})}
    before = dict(corpus_sha256="a", embedding_model="e", embedding_precision="fp32", embedding_device="cpu",
                  reranker_model="r", reranker_device="cpu", reranker_precision="fp32", cpu_threads=4,
                  modes={"balanced": {"details": [row]}})
    after = deepcopy(before)
    eval_retrieval.compare_results(before, after)
    with pytest.raises(ValueError, match="embedding_device"):
        eval_retrieval.compare_results(before, {**after, "embedding_device": "cuda"})
    row["response_sha256"] = eval_retrieval.response_digest({"score": 0.2})
    with pytest.raises(ValueError, match="q1"):
        eval_retrieval.compare_results(before, after)
    with pytest.raises(ValueError, match="No modes"):
        eval_retrieval.compare_results(before, {**after, "modes": {}})
