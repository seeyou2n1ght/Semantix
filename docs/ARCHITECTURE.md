# Semantix Architecture Contracts

Cross-boundary contracts between the Obsidian plugin (root) and the Python sidecar (`engine/`). For implementation details, inspect the codebase directly; for design rationale, see [DECISION.md](DECISION.md).

## 1. System Topology & Release Boundary

```text
Obsidian plugin (TypeScript, desktop-only)
  editor / search input -> freshness gate -> REST client (127.0.0.1:8000) -> Related / Discover UI
                                                   |
                                                   v
FastAPI sidecar (Python, engine/)
  routes -> RadarPipeline -> RetrievalService (Vector || FTS) -> Ranking & MMR
                  |                 |
                  v                 v
      Embedding / Reranker    LanceDB + FTS + Vault IDF
```

- **Ownership**: The plugin owns editor context, exclusions, UI state, and response freshness (`context_id` + monotonic search ID). The engine owns chunking, indexing, retrieval, ranking, model lifecycle, and physical storage.
- **Release boundary**: `esbuild` outputs ignored `main.js` and `styles.css` at the repo root. GitHub Releases publish `main.js`, `manifest.json`, and `styles.css` on numeric tags matching `manifest.json` (e.g. `0.14.0`).

## 2. HTTP Contracts (`API_VERSION = "1"`, `INDEX_VERSION = "1"`)

`engine/models.py`, `engine/main.py`, and `src/api/types.ts` are authoritative. When `SEMANTIX_API_TOKEN` is configured, every route requires `X-Semantix-Token`.

| Method | Route | Contract |
| --- | --- | --- |
| `GET` | `/health`, `/ready`, `/ping` | Reports `ok \| loading \| error`, active `model_profile`, `embedding_dim`, `requires_rebuild`, `schema_error`, and `capabilities`: `["vault_indexed_paths", "continuous_idf", "query_mode", "note_scan_batch", "schema_recreate", "radar_stream"]`. |
| `GET` | `/index/status`, `/metrics` | Vault-scoped indexed counts + engine-wide storage/timing metrics. |
| `GET` | `/index/paths` | Distinct indexed paths for `vault_id`; storage failure returns HTTP error, never an empty list. |
| `POST` | `/index/batch`, `/index/delete` | Vault-scoped document replacement (preserving prior valid chunks on failure) and path deletion. |
| `POST` | `/index/clear/request`, `/index/clear/confirm` | Two-step Vault-scoped destructive clear. |
| `POST` | `/index/recreate-schema/request`, `/index/recreate-schema/confirm` | Two-step schema recreation for dimension mismatches (returns HTTP `409` if already healthy). |
| `POST` | `/index/compute-stopwords`, `/index/rebuild-fts` | Recompute Vault lexical stats (`vault_lexical_stats.json`: smoothed IDF, domain terms, boilerplate headings, structural terms) and rebuild FTS index. |
| `POST` | `/search/radar`, `/search/radar/stream` | Focus or Active Search query (`query_mode: "focus" \| "search"`), supporting optional `custom_stopwords`, Focus-only soft `suppressed_display_terms`, per-vault cooperative rerank preemption, and progressive NDJSON streaming (`/search/radar/stream`), echoing `context_id` and returning `query_terms`, `related`, `discover`, and optional `warnings`. |
| `POST` | `/search/note-scan` | Multi-part whole-note scan accepting at most 20 parts per request. The plugin sends larger scans in sequential batches and merges each batch's results while reporting overall progress. Each request applies cross-part consensus, Focus-only soft `suppressed_display_terms`, per-vault cooperative preemption, one unified rerank pass, and global MMR within that batch. |
| `POST` | `/maintenance/run` | Physical maintenance: scheduled runs honor `retention_days >= 1` (default `7`); manual `reclaim_now: true` uses safe `grace_seconds >= 60` (`delete_unverified=False`). |

## 3. Core Data Flows & Isolation

- **Indexing & reconciliation**: Startup, reconnect, and exclusion changes reconcile local files against `GET /index/paths` using per-Vault/endpoint `(mtime, size)` signatures. Full rebuild replaces valid notes before deleting obsolete paths. Reconciliation, full rebuild, and clear are mutually exclusive within a plugin instance.
- **Retrieval & ranking**: Hybrid Vector + FTS recall runs in parallel with bounded seen-document refill, RRF fusion, continuous Vault IDF weighting, and protected technical symbol tokens. CPU progressive search uses `/search/radar/stream` to reuse one recall pass for the initial fast results and final reranked results. If an older engine lacks that capability, the plugin falls back to separate fast and reranked requests. In Focus mode, `RelatedRanker` applies high-threshold near-duplicate deferral (`cos >= 0.90`), while `DiscoverRanker` hard-excludes direct links, filters ubiquitous 2-hop hub targets via `VaultGraphService`, and ranks directory-agnostically by semantic distance + bridge signals. Final cards run lightweight `<1ms` sub-paragraph focus selection (`focus_text`) while preserving full `source_text` as the unique jump/preview anchor. Unavailable reranking degrades explicitly via response `warnings`; loss of all eligible recall channels fails the request.
- **Storage**: Default DB path is `engine/semantix_lance` (overridden by `SEMANTIX_DB_PATH`), and local model/ONNX caches live under `engine/models/` (`hub/` + `onnx/`, overridden by `SEMANTIX_MODELS_DIR`, git-ignored). Every row, query, and deletion filters by `vault_id`. JSON lexical/stopword/maintenance-metadata files (`vault_lexical_stats.json`, `custom_stopwords.json`, `maintenance_meta.json`) write atomically via temp file + `os.replace`.

## 4. Open Product Decisions

| ID | Question | Impact |
| --- | --- | --- |
| Q1 | Should remote-engine mobile usage ever be officially supported? | Manifest flags and mobile test scope. |
| Q2 | Must plugin and engine versions match strictly, or only `api_version` / `index_version`? | Cross-version upgrade policy. |
