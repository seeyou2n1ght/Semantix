# Semantix architecture

The desktop plugin owns editor context, exclusions and presentation. It rejects stale results using a search sequence number and `context_id`. The Python engine owns models, indexing, retrieval, ranking and persistence. The default endpoint is `http://127.0.0.1:8000`.

## HTTP interface

The plugin and engine use API version `1` and index version `1`. The storage module's internal `INDEX_SCHEMA_VERSION` is separate. The request and response types live in [engine/models.py](../engine/models.py) and [src/api/types.ts](../src/api/types.ts). See [engine/main.py](../engine/main.py) for routes. When `SEMANTIX_API_TOKEN` is set, send `X-Semantix-Token` on each request.

| Method | Route | Behavior |
| --- | --- | --- |
| GET | `/health`, `/ready` | Return model loading status, devices, precision, versions, capabilities, embedding dimension and schema compatibility. Check `requires_rebuild` and reranker status separately even when `status` is `ok`. |
| GET | `/ping` | Return a heartbeat and timestamp. This does not check model readiness. |
| GET | `/index/status`, `/metrics` | Report vault indexing status and engine-wide metrics respectively. |
| GET | `/index/paths` | List distinct paths for one vault. Storage errors fail the request. |
| POST | `/index/batch`, `/index/delete` | Replace successfully encoded documents or delete selected paths in the specified vault. |
| POST | `/index/clear/request`, `/index/clear/confirm` | Require a single-use confirmation for one vault. |
| POST | `/index/recreate-schema/request`, `/index/recreate-schema/confirm` | Only for incompatible dimensions. The request lists affected vaults. Confirmation recreates the shared table for all of them. Both routes reject a compatible schema with HTTP 409. |
| POST | `/index/compute-stopwords`, `/index/rebuild-fts` | Recompute lexical statistics for a vault or rebuild the table's full-text index. |
| POST | `/search/radar`, `/search/radar/stream` | Accept `focus` or `search`. Echo `context_id` and return query terms, Related, Discover and warnings. Streaming sends newline-delimited JSON. |
| POST | `/search/note-scan` | Accept up to 20 parts and combine evidence within one batch. The plugin sends longer notes in sequential batches and merges their results. |
| POST | `/maintenance/run` | Scheduled cleanup retains at least one day, seven by default. Immediate reclaim keeps at least 60 seconds of history and sets `delete_unverified=False`. |

The engine advertises `vault_indexed_paths`, `continuous_idf`, `query_mode`, `note_scan_batch`, `schema_recreate` and `radar_stream`. The plugin uses `EnginePhase` for the sidebar, status bar and settings. An incompatible schema requires user action even if the model has loaded.

## Retrieval

1. Encode the query while preparing lexical evidence and full-text search. Scope retrieval and refills to `vault_id` and apply path exclusions. Exact cosine search bypasses existing approximate indexes. A bounded refill retrieves more documents when many chunks come from one note.
2. Combine vector and lexical ranks. Weight terms by vault document frequency and preserve technical symbols. Focus can also retrieve passages from notes that share references or uncommon tags. Fetch the nearest passage per selected path. Report `graph_refill_incomplete` if paths remain missing.
3. Fast skips reranking. Other modes group passages by length and cache scores for complete ordered batches within a vault. Compatible CPU and CUDA models can reuse recorded computations after an output check. See [ADR-0019](DECISION.md) for the constraints.
4. Focus defers near duplicates in Related. Discover excludes direct links and favors distinct notes. Active Search assigns both quotas to Related. Keep `source_text` for locating a passage and `focus_text` for the shorter preview. Suppressed Focus keywords affect display only.
5. Progressive CPU search reuses the initial candidates for final reranking. Older engines without streaming use separate requests. A newer search can cancel work in the same vault. Missing reranking produces a warning. If every eligible recall channel fails, the request fails.

## Storage and recovery

The plugin compares indexed paths with local modification times and sizes at startup, on reconnect and after exclusion changes. Reconciliation, full rebuild and clear are mutually exclusive within one plugin instance. An ordinary rebuild replaces valid notes before removing obsolete paths. Failed replacements preserve the previous index.

The database defaults to `engine/semantix_lance`. Row reads, writes and deletions use `vault_id`. Schema recreation is a separate database-wide operation. Lexical statistics, stopwords and maintenance timestamps use temporary files and atomic replacement. Model and ONNX caches default to `engine/models/`. See [environment variables](../README.md#engine-environment-variables) for path overrides.
