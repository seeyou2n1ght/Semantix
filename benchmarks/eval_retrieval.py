"""Offline retrieval & ranking evaluation harness for Semantix.

Runs isolated LanceDB evaluations against a structured corpus (default:
benchmarks/eval_corpus_v2.json) or another JSON corpus with the same structure,
computing Related NDCG@4, MRR, Recall@4, FalsePositiveRate, ForbiddenHits,
Discover useful hit rate, and end-to-end latencies (P50 / P95).
"""
import argparse
import csv
from contextlib import ExitStack
import hashlib
import json
import math
import os
import statistics
import sys
import tempfile
from pathlib import Path
from time import perf_counter
from typing import Any, Dict, List, Optional

ROOT = Path(__file__).resolve().parents[1]
ENGINE_DIR = ROOT / "engine"
if str(ENGINE_DIR) not in sys.path:
    sys.path.insert(0, str(ENGINE_DIR))


def dcg_at_k(relevances: List[int], k: int = 4) -> float:
    return sum((2**rel - 1) / math.log2(idx + 2) for idx, rel in enumerate(relevances[:k]))


def ndcg_at_k(returned_paths: List[str], relevant_set: set[str], k: int = 4) -> float:
    if not relevant_set:
        return 1.0 if not returned_paths else 0.0
    rels = [1 if p in relevant_set else 0 for p in returned_paths[:k]]
    ideal = [1] * min(len(relevant_set), k)
    idcg = dcg_at_k(ideal, k)
    return dcg_at_k(rels, k) / idcg if idcg > 0 else 0.0


def mrr(returned_paths: List[str], relevant_set: set[str]) -> float:
    for idx, p in enumerate(returned_paths):
        if p in relevant_set:
            return 1.0 / (idx + 1)
    return 0.0


def related_hits_at_4(paths: List[str], gold: set[str]) -> int:
    # Active Search combines both card quotas and can return up to eight rows.
    return len(set(paths[:4]) & gold)


def response_digest(response: dict) -> str:
    # Include scores, labels, winning chunks and display anchors without exporting note text.
    return hashlib.sha256(json.dumps(response, sort_keys=True, allow_nan=False).encode()).hexdigest()


def compare_results(before: dict, after: dict) -> None:
    for key in ('corpus_sha256', 'embedding_model', 'embedding_device', 'embedding_precision',
                'reranker_model', 'reranker_device', 'reranker_precision', 'cpu_threads'):
        if before.get(key) != after[key]:
            raise ValueError(f'Incomparable benchmark field: {key}')
    if not after['modes']:
        raise ValueError('No modes evaluated')
    for mode, result in after['modes'].items():
        old = before['modes'].get(mode)
        rows = result['details']
        if not old or not rows or [r['id'] for r in rows] != [r['id'] for r in old['details']]:
            raise ValueError(f'{mode}: missing or reordered queries')
        changed = [r['id'] for r, ref in zip(rows, old['details'])
                   if r['response_sha256'] != ref.get('response_sha256')]
        if changed:
            raise ValueError(f'{mode}: response changed on {changed}')


def percentile(values: List[float], p: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, math.ceil(len(ordered) * p) - 1))
    return ordered[idx]


def export_annotation_template(corpus_path: Path, output_csv: Path) -> None:
    data = json.loads(corpus_path.read_text(encoding="utf-8"))
    with output_csv.open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(
            f,
            fieldnames=[
                "query_id", "category", "query_mode", "query_text",
                "candidate_path", "stream", "score",
                "human_relevance_0_to_2", "human_discover_0_to_2", "notes",
            ],
        )
        writer.writeheader()
        for q in data["queries"]:
            writer.writerow({
                "query_id": q["id"],
                "category": q.get("category", ""),
                "query_mode": q.get("query_mode", "focus"),
                "query_text": q["text"],
                "candidate_path": "",
                "stream": "",
                "score": "",
                "human_relevance_0_to_2": "",
                "human_discover_0_to_2": "",
                "notes": "",
            })
    print(f"Exported annotation template to {output_csv}")


def run_eval(
    corpus_path: Path,
    modes: List[str],
    offline: bool = True,
    profile: Optional[str] = None,
    output_json: Optional[Path] = None,
    device: str = 'auto',
    verify_cache: bool = False,
) -> Dict[str, Any]:
    data = json.loads(corpus_path.read_text(encoding="utf-8"))
    if not data['documents'] or not data['queries']:
        raise ValueError('An evaluation requires documents and queries')
    if not modes or len(modes) != len(set(modes)) or set(modes) - {'fast', 'balanced', 'high_quality'}:
        raise ValueError('Choose one or more distinct modes: fast, balanced, high_quality')
    with tempfile.TemporaryDirectory(prefix="semantix-eval-") as tmpdir, ExitStack() as cleanup:
        os.environ["SEMANTIX_DB_PATH"] = str(Path(tmpdir) / "lance")
        os.environ["SEMANTIX_TESTING"] = "1"
        os.environ["SEMANTIX_LOG_LEVEL"] = "WARNING"
        if offline:
            os.environ["HF_HUB_OFFLINE"] = "1"
            os.environ["TRANSFORMERS_OFFLINE"] = "1"
        if profile:
            os.environ["SEMANTIX_MODEL_PROFILE"] = profile

        if device == 'cpu':
            os.environ['CUDA_VISIBLE_DEVICES'] = '-1'
        import torch
        if device == 'cpu':
            from services.device_service import device_manager
            device_manager._preferred_device = 'cpu'  # also disable automatic MPS selection
        from services.embedding_service import embedding_service
        from services.reranker_service import reranker_service
        from storage.lancedb_storage import LanceDBStorage
        from services.index_service import IndexService
        from services.retrieval_service import RetrievalService
        from services.radar_service import RadarPipeline

        embedding_service._load_model()
        if not embedding_service.is_ready:
            raise RuntimeError(f"Embedding model failed to load: {embedding_service.load_error}")
        reranker_service._load_model()
        if not reranker_service.is_ready:
            raise RuntimeError(f'Reranker failed to load: {reranker_service.load_error}')
        devices = (embedding_service.active_device, reranker_service.active_device)
        cpu_trace = reranker_service._cpu_trace is not None
        if device != 'auto' and any(d != device for d in devices):
            raise RuntimeError(f'Expected {device}, got {devices}')

        storage = LanceDBStorage(db_path=os.environ["SEMANTIX_DB_PATH"], dim=embedding_service.embedding_dim)
        cleanup.callback(storage.close)
        idx_svc = IndexService(storage=storage, embedding_svc=embedding_service)
        cleanup.callback(idx_svc.close)
        ret_svc = RetrievalService(storage=storage)
        pipeline = RadarPipeline(ret_svc)

        vault_id = "eval-vault-v2"
        docs = [
            {
                "vault_id": vault_id,
                "path": d["path"],
                "text": d["text"],
                "tags": d.get("tags", []),
                "links": d.get("links", []),
            }
            for d in data["documents"]
        ]
        t_idx = perf_counter()
        idx_result = idx_svc.upsert_documents(docs)
        if idx_result['success_docs'] != len(docs):
            raise RuntimeError('Evaluation corpus was only partially indexed')
        storage.rebuild_fts_index()
        if not any('fts_tokens' in index.columns for index in storage.table.list_indices()):
            raise RuntimeError('FTS index was not built')
        idx_svc.compute_vault_lexical_stats(vault_id)
        index_ms = (perf_counter() - t_idx) * 1000

        summary: Dict[str, Any] = {
            "corpus": str(corpus_path.name),
            "corpus_sha256": hashlib.sha256(corpus_path.read_bytes()).hexdigest(),
            "cpu_threads": torch.get_num_threads(),
            "cpu_trace": cpu_trace,
            "embedding_precision": embedding_service.precision,
            "reranker_precision": reranker_service.precision,
            "cache_policy": "cold per query",
            "verify_cache": verify_cache,
            "embedding_model": embedding_service.model_name,
            "embedding_dim": embedding_service.embedding_dim,
            "embedding_device": embedding_service.active_device,
            "reranker_model": reranker_service.model_name,
            "reranker_device": reranker_service.active_device,
            "indexed_docs": idx_result["success_docs"],
            "indexed_chunks": idx_result["indexed_chunks"],
            "index_ms": round(index_ms, 1),
            "modes": {},
        }

        def clear_query_caches():
            embedding_service._query_cache.clear()
            reranker_service.clear_score_cache()
            ret_svc._lexical_plan_cache.clear()

        def execute_checked(kwargs):
            result = pipeline.execute(**kwargs)
            if result.get('warnings') or devices != (embedding_service.active_device, reranker_service.active_device):
                raise RuntimeError(f"Degraded evaluation in {kwargs['ranking_mode']}: {result.get('warnings')}")
            return result

        for mode in modes:
            ndcgs: List[float] = []
            mrrs: List[float] = []
            recalls: List[float] = []
            neg_total = 0
            neg_fp = 0
            forbidden_hits = 0
            discover_queries = 0
            discover_useful_hits = 0
            discover_non_empty = 0
            latencies: List[float] = []
            hot_latencies: List[float] = []
            per_query: List[Dict[str, Any]] = []

            for q in data["queries"]:
                excludes = [q["path"]] if q.get("path") else []
                kwargs: Dict[str, Any] = dict(
                    vault_id=vault_id,
                    query_text=q["text"],
                    current_path=q.get("path"),
                    title=q.get("title"),
                    heading=q.get("heading"),
                    current_tags=q.get("tags", []),
                    current_links=q.get("links", []),
                    exclude_paths=excludes,
                    top_k_related=4,
                    top_k_discover=4,
                    ranking_mode=mode,
                )
                kwargs["query_mode"] = q.get("query_mode", "focus")
                if not per_query:
                    execute_checked(kwargs)  # warm model kernels and graph metadata
                clear_query_caches()

                t0 = perf_counter()
                res = execute_checked(kwargs)
                elapsed_ms = (perf_counter() - t0) * 1000
                latencies.append(elapsed_ms)
                if verify_cache:
                    if mode != 'fast':
                        clear_query_caches()
                        other = 'balanced' if mode == 'high_quality' else 'high_quality'
                        execute_checked({**kwargs, 'ranking_mode': other})
                        if execute_checked(kwargs) != res:
                            raise ValueError(f"Cache changed {mode}/{q['id']} after {other}")
                    start = perf_counter()
                    hot = execute_checked(kwargs)
                    hot_latencies.append((perf_counter() - start) * 1000)
                    if hot != res:
                        raise ValueError(f"Hot response changed on {mode}/{q['id']}")

                rel_paths = [c["path"] for c in res.get("related", [])]
                disc_paths = [c["path"] for c in res.get("discover", [])]
                all_paths = set(rel_paths + disc_paths)

                rel_gold = set(q.get("related_useful", []))
                disc_gold = set(q.get("discover_useful", []))
                forbidden = set(q.get("forbidden_paths", []))

                if forbidden & all_paths:
                    forbidden_hits += len(forbidden & all_paths)

                ndcgs.append(ndcg_at_k(rel_paths, rel_gold, k=4))
                if not rel_gold:
                    neg_total += 1
                    if rel_paths:
                        neg_fp += 1
                else:
                    mrrs.append(mrr(rel_paths, rel_gold))
                    recalls.append(related_hits_at_4(rel_paths, rel_gold) / len(rel_gold))

                if disc_gold:
                    discover_queries += 1
                    if disc_paths:
                        discover_non_empty += 1
                    if set(disc_paths) & disc_gold:
                        discover_useful_hits += 1

                per_query.append({
                    "id": q["id"],
                    "category": q.get("category", ""),
                    "query_mode": q.get("query_mode", "focus"),
                    "elapsed_ms": round(elapsed_ms, 1),
                    "related": rel_paths,
                    "discover": disc_paths,
                    "response_sha256": response_digest(res),
                    "related_hit": related_hits_at_4(rel_paths, rel_gold),
                    "related_gold": len(rel_gold),
                    "discover_hit": len(set(disc_paths) & disc_gold),
                    "discover_gold": len(disc_gold),
                    "forbidden_hit": sorted(forbidden & all_paths),
                })

            summary["modes"][mode] = {
                "ndcg_at_4": round(statistics.mean(ndcgs), 4) if ndcgs else 0.0,
                "mrr": round(statistics.mean(mrrs), 4) if mrrs else 0.0,
                "recall_at_4": round(statistics.mean(recalls), 4) if recalls else 0.0,
                "neg_fp_rate": round(neg_fp / neg_total, 4) if neg_total else 0.0,
                "neg_fp_count": f"{neg_fp}/{neg_total}",
                "forbidden_hits": forbidden_hits,
                "discover_hit_rate": round(discover_useful_hits / discover_queries, 4) if discover_queries else 0.0,
                "discover_non_empty_rate": round(discover_non_empty / discover_queries, 4) if discover_queries else 0.0,
                "p50_ms": round(percentile(latencies, 0.50), 1),
                "p95_ms": round(percentile(latencies, 0.95), 1),
                "total_ms": round(sum(latencies), 1),
                "details": per_query,
            }

            if verify_cache:
                summary['modes'][mode]['hot_p50_ms'] = round(percentile(hot_latencies, 0.50), 1)
                summary['modes'][mode]['hot_p95_ms'] = round(percentile(hot_latencies, 0.95), 1)

        graphs = embedding_service._query_graphs
        summary['cuda_query_graphs'] = len(graphs.entries) if graphs else 0
        if cpu_trace and reranker_service._cpu_trace is None:
            raise RuntimeError("CPU reranker trace failed during evaluation")
        if graphs and graphs.disabled:
            raise RuntimeError('CUDA query graph validation failed, eager fallback in use')

    if output_json:
        output_json.parent.mkdir(parents=True, exist_ok=True)
        output_json.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--corpus", type=Path, default=ROOT / "benchmarks" / "eval_corpus_v2.json")
    parser.add_argument("--modes", default="fast,balanced")
    parser.add_argument("--online", action="store_true", help="Allow HF Hub network access")
    parser.add_argument("--profile", default=None, help="Optional SEMANTIX_MODEL_PROFILE override")
    parser.add_argument('--device', choices=['cpu', 'cuda', 'auto'], default='auto')
    parser.add_argument('--verify-cache', action='store_true', help='Compare cold, cross-mode and hot results')
    parser.add_argument('--compare', type=Path, help='Require identical per-query responses to a baseline JSON')
    parser.add_argument("--output", type=Path, default=None)
    parser.add_argument("--export-template", type=Path, default=None)
    args = parser.parse_args()

    if args.export_template:
        export_annotation_template(args.corpus, args.export_template)
        return

    baseline = json.loads(args.compare.read_text(encoding='utf-8')) if args.compare else None
    if args.output and args.compare and args.output.resolve() == args.compare.resolve():
        parser.error('Choose a separate output file to preserve the baseline')
    summary = run_eval(
        corpus_path=args.corpus,
        modes=[m.strip() for m in args.modes.split(",") if m.strip()],
        offline=not args.online,
        profile=args.profile,
        output_json=args.output,
        device=args.device,
        verify_cache=args.verify_cache,
    )
    if baseline is not None:
        compare_results(baseline, summary)
    compact = {k: v for k, v in summary.items() if k != "modes"}
    compact["modes"] = {
        m: {k: v for k, v in mv.items() if k != "details"}
        for m, mv in summary["modes"].items()
    }
    print(json.dumps(compact, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
