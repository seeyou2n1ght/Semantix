# Semantix Progress

Tracks the current release state and open unverified gaps. Full release history lives in GitHub Releases and `git log`; design trade-offs live in [DECISION.md](DECISION.md).

## Current Release: `v0.14.1` (2026-12-16)

Documentation & verification hardening patch on top of `v0.14.0`:
- Unified verification entrypoint (`npm test` / `npm run check`) with automated i18n key-parity and `SEMANTIX_*` env-var documentation drift checks (`tests/contracts.cjs`), plus simplified CI workflows.
- Layered agent/user documentation: lean root `AGENTS.md`, scoped `engine/AGENTS.md`, contract-only `docs/ARCHITECTURE.md`, on-demand `docs/RELEASE.md`, and split `README.md` + `README.zh-CN.md`.

### Baseline from `v0.14.0` (`89193fc`)
- Hardware-adaptive model profiles (`gpu_m3` Dual-M3 FP16 on CUDA / `cpu_light` on CPU) and guarded two-step schema recovery (`requires_rebuild`).
- Permanent sidebar Active Search, interactive Context Chips, one-click card ignore, paragraph-first Focus window, and 3-tier Settings.
- Continuous Vault smoothed IDF, protected technical symbols, parallel Vector/FTS recall, single-request `/search/note-scan`, Windows `127.0.0.1` default, and anti-bloat safe storage reclaim (60s reader grace window).

## Open / Unverified Gaps

- **Live Obsidian desktop visual pass** of the `v0.14.x` bundle across light/dark/custom themes (narrow sidebar breadcrumb wrap, `PopoverPreview` hover without tooltip overlap, and two-step schema rebuild dialog).
- **Real-Vault human relevance labeling** (`benchmarks/eval_retrieval.py --export-template`) beyond the synthetic `eval_corpus_v2.json` benchmark.
