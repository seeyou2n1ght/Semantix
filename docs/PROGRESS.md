# Semantix Progress

Tracks the current release state and open unverified gaps. Full release history lives in GitHub Releases and `git log`; design trade-offs live in [DECISION.md](DECISION.md).

## Current Release: `v0.16.0` (2026-12-22)

End-to-end CPU/GPU retrieval acceleration, zero-wait UX, ONNX Runtime hybrid backend, and 3-channel graph recall on top of `v0.15.2` (zero API/Index version break):
- **Phase 1 (Zero-Wait UX)**: Plugin L1 session LRU cache (`src/core/result-cache.ts`, 0ms instant restore on file switch / Esc), non-blocking preemption (`SearchPreemptedError` across reranker micro-batches), pure-CPU progressive two-stage rendering (`Stage 1` fast recall ~13ms -> `Stage 2` reranked update), `SEARCH_REFINING` copy, transparent hardware/acceleration badge in Settings, and `POST /search/radar/stream` NDJSON endpoint (`capabilities: [..., "radar_stream"]`).
- **Phase 2 (ONNX Runtime + Hardware-Optimal Inference)**: Added `onnxruntime` + `onnx` (`SEMANTIX_INFERENCE_BACKEND=auto|onnx|torch`) with persistent fused ONNX cache (`~/.cache/semantix/onnx`). Auto-routes CPU embedding to fused FP32 ONNX (`3.39ms` single query, `cos=1.000000`), Apple Silicon to CoreML EP when available, x86 CPU reranking to selective FFN-only dynamic INT8 (`SEMANTIX_CPU_INT8`, `int8_ffn`), and CUDA to direct FP16 + TF32 (`bs=32`, `pad_to_multiple_of=8`), plus reranker `(model, precision, query, passage)` LRU cache.
- **Phase 3 & 4 (3-Channel Recall & Scaling)**: Zero-copy Vault lexical snapshot + precomputed O(1) `lexical_idf_coverage`, `Embedding || (Lexical + FTS)` overlap, parallel `note_scan`, in-memory `VaultGraphService` 3rd-channel recall (2-hop co-citation & rare cross-folder tag bridges for Focus Discover), Contextual Chunking (document lead prefix on multi-chunk body notes without schema changes), and automatic `IVF_HNSW_SQ` vector indexing for large vaults (`>= 15,000` chunks).
- **Verified benchmarks (`eval_corpus_v2.json` + 10k-chunk/30k-IDF vault, zero accuracy regression)**:
  - CPU `fast` / Stage-1 first-paint: `33.3ms → 13.8ms` (`P50 30.9ms → 13.1ms`, `2.41×`, Discover `4/21 → 5/21`)
  - CPU `balanced` cold: `1386.8ms → 690.8ms` (`P95 2203.7ms → 976.9ms`, `2.01×`, Related equal `R@4=1.0000`, Discover `4/21 → 5/21`), warm cache `7.3ms` (`~190×`), CPU `note_scan` `1701.3ms → 970.2ms`
  - CUDA `balanced` cold: `108.2ms → 100.1ms` (`P50 112.9ms → 105.2ms`, identical quality `NDCG@4=0.9696, R@4=1.0000`), warm `8.3ms`, CUDA `note_scan` `284.2ms → 209.9ms` (`-26.1%`)
  - 10k-chunk / 30k-IDF `lexical_idf_coverage`: `18.9ms → 0.28ms` (`67×`)

### Baseline from `v0.15.2` (2026-12-16)

Obsidian review compliance & on-demand model download patch on top of `v0.15.0`:
- **Obsidian review lint fix & runbook**: Removed the unnecessary type assertion flagged in `src/core/local-storage.ts` and documented Obsidian Community Plugin review pitfalls and release guardrails in [RELEASE.md](RELEASE.md).
- **On-demand reranker loading (`v0.15.1`)**: Startup preloads the reranker only when already cached locally (`is_model_cached`); uncached rerankers are downloaded on demand only when a `balanced`/`high_quality` query requests reranking (`fast` mode never downloads rerankers).
- **Strict profile & env isolation (`v0.15.1`)**: `auto` selects `gpu_m3` only on CUDA (non-CUDA/CPU/MPS default to `cpu_light`), `ServiceManager` explicitly passes `SEMANTIX_MODEL_PROFILE`, `RerankerService._load_model` refreshes profile/model identity, and `scripts/download_models.py` adds `--skip-reranker` and explicit profile resolution logging.

### Baseline from `v0.15.0` (`8a6a205`)
- **Multi-device safe storage (`minAppVersion: 1.8.7`)**: Machine-specific engine settings (mode, URL, API token, backend path, auto-start, model profile) live in Obsidian device-local storage and incremental index signatures live in IndexedDB, keeping `data.json` clean for synced retrieval preferences.
- **Sidebar & Settings UX overhaul**: Compact 4-chip bar, single-source disconnected/syncing states, selectable `PopoverPreview` with Open / Insert link actions, deduplicated hover tooltips, and streamlined Settings layout.
- **Continuous keyword quality & feedback loop**: DailyNote template boilerplate heading detection, `jieba.posseg` POS filtering + Vault structural-term concept-prior weighting (`structural_terms` in `vault_lexical_stats.json`), Focus-only soft `suppressed_display_terms`, and Context Chip `×` 2-click / `Shift+Click` auto-promotion into synced `suppressedChipTerms`.
- **Contracts & docs hardening**: Unified `npm run check` with i18n key-parity and `SEMANTIX_*` env-var drift checks (`tests/contracts.cjs`), plus layered docs (`AGENTS.md`, `docs/ARCHITECTURE.md`, `docs/RELEASE.md`, bilingual README).

### Baseline from `v0.14.0` (`89193fc`)
- Hardware-adaptive model profiles (`gpu_m3` Dual-M3 FP16 on CUDA / `cpu_light` on CPU) and guarded two-step schema recovery (`requires_rebuild`).
- Permanent sidebar Active Search, interactive Context Chips, one-click card ignore, paragraph-first Focus window, and 3-tier Settings.
- Continuous Vault smoothed IDF, protected technical symbols, parallel Vector/FTS recall, single-request `/search/note-scan`, Windows `127.0.0.1` default, and anti-bloat safe storage reclaim (60s reader grace window).

## Open / Unverified Gaps

- **Live Obsidian desktop visual pass** of the `v0.15.0` chip feedback loop (`Shift+Click ×` / 2-click promotion) and Settings textarea across default/custom themes after engine restart and lexical stats refresh.
- **Real-Vault human relevance labeling** (`benchmarks/eval_retrieval.py --export-template`) beyond the synthetic `eval_corpus_v2.json` benchmark.
