# Semantix Progress & Release History

This document tracks the current release status, verified improvements, remaining gaps, and milestone history. For architecture contracts see [ARCHITECTURE.md](ARCHITECTURE.md); for design trade-offs see [DECISION.md](DECISION.md).

## Current Release: `v0.14.0` (2026-12-16)

`v0.14.0` is a major upgrade across retrieval quality, speed, storage safety, and daily writing/search ergonomics.

### Key Highlights

- **Hardware-Adaptive Model Profiles (Dual-M3 GPU / CPU Light)**:
  - Automatically selects `gpu_m3` (`BAAI/bge-m3` 1024d + `BAAI/bge-reranker-v2-m3`, FP16 on CUDA) on NVIDIA GPUs and `cpu_light` (`BAAI/bge-small-zh-v1.5` 512d + `BAAI/bge-reranker-base`, FP32) on pure CPU (`API_VERSION=2`, `INDEX_VERSION=2`).
  - Safe two-step schema recovery (`POST /index/recreate-schema/request` + `/confirm`, HTTP `409` guard when healthy) when upgrading from 512d to 1024d or switching profiles—never silently wipes data.
- **Active Search, Context Chips & Cleaner 3-Tier Settings**:
  - Permanent sidebar semantic search bar (`Esc` or clear returns immediately to live writing focus), unified relevance list in search mode, and auto-collapsing empty Discover section in focus mode.
  - Interactive Context Chips (`query_terms`): click to narrow search, click `×` to mute a noisy term for the session.
  - One-click card ignore, paragraph-first Focus window (260-char cursor-centered), and streamlined 3-tier Settings (Status & Index / Daily Settings / Advanced & Maintenance). Retired dead mobile hibernation code and the old manual adaptive-stopword drawer.
- **Continuous Vault IDF & Smarter Retrieval**:
  - Replaced the binary 30% adaptive-stopword toggle with automatic Vault-scoped smoothed IDF (`vault_lexical_stats.json`), dynamic domain terms, protected technical symbols (`C++`, `C#`, `Next.js`), Chinese discourse stopwords (`之所以`, etc.), and `min_child_length=120` short-paragraph merging.
  - Added Discover rerank overflow (`DISCOVER_EXTRA_RERANK_BUDGET=6`) with reranker rejection floor (`DISCOVER_MIN_RERANK_NORM=0.05`) and independent fast-mode relevance gates.
- **End-to-End Speedups (Measured Locally)**:
  - **Windows local connection**: Switched default `backendUrl` from `localhost` to `127.0.0.1` with automatic local-mode migration preserving `signatureSnapshots`, eliminating `2,056 ms` IPv6 fallback stalls (`→ 0.40 ms`).
  - **Whole-note scan (`POST /search/note-scan`)**: Single batch embed + lightweight per-part recall + cross-part consensus + **one** unified CrossEncoder rerank pass + global MMR. Real-DB `balanced` (9,062 chunks / 693 notes, Dual-M3 FP16): 5 parts `1,625 ms → 509 ms` (3.2×), 10 parts `3,429 ms → 809 ms` (4.2×), 20 parts `7,104 ms → 1,405 ms` (5.1×).
  - **Vault IDF recalculation**: Fast-path reads pre-tokenized `fts_tokens` directly (`2,857 ms → 432 ms`, 6.6× faster).
  - **Per-query retrieval**: Parallel Vector + FTS recall, length-bucketed reranker batching, bounded dual-passage reranking (`top 6` in `balanced`), 256-entry query LRU cache, and NumPy-vectorized MMR.
- **Safe Storage Optimization & Anti-Bloat Fix (ADR-0012 Amended)**:
  - Fixed LanceDB 0.29.2 maintenance bloat where clicking "Optimize storage" created duplicate FTS index copies and rewrote unprunable fragments.
  - Scheduled maintenance honors `retention_days >= 1` (default 7 days); manual **Optimize storage** (`reclaim_now=True`) uses a safe 60-second active-reader grace window (`delete_unverified=False`) and updates FTS indices independently. Verified on an isolated copy of a 693-note / 9,062-chunk database: Run 1 reclaimed **`163.25 MB → 70.43 MB`** (-92.82 MB freed), Run 2 stayed **`70.43 MB → 70.43 MB`** (zero bloat).
- **UI & Stability Polish**:
  - Removed overlapping Obsidian black tooltip (`aria-label`) on cards while keeping native `PopoverPreview` clean; moved context breadcrumb to its own row for narrow sidebars; fixed link insertion when the sidebar has focus; added HTTP timeouts (`15s/30s/60s`), stale-dimmed file transitions, startup auto-hydration, and actionable error/empty banners.

### Open / Unverified Items

- **Live Obsidian desktop click-through verification** of the final `v0.14.0` bundle across light/dark/custom themes (including narrow-sidebar breadcrumb wrap, `PopoverPreview` hover, and two-step schema rebuild UI).
- **Real-Vault human relevance labeling** (`benchmarks/eval_retrieval.py --export-template`) beyond the 35-note / 45-query synthetic corpus (`eval_corpus_v2.json`).

---

## Milestone Release History

| Version | Date | Summary |
| --- | --- | --- |
| `0.14.0` | 2026-12-16 | Dual-M3 GPU / CPU Light auto-profiles, continuous Vault IDF, Active Search + Context Chips + Ignore, 3-tier Settings, single-request whole-note scan, `127.0.0.1` default, two-step schema recovery, and anti-bloat safe storage reclaim. |
| `0.13.0` | 2026-11-09 | Batch Arrow vector conversion, lazy display highlight computation, and empty-exclusion fast path. |
| `0.12.0` | 2026-10-30 | Vault-scoped `/index/paths` reconciliation with persisted `(mtime, size)` signatures, safe full rebuild without pre-clearing valid documents, unified exclusion matcher, and host-verified Obsidian acceptance. |
| `0.11.7` | 2026-10-29 | Defensive cleanup, isolated pytest DB harness, and nonzero history retention during maintenance (ADR-0012). |
| `0.11.6` | 2026-10-28 | Multi-panel Radar synchronization and duplicate sidebar leaf consolidation. |
| `0.11.5` | 2026-10-28 | Pinned `BAAI/bge-reranker-v2-m3` default reranker, coherent passage evidence, and refined highlight filtering (ADR-0009). |
| `0.11.0–0.11.4` | 2026-10 | Explicit raw-logit reranking, degraded fallback warnings, bounded seen-document refill, and root-level plugin release packaging (ADR-0007, ADR-0008). |
