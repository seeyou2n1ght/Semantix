# Semantix Progress

Tracks the current release state and open unverified gaps. Full release history lives in GitHub Releases and `git log`; design trade-offs live in [DECISION.md](DECISION.md).

## Current Release: `v0.15.0` (2026-12-16)

Multi-device sync isolation, sidebar/settings UX polish, and continuous Focus keyword filtering:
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
