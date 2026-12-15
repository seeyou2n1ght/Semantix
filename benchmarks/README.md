# Semantix Retrieval Benchmarks

This directory contains Semantix's core offline evaluation harness for measuring retrieval quality and latency before making ranking or model changes.

## Files

- `eval_retrieval.py`: Runs isolated LanceDB evaluations against a structured corpus, reporting Related quality (`NDCG@4`, `MRR`, `Recall@4`, hard-negative false positive rate, forbidden hits), Discover hit rate, and stage latencies (`P50` / `P95`).
- `eval_corpus_v2.json`: Curated bilingual (Chinese + English) evaluation set containing 35 notes and 45 queries covering exact lexical lookups, semantic paraphrases, technical symbols (`C++`, `C#`, `Next.js`), cross-topic Discover leads, negative/unrelated queries, and active search queries.

## How to Run

Run from the repository root using the `engine` Python environment:

```powershell
cd engine
uv run python ../benchmarks/eval_retrieval.py --modes fast balanced high_quality
```

Useful options:

- `--profile gpu_m3` / `--profile cpu_light`: Test a specific hardware model profile.
- `--online`: Allow downloading missing Hugging Face models (offline cache is used by default).
- `--output results.json`: Save per-query results and aggregate metrics to JSON.
- `--export-template annotations.csv`: Export a blank CSV template for human relevance labeling on your own vault.

## Reading the Metrics

- **NDCG@4**: How well the top 4 Related results are ordered (`1.0` is ideal).
- **MRR**: How high the first relevant note appears (`1.0` means rank 1 on every query).
- **Recall@4**: Share of expected relevant notes found in the top 4 Related cards.
- **Hard-Negative FP**: Rate of deliberately unrelated queries that mistakenly returned cards (lower is better).
- **Forbidden Hits**: Count of known false-positive traps that slipped into results (`0` is required).
- **Discover Useful**: Share of expected cross-topic bridge notes surfaced in the Discover stream.
- **P50 / P95 Latency**: Median and 95th-percentile end-to-end search time in milliseconds.

## Verified `v0.14.0` Baseline (`eval_corpus_v2.json`)

Measured locally on `eval_corpus_v2.json` (35 notes, 42 indexed chunks, 45 queries) using RTX 3060 Ti CUDA FP16 (`BAAI/bge-m3` + `BAAI/bge-reranker-v2-m3`, `gpu_m3` profile):

| Mode | NDCG@4 | MRR | Recall@4 | Forbidden Hits | Discover Useful |
| --- | --- | --- | --- | --- | --- |
| `balanced` | `0.9696` | `0.9881` | `1.0000` | `0` | `0.1429` |
| `high_quality` | `0.9696` | `0.9881` | `1.0000` | `0` | `0.1429` |

> Note: Synthetic corpus benchmarks protect against regressions and measure pipeline speed, but real-world usefulness should always be judged on real Obsidian vaults.
