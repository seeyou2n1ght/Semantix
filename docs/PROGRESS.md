# Semantix Progress

Tracks the current release state and open unverified gaps. Full release history lives in GitHub Releases and `git log`; design trade-offs live in [DECISION.md](DECISION.md).

## Current Release: `v0.15.2` (2026-12-16)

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
