"""Offline, single-client /search/radar benchmark. Run with the Engine environment."""
import argparse
from collections import Counter
from contextlib import nullcontext
import hashlib
import json
import logging
import math
import os
from pathlib import Path
import random
import shutil
import sys
import tempfile
from time import perf_counter
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "engine"))
VARIANTS = ("fast", "balanced", "balanced-fp16")


class StageTimes(logging.Handler):
    def emit(self, record):
        if record.msg.startswith("Radar stages mode="):
            _, candidates, ranked, embed, recall, rerank, rank, _ = record.args
            self.last = dict(candidates=candidates, ranked=ranked, embed=embed,
                             recall=recall, rerank=rerank, rank=rank)


def query_set(main, snapshot):
    if snapshot:
        table = main.storage.table
        rows = table.search().select(["vault_id", "path", "chunk_index", "text"]).limit(None).to_arrow().to_pylist()
        vault, chunks = Counter(r["vault_id"] for r in rows).most_common(1)[0]
        scoped = [r for r in rows if r["vault_id"] == vault]
        paths = sorted({r["path"] for r in scoped})
        first = {}
        for row in sorted(scoped, key=lambda r: r["chunk_index"]):
            if len(row["text"].strip()) >= 80:
                first.setdefault(row["path"], row["text"].strip()[:220])
        chosen = random.Random(1200).sample(sorted(first), 12)
        queries = [({"text": first[p], "path": p, "title": Path(p).stem}, [p], None) for p in chosen]
        return vault, queries, dict(notes=len(paths), chunks=chunks, version=table.version)

    corpus = (HERE / "frozen-corpus-v1.json").read_bytes()
    fixture = json.loads(corpus)
    vault = "radar-benchmark"
    docs = fixture["documents"]
    indexed = main.index_service.upsert_documents([dict(vault_id=vault, path=d["path"], text=d["text"]) for d in docs])
    if indexed["success_docs"] != len(docs) or indexed["failed_docs"]:
        raise RuntimeError("Fixture indexing incomplete")
    main.storage.rebuild_fts_index()
    paths = {d["id"]: d["path"] for d in docs}
    queries = [({"text": q["text"]}, [], {paths[i] for i in q["useful"]}) for q in fixture["queries"]]
    return vault, queries, dict(notes=len(docs), chunks=indexed["indexed_chunks"], sha256=hashlib.sha256(corpus).hexdigest())


def benchmark(args, db):
    os.environ.update(SEMANTIX_DB_PATH=str(db), HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1",
                      SEMANTIX_TESTING="1", SEMANTIX_API_TOKEN="", SEMANTIX_LOG_LEVEL="ERROR")
    import main
    import torch
    from fastapi.testclient import TestClient

    timers = StageTimes()
    main.logger.addHandler(timers)
    main.logger.propagate = False
    main.logger.setLevel(logging.INFO)
    loads = {}
    for name, service in [("embedding", main.embedding_service), ("reranker", main.reranker_service)]:
        start = perf_counter()
        service._load_model()
        if not service.is_ready or service.active_device != "cuda":
            raise RuntimeError(f"{name} requires a cached model and CUDA for this comparison")
        loads[name] = round(perf_counter() - start, 3)
    vault, queries, dataset = query_set(main, args.snapshot)
    predict = main.reranker_service.predict_scores

    def mixed_precision(query, texts):
        with torch.autocast("cuda", dtype=torch.float16):
            return predict(query, texts)

    rows = []
    references = {}
    with TestClient(main.app) as client:
        def request(q, variant):
            context, excludes, useful = queries[q]
            payload = dict(vault_id=vault, context_id=str(q), context=context, exclude_paths=excludes,
                           enable_adaptive_filtering=False, ranking_mode=variant.split("-")[0])
            trial = patch.object(main.reranker_service, "predict_scores", mixed_precision)
            timers.last = None
            with trial if variant == "balanced-fp16" else nullcontext():
                start = perf_counter()
                response = client.post("/search/radar", json=payload)
                total = (perf_counter() - start) * 1000
            response.raise_for_status()
            result = response.json()
            if (result["warnings"] or result["context_id"] != str(q) or not timers.last
                    or main.reranker_service.active_device != "cuda" or main.embedding_service.active_device != "cuda"):
                raise RuntimeError(f"Incomplete search for query {q} / {variant}")
            cards = tuple(tuple((c["path"], c["matched_chunk_index"]) for c in result[ch])
                          for ch in ("related", "discover"))
            paths = {p for ch in cards for p, _ in ch}
            if paths.intersection(excludes):
                raise RuntimeError("Source exclusion failed")
            stats = dict(q=q, variant=variant, total=total, **timers.last)
            if useful is not None:
                stats.update(useful=len(paths & useful), extra=len(paths - useful), missing=len(useful - paths))
            return stats, cards

        for q in range(len(queries)):
            for variant in VARIANTS:
                _, cards = request(q, variant)
                if variant == "balanced":
                    references[q] = cards
        rng = random.Random(1201)
        for repetition in range(args.rounds):
            order = [(q, v) for q in range(len(queries)) for v in VARIANTS]
            rng.shuffle(order)
            for q, variant in order:
                stats, cards = request(q, variant)
                rows.append(dict(round=repetition, same_cards=cards == references[q], **stats))
    main.storage.close()
    summary = {}
    for variant in VARIANTS:
        group = [r for r in rows if r["variant"] == variant]
        def percentiles(key):
            values = sorted(r[key] for r in group)
            return [round(values[math.ceil(len(values) * p) - 1], 2) for p in (.5, .95, .99)]
        summary[variant] = {key: percentiles(key) for key in ("total", "embed", "recall", "rerank", "rank")}
        summary[variant]["changed_queries"] = sorted({r["q"] for r in group if not r["same_cards"]})
        if "useful" in group[0]:
            summary[variant]["quality_first_round"] = [sum(r[k] for r in group if r["round"] == 0)
                                                       for k in ("useful", "extra", "missing")]
    report = dict(dataset=dataset, device=torch.cuda.get_device_name(), torch=torch.__version__,
                  embedding=main.embedding_service.model_name, reranker=main.reranker_service.model_name,
                  revision=main.reranker_service.model_revision, sequential_load_s=loads, summary=summary, rows=rows)
    args.output.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(json.dumps({k: v for k, v in report.items() if k != "rows"}))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--snapshot", type=Path, help="Quiescent Engine DB directory to copy; largest Vault is sampled")
    parser.add_argument("--rounds", type=int, default=4)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    if args.rounds < 1:
        parser.error("--rounds must be positive")
    with tempfile.TemporaryDirectory() as temp:
        db = Path(temp) / "index"
        if args.snapshot:
            shutil.copytree(args.snapshot, db)
        benchmark(args, db)
