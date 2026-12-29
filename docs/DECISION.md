# Semantix design decisions

See [architecture](ARCHITECTURE.md) for current interfaces and [benchmarks](../benchmarks/README.md) for measurements. The identifiers below match earlier revisions in Git.

## ADR-0001  Run models outside Obsidian

A separate Python process keeps model loading and inference out of the editor. The default engine runs locally. A private remote engine requires explicit configuration and receives the text sent for indexing and search.

## ADR-0002  Keep the last valid index for each note

A shared table uses `vault_id` to distinguish notes with the same path. Encode the replacement before merging it. Deleting the old chunks first would lose a working index if encoding or insertion failed.

## ADR-0003  Let the editor decide which response is current

The engine reports API and index versions and echoes `context_id`. The plugin checks the context and request order because requests can finish out of order, even after cancellation.

## ADR-0004  Keep one source for each kind of documentation

The readmes cover setup. [Architecture](ARCHITECTURE.md) describes interfaces, [project status](PROGRESS.md) tracks gaps, and the [release guide](RELEASE.md) covers publishing. Git holds historical snapshots. This avoids copying old test counts and default values into current instructions.

## ADR-0005 to ADR-0007  Package the desktop plugin at the repository root

The earlier split into frontend and backend directories was superseded by the root plugin and `engine/` layout. Obsidian reads the root manifest. Builds produce `main.js` and `styles.css` there. Releases include those files and `manifest.json`. Users install the Python engine separately.

## ADR-0008  Distinguish a missing score from a poor match

The reranker returns raw logits. The ranker normalizes each score once. Bounded refills keep a long note from taking every candidate slot. If reranking is unavailable, show that results are degraded. If every eligible recall channel fails, return an error. Scans distinguish incomplete results from a completed scan.

## ADR-0009  Pin the M3 reranker

The M3 reranker distinguished paraphrases from same-person, different-event matches in a controlled example. Keep its tested revision in `engine/config/model_config.py`. ADR-0014 retains the smaller base model on machines with lower memory budgets. The two models can rank the same notes differently.

## ADR-0010 and ADR-0011  Preserve useful lexical evidence

Common terms can describe a vault's main subject. Keep them searchable and discount their contribution using vault statistics. Explicit stopwords still apply. Protect technical names and symbols during tokenization. Weak matches should not set the normalization scale for stronger matches. ADR-0014 replaced the old binary frequency threshold.

## ADR-0012  Protect active readers during maintenance

Scheduled cleanup keeps a retention window. Immediate reclaim keeps at least 60 seconds of history and preserves unverified files. Maintain full-text indexes separately because unconditional table optimization duplicated those indexes on LanceDB 0.29.2.

## ADR-0013  Reconcile paths without clearing the vault

Files may change while Obsidian is closed. Compare indexed paths and local signatures on reconnect. Replace current notes before deleting obsolete paths. Serialize reconciliation, rebuild and clear. A content change that preserves both size and modification time can escape detection.

## ADR-0014  Choose model profiles and ranking by use case

Automatic selection uses `gpu_m3` on CUDA and `cpu_light` elsewhere. Switching embedding dimensions requires explicit table recreation because the vectors are incompatible. Use continuous document frequency weights. Focus has separate Related and Discover quotas. Active Search uses the combined quota for Related.

## ADR-0015  Keep machine settings local

Sync retrieval preferences through `data.json`. Store connection details, the API token, model selection and debug logging on the device. Keep file signatures in IndexedDB because a large vault can exceed local storage limits.

## ADR-0016  Preserve candidate budgets while reducing inference time

On CPU, keep embedding in FP32 and use selective INT8 for supported reranker feed-forward layers. Quantizing more layers changed scores in trials. On CUDA, group inputs by length. Run lexical work while encoding the query, and let interactive searches proceed between indexing batches. ADR-0019 replaces the earlier approximate index and per-pair cache.

## ADR-0017  Separate ranking, preview and navigation

Folder names are unreliable topic labels. Defer near duplicates in Related. Exclude direct links from Discover and discount common link targets. Keep full passages for reranking and locating text, then choose a shorter excerpt for display. A short excerpt alone may occur several times in a note.

## ADR-0018  Share recall and keep separate relevance rules

Explicit searches and writing suggestions have different relevance thresholds. Apply cross-language adjustments only with reranking evidence. Focus keyword suppression affects display. Streaming reuses one set of candidates for the initial and final results, avoiding a second retrieval pass.

## ADR-0019  Preserve vector recall and repeatable scores

2026-12-29

- Approximate search missed candidates in a controlled comparison. Use exact cosine search for both initial results and refills. Leave old indexes in place to avoid a destructive migration. The cost grows with the number of chunks.
- A long bridge note can crowd out shorter notes. Refill only missing paths and return the nearest passage for each selected note.
- Reusing individual scores can change dynamic INT8 batch composition and reorder results. Cache complete ordered batches per vault. Separate CUDA single-query vectors from batched vectors because padding can change rounding. This reduces cache reuse across different requests.
- CUDA graph replay is limited to frequent padded single-query lengths on compatible FP16 BGE-M3 models. Cap the number of shapes to bound memory use. For the oneDNN INT8 base reranker, trace the padded encoder at load time. Both paths check equality before use and fall back to ordinary inference on failure. Initial capture and tracing take extra time.
- Keep model precision, candidate limits and score thresholds unchanged. Check response digests per query because mean quality scores can hide rank changes.

## ADR-0020  Share a release number and recommend engine updates separately

The plugin and engine are installed independently. Comparing their release numbers directly would prompt an engine update after every UI change. Instead, mark releases with relevant engine changes in the [release script](RELEASE.md). Compare the running engine's numeric version from `/health` with that recommendation locally. The reminder is advisory. Engine readiness, feature support and index compatibility still follow health, capabilities and schema checks.
