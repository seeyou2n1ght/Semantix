# Semantix Progress

Tracks the current release state and open unverified gaps. Full release history lives in GitHub Releases and `git log`; design trade-offs live in [DECISION.md](DECISION.md).

## Current Release: `v0.18.0` (2026-12-25)

Backend lifecycle/scheduling hardening and unified plugin state, notice, and diagnostic logging architecture on top of `v0.17.1` (`API_VERSION="1"`, `INDEX_VERSION="1"`):
- **Backend lifecycle, startup & reclamation**: Sleep-resilient monotonic Watchdog with Windows-safe graceful shutdown, trailing debounce timers for FTS/Vault-IDF dirty flags, lazy `jieba` dictionary init + background warmup, ONNX-only PyTorch weight release, persisted `maintenance_meta.json` timestamps for short sessions, `/search/note-scan` per-vault preemption + executor shutdown, interactive-priority query scheduling over batch indexing (preserving device native batch size and length bucketing), and optional idle reranker unloading (`SEMANTIX_IDLE_UNLOAD_SECONDS`).
- **Unified plugin status, `NoticeCenter` & hybrid logging**: Single-source `EnginePhase` (`ready / ready_degraded / starting / loading_models / indexing / disabled / disconnected / conflict / auth_error / error / rebuild_required`) driving sidebar, clickable status bar, and Settings header; `HealthStatus.AUTH_ERROR` (401) distinction; single-slot deduplicated `NoticeCenter` with 45s startup fallback and unload cleanup; always-on in-memory `PluginLogger` ring buffer (plugin + engine `stdout/stderr`) with device-local `debugLogging` toggle and redacted one-click diagnostic report; dead i18n key gate in `tests/contracts.cjs`.
- **Verification**: `npm run check` (0 warnings, 236 aligned live i18n keys, 17 documented env vars), `npm run engine:test` (132 passed).

### Baseline from `v0.17.1` (2026-12-23)

Live-vault retrieval/keyword quality hardening, Markdown sanitization repair, and ranking/streaming consistency fixes on top of `v0.17.0` (`API_VERSION="1"`, `INDEX_VERSION="1"`):
- **Markdown sanitization & UI consistency**: Fixed `src/utils/markdown.ts` regex `/<[^>]*>?/gm` truncating note tails after unclosed `<` (such as math `<` or generics), preserved fenced code blocks, stripped Obsidian `%%...%%` comments; cleared stale cards/chips in `showInsufficientContext`; removed dead `addExclusionRule` / `CARD_IGNORED_NOTICE` and stale README copy.
- **Focus Context Chips去噪与 `df=1` 孤立词降级**: Unconditionally drop `l`/`t`/`b` POS and directional/plural colloquial suffixes in Focus chips regardless of `in_vault`, filter generic English/code noise and non-allowlisted 2-char ASCII tokens, and rank `df >= 2` cross-note terms above `df == 1` singletons (100-paragraph real-vault audit: `df=1` singletons `27.5% → 1.0%`, `l`/`t` POS `13 → 0`).
- **Active Search calibration & cross-lingual recall**: Dedicated `search` thresholds (`SEARCH_MIN_RELEVANCE=0.22`, `SEARCH_MIN_RERANK_NORM=0.06`, `SEARCH_FAST_MIN_RELEVANCE=0.42`, `SEARCH_RERANK_LIMIT_BALANCED=24`, `SEARCH_RERANK_LIMIT_HIGH_QUALITY=28`, `fast_lexical_guard`), low-coverage BM25 damping (`cov < 0.30`) with `LEXICAL_BM25_NORM_FLOOR=3.0`, and reranked-only cross-lingual ASCII→CJK weight renormalization + semantic shortlist guard (real-vault 10-neg ZH FPR `30% → 20%`, 5-neg EN `fast` FPR `80% → 20%`, 24-query `balanced` `Hit@4 0.875 → 0.917`, `MRR 0.764 → 0.778`).
- **Pipeline consistency, MMR & streaming latency**: Sorted `select_by_mmr` when `len <= top_k` and guarded empty/mismatched vectors; restored `execute_note_scan` near-duplicate deduplication, single-pass 3rd-channel graph bridge recall, and dual-passage reranking; exempted 2-hop/rare-tag bridges (including unresolved wikilinks) from `DISCOVER_EXTRA_MIN_SEMANTIC`; added `RELATED_MIN_RERANK_NORM=0.015` (direct-link exempt); preserved `max(alt.semantic_score, main.semantic_score)` on dual-passage wins; reused Stage 1 recall inside `execute_stream` (`total P50 490ms → 337ms`, `-31.2%`); snapped chunker overlap starts to line/sentence boundaries.
- **Verification**: `npm run check` (0 warnings), `npm run engine:test` (123 passed), `benchmarks/eval_retrieval.py` (`eval_corpus_v2.json` CUDA: `fast` `NDCG@4=0.9474 / R@4=0.9762`, `balanced` & `high_quality` `NDCG@4=0.9610 / MRR=0.9881 / R@4=0.9881`, zero regression).

### Baseline from `v0.17.0` (2026-12-22)

Directory-agnostic dual-stream refinement, index/display granularity decoupling, backend-local model storage, and legacy cleanup on top of `v0.16.0` (`API_VERSION="1"`, `INDEX_VERSION="1"`, zero index rebuild):
- **Directory-agnostic dual-stream (`ADR-0017`)**: `RelatedRanker` adds high-threshold near-duplicate deferral (`cos >= 0.90`, backfilling when `< top_k`), removes `RELATED_SAME_FOLDER_BOOST`, and tightens `RELATED_DIRECT_LINK_THRESHOLD` (`0.22→0.25`, fast `0.40→0.45`). `DiscoverRanker` hard-excludes direct links, filters ubiquitous 2-hop hub targets (`>20%` doc frequency) via precomputed O(1) `VaultGraphService` stats, replaces folder heuristics with rare shared tags and semantic distance (`ISLAND_WAKE` requires `max_sim_to_related < 0.75`), and uses asymmetric Focus quotas (`Related=topN`, `Discover=2..3`) with a remembered collapse toggle.
- **Index/display granularity decoupling**: Preserves `chunker.py` merging (`min_child_length=120`) and full `source_text` for reranking and unique jump anchoring; adds `<1ms` zero-model `snippet_focus.py` (`focus_text` + focused `snippet`); upgrades `PopoverPreview` and jump-to-note to two-stage locating, bounded expansion (headings/list items/3 lines), keyword highlighting, and an on-demand surrounding context toggle.
- **Backend-local model storage (`engine/models/`)**: Migrated HuggingFace (`engine/models/hub/`) and ONNX (`engine/models/onnx/`) caches under `engine/models/` (overridable via `SEMANTIX_MODELS_DIR`, excluded from git via `.gitignore`); updated bilingual README with Obsidian Community Plugins installation guidance.
- **Cleanup**: Removed the Settings `MMR λ` slider (keeping backward-compatible defaults), pruned 24 unused legacy i18n keys/label branches, deduplicated snippet truncation, card serialization, and graph stats, and removed `engine/test_db/`.

### Baseline from `v0.16.0` (2026-12-22)

End-to-end CPU/GPU retrieval acceleration, zero-wait UX, ONNX Runtime hybrid backend, and 3-channel graph recall on top of `v0.15.2` (zero API/Index version break):
- **Phase 1 (Zero-Wait UX)**: Plugin L1 session LRU cache (`src/core/result-cache.ts`, 0ms instant restore on file switch / Esc), non-blocking preemption (`SearchPreemptedError` across reranker micro-batches), pure-CPU progressive two-stage rendering (`Stage 1` fast recall ~13ms -> `Stage 2` reranked update), `SEARCH_REFINING` copy, transparent hardware/acceleration badge in Settings, and `POST /search/radar/stream` NDJSON endpoint (`capabilities: [..., "radar_stream"]`).
- **Phase 2 (ONNX Runtime + Hardware-Optimal Inference)**: Added `onnxruntime` + `onnx` (`SEMANTIX_INFERENCE_BACKEND=auto|onnx|torch`) with backend-local caches under `engine/models/` (`hub/` + `onnx/`, overridable via `SEMANTIX_MODELS_DIR`, git-ignored). Auto-routes CPU embedding to fused FP32 ONNX (`3.39ms` single query, `cos=1.000000`), Apple Silicon to CoreML EP when available, x86 CPU reranking to selective FFN-only dynamic INT8 (`SEMANTIX_CPU_INT8`, `int8_ffn`), and CUDA to direct FP16 + TF32 (`bs=32`, `pad_to_multiple_of=8`), plus reranker `(model, precision, query, passage)` LRU cache.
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

- **Live Obsidian desktop visual pass** of the focused `PopoverPreview` (single-paragraph focus, keyword highlight, on-demand surrounding context toggle), `v0.15.0` chip feedback loop, clickable status bar states, and one-click diagnostic report copy across default/custom themes. Remembered Discover collapse is covered by automated tests, while cross-theme visual validation remains open.
- **Host runtime validation** of OS sleep/suspend Watchdog wakeup resilience and `SEMANTIX_IDLE_UNLOAD_SECONDS` VRAM reclamation on a live CUDA desktop.
- **Real-Vault human relevance labeling** (`benchmarks/eval_retrieval.py --export-template`) beyond the synthetic `eval_corpus_v2.json` benchmark (needed before tuning `DISCOVER_MIN_RERANK_NORM` or deciding further dual-stream changes).
