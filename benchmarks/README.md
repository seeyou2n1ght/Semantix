# Radar retrieval benchmark

Run the benchmark in the Engine's locked environment from the repository root. It uses the cached production embedding and reranking models, requires CUDA for the FP16 comparison, and runs offline. The default input is the frozen 28-note synthetic relevance fixture. To replay a real index, supply a quiescent Engine DB directory. The runner copies it into a temporary directory and samples the Vault with the most chunks.

```powershell
engine/.venv/Scripts/python benchmarks/radar_latency.py --output frozen-run.json
engine/.venv/Scripts/python benchmarks/radar_latency.py --snapshot engine/semantix_lance --output vault-run.json
```

Each run issues single-client requests to the FastAPI route through an in-process ASGI TestClient. Each query and variant runs once for warm-up. Four seeded, shuffled measurement rounds follow, giving 48 requests per variant. The real-index sample uses 12 distinct notes (seed 1200), their first eligible chunk of at least 80 characters, at most 220 characters for query text, the note title, and an explicit source-path exclusion. The synthetic replay uses the fixture's original text and labels with the plugin default adaptive filtering disabled. Both use four Related and four Discover slots.

The baseline variants are the production fast and balanced modes. The experimental variant wraps only balanced CrossEncoder inference in CUDA FP16 autocast. The model, 16-candidate balanced budget, recall and rankers stay the same. The runner verifies echoed contexts, empty API warnings, active CUDA devices, source exclusions, and recorded pipeline stages. For each variant it compares ordered (path, matched chunk) pairs within each channel to that query's warmed balanced response. Numerical scores, text/label equality and relevance on the private index require separate checks.

Results contain per-request stage and ASGI round-trip timings, candidate counts, anonymous query ordinals, agreement and synthetic label counts. No real note text, paths, card identities or Vault IDs are exported. Times exclude indexing, model loading, browser networking, Obsidian scheduling, debounce and rendering. Sequential model loads are reported separately. Percentiles use nearest rank. With 48 observations, P99 is the observed maximum, and four repeats of 12 queries give limited tail coverage.

## Baseline on 2026-11-09

Engine commit `5e28d21`, Windows, i5-12600K, RTX 3060 Ti 8 GiB, Python 3.12.13, torch 2.6.0+cu124, sentence-transformers 5.2.3 and LanceDB 0.29.2. The shared services loaded bge-small-zh-v1.5 and bge-reranker-v2-m3 (revision `953dc6f6f85a1b2dbfca4c34a2796e7dde08d41e`). The embedding loader reported an unexpected position_ids buffer. Both services were ready on CUDA and all measured requests completed without API warnings. On the real-index run, sequential cached embedding/reranker loads took 0.27/2.44 s. Process startup and first visible result require a separate cold measurement.

| Input | Variant | Request P50 / P95 / P99, ms | Embed P50 | Recall P50 | Rerank P50 | Rank P50 |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| Real index copy, 644 notes / 15,313 chunks | fast | 158.72 / 219.29 / 222.70 | 4.82 | 144.96 | 0.00 | 6.37 |
| Real index copy | balanced | 619.92 / 734.20 / 746.67 | 4.64 | 147.24 | 462.69 | 0.23 |
| Real index copy | balanced with FP16 reranking | 319.88 / 390.54 / 395.93 | 4.43 | 145.54 | 165.03 | 0.23 |
| Frozen fixture, 28 notes / 35 chunks | fast | 21.92 / 28.26 / 29.77 | 4.23 | 14.96 | 0.00 | 0.20 |
| Frozen fixture | balanced | 226.42 / 255.17 / 259.37 | 4.45 | 15.24 | 204.23 | 0.18 |
| Frozen fixture | balanced with FP16 reranking | 110.55 / 120.24 / 121.92 | 4.38 | 15.05 | 88.24 | 0.18 |

The real-index copy was Lance table version 1714. Every sampled query's median improved with FP16 (40.4–51.4%). The aggregate P50 fell 48.4% and P95 fell 46.8%. The repeated baseline agreed with itself on every measured request. FP16 agreed on 11/12 distinct real queries. All four repeats of anonymous query 11 differed. A separate replay on the same table version confirmed a replacement at Related position four, identical top three paths and matched chunks, and empty Discover in both modes. No human labels exist for this sample. Before promoting FP16, evaluate boundary cases with human judgments and cover device fallback. Production settings and inference remain at the measured baseline.

The frozen queries returned 11 useful, 3 extra and 0 missing cards with either balanced variant. Ordered paths and matched chunks agreed throughout. Fast returned 11 useful, 31 extra and 0 missing. These labels measure direct task support and provide limited evidence about Discover. Fast has a measured relevance trade-off.

For fast searches and the FP16 candidate, profile the real-index recall stage next. Time vector search, FTS, refill rounds, row materialization and candidate aggregation separately before choosing an implementation. For perceived latency, measure editor event to first painted card in Obsidian; the default typing debounce alone is 400 ms. Whole-note scans, concurrent indexing, CPU, high_quality mode and other Vaults were outside this run.

The [288 measured requests](radar-2026-11-09.csv) retain timings in milliseconds. Warm-ups and the targeted discrepancy replay are excluded.

## Implemented retrieval optimization on 2026-11-09

The production recall path now bulk-converts dense fixed-size float32 Arrow vectors and the candidate computes display highlights on first read. Lexical evidence for ranking is still computed from the indexed passage. No precision, candidate limit, refill rule or index schema changed. Empty plugin exclusion settings also return immediately, before enumerating Vault paths.

The acceptance run used the same RTX 3060 Ti, fixed query sets and model settings described above. A single process alternated the retrieval service from `5e28d21` and the worktree implementation, sharing the same copied index, loaded models and ASGI route. Every query, mode and implementation received a warm-up. The runner compared each complete decoded API response, including scores, evidence, card ordering, warnings and echoed context, to its same-query, same-mode baseline. It failed on warnings, source leakage, changed responses or a device fallback. Indexing, model loads, transport over a socket, Obsidian debounce and paint are outside the timings.

| Real index, 644 notes / 15,313 chunks | Baseline P50 / P95, ms | Implemented P50 / P95, ms | P50 reduction | Recall P50 before / after, ms |
| --- | ---: | ---: | ---: | ---: |
| fast | 171.39 / 226.41 | 117.83 / 160.77 | 31.3% | 155.00 / 98.81 |
| balanced | 631.74 / 779.97 | 576.37 / 726.79 | 8.8% | 159.28 / 98.76 |
| high_quality | 765.30 / 936.71 | 712.87 / 865.34 | 6.9% | 159.46 / 99.61 |

All 12 real queries had lower median request time in each mode. Four shuffled rounds gave 48 observations per cell, totalling [288 anonymized real-index measurements](implementation-vault-2026-11-09.csv). These P95 values describe this query set and machine. Absolute times varied from the earlier exploratory run, so improvements use the interleaved control.

The [72 frozen-fixture measurements](implementation-fixture-2026-11-09.csv) cover one shuffled pass over 12 labeled queries per mode and implementation. Both versions returned useful/extra/missing counts of 11/31/0 for fast and 11/3/0 for both reranked modes. The measured real and frozen responses all matched the reference. Human relevance of the private notes and workloads beyond these queries remain open.

To reproduce from the repository root using a trusted reference implementation:

```powershell
git show 5e28d21:engine/services/retrieval_service.py | Set-Content -Encoding utf8 "$env:TEMP/semantix-5e28d21-retrieval.py"
engine/.venv/Scripts/python benchmarks/compare_retrieval.py --baseline "$env:TEMP/semantix-5e28d21-retrieval.py" --snapshot engine/semantix_lance --output comparison-vault.csv
engine/.venv/Scripts/python benchmarks/compare_retrieval.py --baseline "$env:TEMP/semantix-5e28d21-retrieval.py" --rounds 1 --output comparison-fixture.csv
```

### Bounded refill experiment and host measurements

The refill diagnostic compared first windows of 80 and 120 on the same real-index sample and cached query vectors. Both variants used 80 for subsequent windows. After warm-up, three measured rounds gave 36 requests per window. Mean vector first-fetch/refill totals per request were 30.00/32.99 ms at 80 and 32.16/25.45 ms at 120. FTS first-fetch/refill totals were 14.47/11.04 and 15.89/1.25 ms respectively. Both configurations recovered the same document sets, but their candidate ordering changed for every query. Across the 12 queries, 22 selected passages, 120 document hit counts and 278 document RRF scores changed. The production window remains 80. Reproduce using `benchmarks/recall_windows.py --snapshot engine/semantix_lance --output refill.json` with the same Engine interpreter. The diagnostic emits only anonymized counts/times.

On a copied five-note Vault in an isolated Obsidian 1.15.0 profile, three six-part whole-note scans (1,246 characters) with a controlled 120 ms delay per request produced four partial card DOM elements after 126.1–130.1 ms. The complete-render frame opportunity was 774.8–783.1 ms. All three cancellations retained the incomplete state; one request was already in flight and zero further requests were dispatched. These measurements exercise the real UI and loopback transport; production inference and compositor paint were outside this host run. The external host evidence folder is `C:/Users/seeyo/Documents/Codex/2026-11-09/semantix-host-latency`.

The full Engine suite passed 106 tests; the locked CUDA environment was retained. A separate real-LanceDB concurrency check held a vector result while a writer replaced the same path. Its old vector, snippet and deferred highlights agreed after conversion, the next request saw the replacement, and the same path in another Vault remained isolated. This exercises a controlled interleaving; cross-channel transactional snapshots during arbitrary concurrent writes are outside this check. Plugin lint, build, Obsidian-only type checking, radar state, indexing, index consistency and radar UX regressions passed.
