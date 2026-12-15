# Semantix Architecture

This document is the durable reference for Semantix's product scope, module boundaries, data flows, HTTP contracts, and engineering invariants. For release history and current status, see [PROGRESS.md](PROGRESS.md); for design trade-offs, see [DECISION.md](DECISION.md).

## 1. Scope

Semantix is a local-first Obsidian plugin that indexes Markdown notes and surfaces two explainable recommendation streams:

- **Related**: The notes most directly relevant to the active paragraph, selection, or search query.
- **Discover**: Relevant yet diverse notes from different topics or folders to inspire cross-topic connections.

The plugin targets desktop Obsidian (`isDesktopOnly: true` in `manifest.json`). Users can run the bundled local Python sidecar or point the plugin at a private remote engine.

### Core use cases

1. Build and incrementally maintain a Vault-scoped semantic + full-text index without losing valid data on failures.
2. Provide live Focus recommendations while writing, instant Active Semantic Search, interactive Context Chips, and one-pass Whole-Note Scans while rejecting stale responses.
3. Start, monitor, recover, and stop a local sidecar cleanly without leaking orphan processes.

### Hard constraints

- Note content stays on user-controlled infrastructure.
- Every storage, search, stats, and clear operation is strictly isolated by `vault_id`.
- Model inference never runs on Obsidian's UI/renderer thread.
- Index failures and schema mismatches remain visible and never silently destroy a valid index.

### Non-goals

- A hosted Semantix cloud service.
- A general-purpose vector database API.
- Unneeded distributed job queues or knowledge-graph infrastructure.

### Open product decisions

| ID | Question | Why it matters |
| --- | --- | --- |
| Q1 | Should remote-engine mobile usage ever be supported? | Determines manifest flags and mobile acceptance scope. |
| Q2 | Must plugin and engine versions match strictly, or only `api_version` / `index_version`? | Governs independent upgrade compatibility. |
| Q3 | *(Resolved by ADR-0008)* Unavailable reranking returns explicitly degraded semantic results (`warnings`); failure of all eligible recall channels fails the request. | Keeps degraded results distinct from a healthy no-match response. |

---

## 2. System topology

```text
Obsidian plugin (TypeScript)
  editor / search input -> freshness gate -> REST client (127.0.0.1:8000) -> Related / Discover UI
                                                   |
                                                   v
FastAPI sidecar (Python)
  routes -> RadarPipeline -> RetrievalService (Vector || FTS) -> Ranking pipeline
                  |                 |                                    |
                  v                 v                                    v
      Embedding / Reranker    LanceDB + FTS + Vault IDF           Scores, Labels & MMR
```

The plugin owns editor context, UI state, exclusions, and response freshness. The companion engine owns chunking, indexing, retrieval, ranking, storage maintenance, and model lifecycle.

### Release boundary

The Obsidian plugin lives at the repository root (`manifest.json`, `versions.json`, `package.json`), and the companion Python engine lives under `engine/`. `esbuild` outputs ignored `main.js` and `styles.css` to the root; GitHub Releases publish `main.js`, `manifest.json`, and `styles.css`. Release tags match `manifest.json`'s version string without a `v` prefix (for example `0.14.0`).

---

## 3. Module boundaries

### Plugin (`src/`)

- `main.ts`: Plugin lifecycle, settings persistence (including local `localhost` → `127.0.0.1` migration preserving `signatureSnapshots`), exclusion matcher cache, and Vault event listeners.
- `api/client.ts` & `api/types.ts`: HTTP client with `Promise.race` timeouts (15s / 30s / 60s), capability detection, and TypeScript wire types.
- `core/context.ts`: Captures paragraph-first Focus context (260-char cursor-centered window with heading ancestry) or explicit text selection.
- `core/query-gate.ts`: Filters trivial edits so minor cursor/character jitter does not spam searches.
- `core/result-stabilizer.ts`: Preserves relative card order for surviving results across adjacent updates without keeping obsolete cards.
- `core/radar.ts`: Manages Focus, Active Search, Context Chip interactions, and Whole-Note Scans with monotonic search IDs and `context_id` freshness checks.
- `core/sync.ts`: Coordinates batched full rebuilds, incremental sync queues, startup/reconnect reconciliation, and Vault clear operations.
- `core/service-manager.ts`: Local sidecar auto-start, health polling, bounded crash recovery (3-attempt circuit breaker), and clean shutdown.
- `ui/`: Sidebar (`radar-view.ts`), native hover preview (`popover-preview.ts`), and 3-tier settings (`settings.ts`).

### Engine (`engine/`)

- `main.py`: FastAPI routes, auth token guard, watchdog, background maintenance loop, and process lifecycle.
- `models.py`: Pydantic request/response contracts.
- `config/model_config.py`: Hardware-adaptive model profiles (`auto`, `gpu_m3`, `cpu_light`), pinned model revisions, and FP16/FP32 loading options.
- `config/ranking_config.py`: Single source of truth for recall budgets, rerank limits, weights, Discover gates, and MMR defaults.
- `services/embedding_service.py` & `services/reranker_service.py`: Shared singleton model services with query LRU cache, batch query encoding, and length-bucketed CrossEncoder inference.
- `services/index_service.py`: Header-aware Markdown chunking (`min_child_length=120`, fenced code preservation), cross-document batched embedding with per-doc failure isolation, and fast Vault IDF calculation from pre-tokenized `fts_tokens`.
- `services/lexical.py`: Technical symbol protection (`C++`, `C#`, `Next.js`, etc.), Chinese/English discourse stopwords, continuous Vault smoothed IDF scoring, and weighted query/chip term selection.
- `services/retrieval_service.py`: Parallel Vector + FTS recall with bounded seen-document refill, RRF fusion, cosine backfill for FTS-only hits, and candidate aggregation.
- `services/radar_service.py`: Orchestrates Focus, Active Search, and single-request Whole-Note Scans (`/search/note-scan`).
- `services/ranking/`: Feature extraction, score normalization, Related admission, Discover gating + NumPy-vectorized MMR, and evidence-based card labels.
- `storage/lancedb_storage.py`: Vault-scoped persistence, atomic document replacement, safe schema recreation, FTS index management, and anti-bloat maintenance.

---

## 4. Data flows

### Indexing & consistency

1. Full indexing and incremental sync share document preparation and request batching (up to 25 notes / 150,000 characters per batch; an oversized single note ships alone). Empty cleaned notes remove their stale index rows.
2. The frontend yields between batches and throttles index-state persistence so Obsidian stays responsive.
3. The backend embeds chunks across a batch in one call; if a batch fails, it falls back to per-document encoding so one unreadable/corrupt note never destroys healthy neighbors or its own previous valid index.
4. Startup, reconnect, and exclusion changes reconcile the local Vault against `GET /index/paths` using per-Vault/endpoint `(mtime, size)` signatures. Missing/changed files are queued for sync and obsolete/excluded paths are queued for deletion without re-embedding unchanged notes.
5. Full rebuild replaces valid notes first and removes obsolete paths afterward, then triggers an immediate FTS rebuild and Vault lexical stats refresh.
6. Reconciliation, full rebuild, and Vault clear are mutually exclusive within a plugin instance.
7. When a model profile change alters the vector dimension (for example `512d` ↔ `1024d`), the engine starts safely in read-only schema-mismatch mode (`requires_rebuild: true` in `/health`) instead of deleting data. Recovery requires an explicit two-step confirmation (`POST /index/recreate-schema/request` → `/confirm`), which refuses already-healthy databases with HTTP `409`.

### Radar search (`focus`, `search`, and `note-scan`)

1. **Freshness & cancellation**: Every query carries a `context_id` and monotonic search ID. Typing/cursor edits immediately invalidate stale Focus responses; typing does not double-trigger cursor timers (`selectionSet && !docChanged`). Cancelling detaches `requestInFlight` so follow-up queries are never blocked.
2. **Focus vs. Active Search (`POST /search/radar`)**:
   - `query_mode: "focus"`: Tracks the active paragraph or selection, returning **Related** and **Discover** streams (Discover collapses automatically when empty).
   - `query_mode: "search"`: Used by the sidebar search box and Context Chip clicks, returning a single unified high-relevance list (`discover: []`).
   - Responses include `query_terms` (rendered as interactive Context Chips) and per-card `matched_terms` and `source_text` for precise jump/preview highlighting.
3. **Continuous Vault IDF & Hybrid Recall**:
   - Vault-scoped smoothed IDF (`vault_lexical_stats.json`) and dynamic domain terms replace the retired 30% binary adaptive-stopword toggle.
   - Technical symbols (`C++`, `C#`, `Next.js`) are mapped to collision-free tokens during indexing and querying; Chinese/English discourse stopwords are excluded from FTS and Context Chips while keeping semantic embeddings intact.
   - Vector and FTS channels run in parallel (up to 45 distinct documents each with bounded seen-document refill), then fuse via RRF with cosine backfill for FTS-only rows.
4. **Reranking & Dual-Stream Selection**:
   - `fast` skips CrossEncoder and applies dedicated fast-mode relevance gates.
   - `balanced` reranks up to 16 candidates (with bounded dual-passage reranking for top 6 candidates) and `high_quality` up to 20, plus a dedicated Discover overflow budget (`DISCOVER_EXTRA_RERANK_BUDGET = 6`) with a reranker rejection floor (`DISCOVER_MIN_RERANK_NORM = 0.05`).
   - Related combines normalized semantic, reranker, and IDF-weighted lexical scores with bounded folder/tag/link bonuses.
   - Discover filters out near-duplicates and Related paths, then selects diverse bridges via vectorized MMR (`default λ = 0.65`).
   - If reranking is unavailable, the engine returns explicitly degraded semantic results with a `warnings` flag.
5. **Whole-Note Scan (`POST /search/note-scan`)**:
   - Splits the note into bounded parts, embeds all parts in one batch, runs lightweight per-part recall, aggregates cross-part consensus, executes **one** unified deduplicated CrossEncoder pass (`predict_pair_scores`), and runs global MMR over the Discover pool. Older engines fall back gracefully to client-side per-part requests.
6. **Card navigation & labels**:
   - Each card carries at most one evidence-based label (`MISSING_LINK`, `ISLAND_WAKE`, `CONCEPT_BRIDGE`, `CROSS_DOMAIN`, or `TOPIC_TAG`).
   - `source_text` enables exact passage jump and preview without guessing line numbers.

### Sidecar lifecycle

1. Desktop auto-start launches the local engine from `engine/.venv` when present and binds to `127.0.0.1:8000` by default (avoiding Windows IPv6 `localhost` fallback latency).
2. Health polling uses bounded backoff and a 3-attempt crash circuit breaker. Quiet polling skips redundant `/index/status` scans while healthy.
3. The backend monitors `SEMANTIX_PARENT_PID` and exits cleanly when Obsidian closes.

---

## 5. HTTP boundary

`engine/models.py`, `engine/main.py`, and `src/api/types.ts` are authoritative. When `SEMANTIX_API_TOKEN` is set, every route requires the `X-Semantix-Token` header.

| Method | Route | Purpose |
| --- | --- | --- |
| `GET` | `/health`, `/ready`, `/ping` | Engine state (`ok`, `loading`, `error`), active model profile, `requires_rebuild`, `schema_error`, and `capabilities`: `["vault_indexed_paths", "continuous_idf", "query_mode", "note_scan_batch", "schema_recreate"]`. |
| `GET` | `/index/status`, `/metrics` | Vault-scoped indexed counts and engine-wide storage/latency metrics. |
| `GET` | `/index/paths` | Distinct indexed paths for the requested `vault_id`. |
| `POST` | `/index/batch`, `/index/delete` | Replace indexed documents or delete paths within a Vault. |
| `POST` | `/index/clear/request`, `/index/clear/confirm` | Two-step Vault-scoped destructive index clear. |
| `POST` | `/index/recreate-schema/request`, `/index/recreate-schema/confirm` | Two-step schema recreation when vector dimensions mismatch (returns `409` if healthy). |
| `POST` | `/index/compute-stopwords`, `/index/rebuild-fts` | Recompute Vault lexical IDF stats and rebuild FTS index. |
| `POST` | `/search/radar` | Primary Focus / Active Search query (`query_mode: "focus" \| "search"`). |
| `POST` | `/search/note-scan` | Single-request multi-part whole-note scan with consensus ranking and global MMR. |
| `POST` | `/maintenance/run` | Physical database maintenance. Supports `retention_days` (`>= 1`, default `7`) and manual `reclaim_now: true` (safe 60-second active-reader grace window). |

Current wire versions: `API_VERSION = "2"`, `INDEX_VERSION = "2"`.

---

## 6. Storage, isolation, and maintenance

- Default storage path is `engine/semantix_lance` (anchored to `engine/` regardless of working directory; overridden by `SEMANTIX_DB_PATH`).
- Every row and query filters by `vault_id`.
- Vault lexical stats (`vault_lexical_stats.json`) and custom stopwords (`custom_stopwords.json`) write atomically via temp file + `os.replace`.
- **Storage maintenance (ADR-0012 amended)**:
  - Scheduled background cleanup always honors `retention_days >= 1` (default `7` days).
  - Manual **Optimize storage** (`reclaim_now=True`) uses a safe 60-second active-reader grace window (`grace_seconds >= 60`; `< 60` raises `ValueError`), always keeps `delete_unverified=False`, prunes expired versions via `ds.cleanup_old_versions()`, compacts only when fragment count (`>= 16`) or tombstones (`>= max(200, 20% rows)`) warrant it, and optimizes FTS indices independently via `ds.optimize.optimize_indices()`—preventing repeated maintenance clicks from duplicating FTS files or bloating disk space.

---

## 7. Architecture invariants

- Every persistence and retrieval path `MUST` filter by `vault_id`.
- A failed document update `MUST NOT` delete its previous valid index; a successful replacement `MUST` remove obsolete chunks.
- Business logic `MUST` reuse shared embedding and reranking services (`EmbeddingService`, `RerankerService`).
- The frontend `MUST` reject stale search IDs or `context_id` values.
- Loading, partial, degraded, schema-mismatch, and failed states `MUST NOT` be reported as full success.
- Version numbers `MUST` be updated only through `npm run version -- [patch|minor|major]`.
