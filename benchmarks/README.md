# Retrieval benchmarks

Run these checks from `engine/` with the [engine dependencies and models](../README.md#1-prepare-the-engine) installed. Each run creates a temporary LanceDB database. The retrieval evaluator uses cached models by default. It loads both models even when measuring only Fast so that all modes share the same initialization.

## Compare a change

```powershell
$eval = '../benchmarks/eval_retrieval.py'
$modes = 'fast,balanced,high_quality'
$before = Join-Path $env:TEMP 'semantix-cpu-before.json'
$after = Join-Path $env:TEMP 'semantix-cpu-after.json'
uv run --no-sync python $eval --device cpu --profile cpu_light --modes $modes --output $before
# Apply the change, then run the same workload.
uv run --no-sync python $eval --device cpu --profile cpu_light --modes $modes --compare $before --output $after
uv run --no-sync python $eval --device cpu --profile cpu_light --modes $modes --compare $before --verify-cache
```

For CUDA, use `--device cuda --profile gpu_m3` and separate output paths. A profile selects the models. The device option checks where both models actually run. The comparison requires matching corpus bytes, model names, devices, precisions, thread count and query order for the selected modes. It fails on a changed response digest, including changes to scores, order or excerpts. Use separate files for each run. Preserve a reference before applying a change.

`--verify-cache` checks immediate repeats and switches between Balanced and High quality. Run this separately for timing comparisons because the extra requests affect warm-up. Check `cpu_trace` and `cuda_query_graphs` in the output to confirm which optimizations ran. To isolate them, set `SEMANTIX_CPU_TRACE=0` or `SEMANTIX_CUDA_GRAPHS=0` in the comparison process.

Use `--corpus` for a JSON file with the structure of [eval_corpus_v2.json](eval_corpus_v2.json). `--export-template` writes a CSV for manual annotation. Transfer labels to the JSON corpus before evaluating. The CSV contains query text and the results JSON includes paths. Keep private data local. `--online` permits model downloads.

## Local comparison on 2026-12-29

The corpus contains 35 bilingual notes, 42 indexed chunks and 45 queries. The reference engine was `4971978`. The same evaluator measured both versions. Each query starts with empty embedding, lexical-plan and reranker caches. Models and graph metadata are warm. Graph collection and replay can occur during the run.

The CPU was an Intel Core i5-12600K with 16 PyTorch threads, ONNX FP32 embedding and selective INT8 reranking. CUDA used an RTX 3060 Ti with 10 host threads and both M3 models in FP16. Each cell is the median of three runs unless marked hot. Times in milliseconds cover `RadarPipeline.execute`, excluding model loading, indexing, HTTP and rendering. Total is the sum for 45 queries. Hot P50 comes from a separate cache check.

| Device | Mode | P50 before → after | P95 before → after | Total before → after | Time saved | Hot P50 |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| GPU | fast | 22.3 → 20.1 | 26.5 → 25.1 | 1016.9 → 823.3 | 19.0% | 5.9 |
| GPU | balanced | 106.8 → 97.3 | 138.7 → 136.0 | 4977.6 → 4545.4 | 8.7% | 6.0 |
| GPU | high_quality | 116.9 → 109.3 | 158.0 → 152.9 | 5623.5 → 5158.8 | 8.3% | 6.6 |
| CPU | fast | 13.3 → 12.0 | 19.0 → 19.3 | 619.2 → 583.8 | 5.7% | 7.7 |
| CPU | balanced | 725.9 → 680.9 | 989.1 → 941.5 | 33937.3 → 32295.2 | 4.8% | 6.0 |
| CPU | high_quality | 845.7 → 769.4 | 1176.8 → 1119.0 | 40107.8 → 36816.8 | 8.2% | 6.9 |

CPU Fast P95 rose by 0.3 ms despite lower total time. Individual runs also varied. For example, one CUDA Balanced P95 rose from 138.7 to 140.4 ms. In a separate paired CPU check, tracing preserved all 2,214 raw reranker scores across 90 searches. The median latency fell from 716.8 to 682.6 ms for Balanced and from 797.4 to 757.9 ms for High quality.

## Quality

All 270 device, mode and query combinations matched the reference response. All 270 immediate repeats and 180 cross-mode checks matched the corresponding cold responses. These results apply to this corpus. They do not establish relevance in a personal vault.

| Device | Mode | NDCG@4 | MRR | Recall@4 | Negative queries with hits | Forbidden hits | Discover hits |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| GPU | fast | 0.9474 | 0.9643 | 0.9762 | 1/3 | 0 | 9/21 |
| GPU | balanced | 0.9610 | 0.9881 | 0.9881 | 1/3 | 0 | 4/21 |
| GPU | high_quality | 0.9610 | 0.9881 | 0.9881 | 1/3 | 0 | 4/21 |
| CPU | fast | 0.9474 | 0.9405 | 0.9524 | 0/3 | 0 | 9/21 |
| CPU | balanced | 0.9546 | 0.9643 | 1.0000 | 1/3 | 2 | 6/21 |
| CPU | high_quality | 0.9628 | 0.9762 | 1.0000 | 1/3 | 2 | 4/21 |

- NDCG@4 measures ordering in Related. A query with no expected match scores 1 if Related is empty and 0 otherwise. MRR uses the full returned list and Recall@4 counts distinct expected paths in the first four, including when Search returns more cards. Both exclude queries without expected matches.
- Negative queries count unexpected Related results. Forbidden hits count explicitly excluded paths appearing in either list, once per query and path. CPU reranking still returns forbidden results for `q39` and `q40`.
- Discover counts queries with at least one expected suggestion among the 21 that have labels for this list. A high Related score can coexist with few Discover hits.

## Check vector recall on a larger table

```powershell
uv run --no-sync python ../benchmarks/eval_vector_recall.py
```

For each dimension, the script creates 16,384 synthetic vectors and checks 64 queries before and after adding an `IVF_HNSW_SQ` index. The service preserved the exact top-45 order for all 128 queries. In one run, direct use of the approximate index retained 75.3% of the top 45 at 512 dimensions and 83.7% at 1024 dimensions. Approximate results vary between builds. Exact search took a median 25.1 and 41.5 ms respectively. This check measures candidate retrieval alone. Larger vaults can make exact search slower.
