"""Compare a trusted baseline retrieval_service.py with the installed worktree."""
import argparse
import csv
import importlib.util
import logging
import os
from pathlib import Path
import random
import shutil
import tempfile
from time import perf_counter

from radar_latency import StageTimes, query_set


def compare(args, db):
    os.environ.update(SEMANTIX_DB_PATH=str(db), SEMANTIX_TESTING="1", SEMANTIX_API_TOKEN="",
                      HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1", SEMANTIX_LOG_LEVEL="ERROR")
    import main
    from fastapi.testclient import TestClient
    from services.radar_service import RadarPipeline

    spec = importlib.util.spec_from_file_location("baseline_retrieval", args.baseline)
    baseline = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(baseline)
    pipelines = {"baseline": RadarPipeline(baseline.RetrievalService(main.storage)),
                 "candidate": main.radar_pipeline}
    for model in (main.embedding_service, main.reranker_service):
        model._load_model()
        if model.active_device != "cuda" or not model.is_ready:
            raise RuntimeError("The CUDA baseline requires both cached models on GPU")
    stages = StageTimes()
    main.logger.addHandler(stages)
    main.logger.propagate = False
    main.logger.setLevel(logging.INFO)
    vault, queries, dataset = query_set(main, args.snapshot)
    print(dataset, flush=True)
    references = {}
    rows = []
    with TestClient(main.app) as client:
        def request(index, mode, variant):
            main.radar_pipeline = pipelines[variant]
            context, excludes, useful = queries[index]
            payload = dict(vault_id=vault, context_id=str(index), context=context, exclude_paths=excludes,
                           enable_adaptive_filtering=False, ranking_mode=mode)
            stages.last = None
            start = perf_counter()
            response = client.post("/search/radar", json=payload)
            total = (perf_counter() - start) * 1000
            response.raise_for_status()
            result = response.json()
            paths = {c["path"] for stream in ("related", "discover") for c in result[stream]}
            if (result["context_id"] != str(index) or result["warnings"] or paths.intersection(excludes)
                    or not stages.last or main.reranker_service.active_device != "cuda"
                    or main.embedding_service.active_device != "cuda"):
                raise RuntimeError(f"Incomplete request {index} / {mode} / {variant}")
            stats = dict(query=index, mode=mode, variant=variant, total_ms=total, **stages.last)
            if useful is not None:
                stats.update(useful=len(paths & useful), extra=len(paths - useful), missing=len(useful - paths))
            return stats, result

        modes = ("fast", "balanced", "high_quality")
        for index in range(len(queries)):
            for mode in modes:
                for variant in pipelines:
                    _, result = request(index, mode, variant)
                    if variant == "baseline":
                        references[index, mode] = result
                    elif result != references[index, mode]:
                        raise RuntimeError(f"Warm-up response mismatch for {index} / {mode}")
        rng = random.Random(1211)
        for repetition in range(args.rounds):
            order = [(i, mode, v) for i in range(len(queries)) for mode in modes for v in pipelines]
            rng.shuffle(order)
            for index, mode, variant in order:
                stats, result = request(index, mode, variant)
                if result != references[index, mode]:
                    raise RuntimeError(f"Response mismatch for {index} / {mode} / {variant}")
                rows.append(dict(round=repetition, **stats))
            print(f"Verified round {repetition + 1}/{args.rounds}", flush=True)
    with args.output.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, list(rows[0]), lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)
    main.storage.close()


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--baseline", type=Path, required=True)
    p.add_argument("--snapshot", type=Path, help="Quiescent Engine DB directory to copy")
    p.add_argument("--rounds", type=int, default=4)
    p.add_argument("--output", type=Path, required=True)
    args = p.parse_args()
    if args.rounds < 1:
        p.error("--rounds must be positive")
    with tempfile.TemporaryDirectory() as temp:
        db = Path(temp) / "index"
        if args.snapshot:
            shutil.copytree(args.snapshot, db)
        compare(args, db)
