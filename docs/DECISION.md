# Semantix Architecture Decisions

This file records durable decisions and their trade-offs. Current implementation facts live in `ARCHITECTURE.md`; superseded ADRs remain as history.

## Decision index

| ADR | Decision | Status | Date |
| --- | --- | --- | --- |
| ADR-0001 | Local sidecar with explicit private-remote option | Accepted | 2026-09-14 |
| ADR-0002 | Vault-scoped LanceDB with atomic document replacement | Accepted | 2026-09-14 |
| ADR-0003 | Versioned REST boundary with frontend context ownership | Accepted | 2026-09-14 |
| ADR-0004 | Four-document Agent Harness with a separate release changelog | Accepted | 2026-09-14 |
| ADR-0005 | Separate monorepo source layout from the Obsidian release contract | Accepted | 2026-09-14 |
| ADR-0006 | Position Obsidian Plugin as repository root product with Engine companion | Accepted | 2026-09-15 |
| ADR-0007 | Flatten built plugin assets to root and enforce desktop-only contract | Accepted | 2026-09-18 |
| ADR-0008 | Keep retrieval evidence and incomplete-result states explicit | Accepted | 2026-10-02 |
| ADR-0009 | Use a pinned M3 reranker with an explicit legacy resource option | Accepted | 2026-10-28 |
| ADR-0010 | Discount adaptive frequent-term evidence without deleting FTS terms | Accepted | 2026-10-28 |
| ADR-0011 | Use strength-aware lexical normalization and preserve alphanumeric query tokens | Accepted as a bounded invariant repair | 2026-10-28 |
| ADR-0012 | Retain a bounded history window during database maintenance | Accepted for local implementation | 2026-10-29 |
| ADR-0013 | Reconcile indexed paths without clearing valid documents first | Accepted for local implementation | 2026-10-30 |
| ADR-0014 | Dual-M3 model profiles, continuous IDF, adaptive dual-stream and active search | Accepted on feature branch | 2026-12-16 |
| ADR-0015 | Split device-local settings and IndexedDB index signatures from synced `data.json` | Accepted | 2026-12-16 |
| ADR-0016 | CPU/GPU retrieval & reranking acceleration without recall-budget cuts | Accepted | 2026-12-22 |
| ADR-0017 | Directory-agnostic dual-stream refinement and index/display granularity decoupling | Accepted | 2026-12-22 |

## ADR-0001: Local sidecar with explicit private-remote option

**Status:** Accepted  
**Date:** 2026-09-14  
**Nature:** Documents the existing architecture.

### Context

Embedding and reranking are too heavy for the Obsidian renderer, while note privacy favors user-controlled execution.

### Alternatives considered

1. Run models inside the plugin: simpler deployment but blocks or enlarges the renderer and weakens process isolation.
2. Use a hosted service: easier centralized operations but conflicts with the local-first privacy boundary.
3. Use a local Python sidecar with an explicit private-remote endpoint: preserves process separation and user control at the cost of a second runtime.

### Decision and consequences

Use the local sidecar by default and allow an explicitly configured private-remote engine. Model work stays outside the renderer, but the project must maintain lifecycle, protocol compatibility, and secure remote-deployment guidance.

## ADR-0002: Vault-scoped LanceDB with atomic document replacement

**Status:** Accepted  
**Date:** 2026-09-14  
**Nature:** Documents an existing, regression-tested integrity rule.

### Context

Multiple Vaults share one engine process, and a note may shrink, fail embedding, or be updated concurrently with later retries.

### Alternatives considered

1. Delete then insert: simple but loses the previous valid index when encoding or insertion fails.
2. Separate physical database per Vault: strong isolation but adds lifecycle and migration overhead.
3. Scope rows by `vault_id` and atomically replace each successfully encoded document: minimal storage topology while preserving failure safety.

### Decision and consequences

Use explicit `vault_id` filtering and LanceDB merge replacement. Failed documents retain their previous entries; every new storage path must prove Vault scoping and replacement semantics with tests.

## ADR-0003: Versioned REST boundary with frontend context ownership

**Status:** Accepted  
**Date:** 2026-09-14  
**Nature:** Documents the existing client-server boundary.

### Context

The plugin and engine are separate deliverables. Editor activity can issue overlapping requests whose responses arrive out of order.

### Alternatives considered

1. Unversioned request/response calls: least code but cannot negotiate compatibility or reject stale results reliably.
2. Stateful backend sessions: centralizes ordering but adds server state and cleanup.
3. Versioned REST plus frontend-generated `context_id`: keeps the engine stateless and lets the editor own freshness.

### Decision and consequences

Expose API and index versions through health responses, and echo the frontend-generated `context_id` from Radar searches. The frontend discards stale results; API examples and TypeScript/Pydantic types must remain synchronized.

## ADR-0004: Four-document Agent Harness with a separate release changelog

**Status:** Accepted  
**Date:** 2026-09-14

### Context

Nine overlapping project documents had accumulated duplicated, stale, and contradictory setup, API, retrieval, roadmap, and architecture claims. Agents need a small routing surface without losing durable release history.

### Alternatives considered

1. Keep all topic documents: preserves familiar filenames but continues duplication and drift.
2. Put every fact, including release history, into four Harness documents: fewer files but mixes immutable released history with current progress.
3. Use four Harness documents plus root `README.md` and `AGENTS.md`: one current source per concern, with release history cleanly absorbed into `PROGRESS.md`.

### Decision and consequences

Use `ARCHITECTURE.md`, `PROGRESS.md`, `DECISION.md`, and `TESTING.md` as the only Markdown files under `docs/`. Keep root `README.md` and `AGENTS.md`. Historical release chronology is consolidated directly into `PROGRESS.md` under Release History.

## ADR-0005: Separate monorepo source layout from the Obsidian release contract

**Status:** Accepted  
**Date:** 2026-09-14

### Context

Semantix keeps an Obsidian TypeScript client and a Python Engine in one repository, while Obsidian reads repository-root metadata and installs three flat GitHub Release assets.

### Decision and consequences

Keep source under `frontend/` and `backend/`. Move the single authoritative `manifest.json` and `versions.json` to the repository root, generate ignored plugin assets under `frontend/dist/`, and publish only `main.js`, `manifest.json`, and `styles.css`. Release tags exactly equal the manifest version. This avoids duplicate metadata and preserves the frontend/backend boundary.

## ADR-0006: Position Obsidian Plugin as repository root product with Engine companion

**Status:** Accepted  
**Date:** 2026-09-15

### Context

The previous `frontend/` and `backend/` monorepo layout implied an equal, full-stack web application structure. However, the Obsidian plugin is the primary product that Obsidian users install and interact with, while the Python engine acts as a managed local sidecar/companion service controlled by the plugin lifecycle. Furthermore, separating `frontend/package.json` from root `manifest.json` led to cross-directory traversal scripts and unnatural development ergonomics.

### Decision and consequences

Elevate the Obsidian plugin to the repository root (`package.json`, `tsconfig.json`, `esbuild.config.mjs`, `src/`). Rebrand and move the Python backend to `engine/`. This aligns with the official Obsidian community plugin layout, enables natural developer workflows (`npm run dev` at root), removes all parent-directory traversal scripts, and clearly defines the backend as an auxiliary calculation engine. Engine management commands are integrated into root scripts using `uv`.

## ADR-0007: Flatten built plugin assets to root and enforce desktop-only contract

**Status:** Accepted  
**Date:** 2026-09-18

### Context

While ADR-0006 moved the plugin source to the repository root, `esbuild` still emitted output artifacts to `dist/`, causing divergence with the official Obsidian Community Plugin guidelines. Obsidian's runtime loader strictly expects `manifest.json`, `main.js`, and `styles.css` at the plugin root, meaning local vault development (`.obsidian/plugins/semantix`) and BRAT installation could not resolve `main.js`. Additionally, `manifest.json` declared `isDesktopOnly: false`, conflicting with the plugin's reliance on a local Python companion process.

### Decision and consequences

1. Reconfigure `esbuild.config.mjs` to output directly to the repository root (`outdir: "."`), emitting `main.js` and `styles.css` alongside `manifest.json`.
2. Add `/main.js` and `/styles.css` to `.gitignore` to prevent generated bundle artifacts from polluting git.
3. Update `package.json` `"main"` to `"main.js"`, and align `version-bump.mjs` and `.github/workflows/release.yml` to check and package root assets.
4. Set `"isDesktopOnly": true` in `manifest.json` and provide `"authorUrl"` to satisfy community plugin review requirements.


## ADR-0008: Keep retrieval evidence and incomplete-result states explicit

**Status:** Accepted

**Date:** 2026-10-02

### Context

A real-model probe found that CrossEncoder's default sigmoid output was treated as raw logits and normalized again. Candidates outside the reranked prefix substituted semantic scores for reranker evidence. Fixed chunk-depth recall could fill its budget with one long document. Whole-note scans waited for every part, and local stabilization could retain obsolete cards indefinitely without another response.

### Alternatives and decision

- Explicit raw logits plus one ranking conversion, instead of depending on model activation defaults or retuning weights around compressed scores.
- A bounded reranked shortlist for balanced/high-quality modes, instead of mixing unscored candidates with reranker rejections or reranking every recalled document. This retains the 16/20 inference budgets, at the cost of omitting candidates outside the shortlist; labeled recall evaluation remains necessary.
- Bounded refill excluding seen documents, instead of unlimited overfetch or raising a fixed chunk limit. This improves document coverage but may increase latency; the per-channel round cap is in ranking configuration.
- Degraded semantic fallback with an additive response warning when reranking is unavailable, instead of silently reporting normal quality or failing all searches. If all eligible recall channels fail, fail the request.
- Progressive whole-note results with explicit partial/cancelled/failed states, instead of a blank wait for all parts. Keep current result positions stable without preserving obsolete evidence.

No index migration, release version change, or ranking-weight/threshold retuning is part of this decision. Broad relevance claims require a labeled real-Vault evaluation; synthetic gates and small model probes do not establish them.


## ADR-0009: Use a pinned M3 reranker with an explicit legacy resource option

**Status:** Accepted

**Date:** 2026-10-28

### Context

The legacy base reranker preferred a same-person park event over a useful recovery paraphrase. Raising content-only admission thresholds lost useful paraphrases while retaining unrelated notes; reranking extra passages did not fix the model's judgment. A frozen 27-query stock-pipeline comparison with M3 improved useful balanced cards from 39 to 42 and reduced unrelated cards from 11 to 3 without changing embedding/index, score transforms, weights or gates. These controlled regression findings do not prove general or real-Vault accuracy, and M3 uses more memory and inference time.

### Alternatives and decision

Use the standard official `BAAI/bge-reranker-v2-m3` at tested revision `953dc6f6f85a1b2dbfca4c34a2796e7dde08d41e`, safetensors with remote code disabled. Share identity and loading options between the model service and pre-downloader. Keep the previous 512-token pair budget rather than adopting M3's much larger default context; long pairs can be truncated. Preserve existing embedding/profile/index and ranking parameters, requiring no index rebuild.

Retain only an explicit environment choice of the legacy base model for resource compatibility, rather than silently substituting a cheaper model on failure or adding a new UI selector. GPU failure retries the same model on CPU. Loading or terminal inference failure remains visible through health state and `reranker_unavailable` semantic fallback, with no repeated automatic model loading after failure. Top-level health `ok` continues to mean semantic availability for old clients, while additive fields and the message state actual reranker availability.


## ADR-0010: Discount adaptive frequent-term evidence without deleting FTS terms

**Status:** Accepted

**Date:** 2026-10-28

**Nature:** Retrieval-quality behavior; no wire or index migration.

### Context

Removing every term found in at least 30% of a Vault's notes can erase useful topic signals, especially in focused or small Vaults. The existing adaptive-filter control should reduce generic lexical influence while preserving those terms as searchable evidence.

### Alternatives considered

1. Keep adaptive terms as hard FTS exclusions: simple, but can remove useful lexical recall.
2. Change global lexical/BM25/RRF weights: broad side effects without labeled cross-topic evidence.
3. Keep adaptive terms in FTS and discount their per-candidate lexical evidence: preserves recall and bounds the change to matched terms in the selected passage.

### Decision and consequences

Choose option 3. Base function words and custom stopwords remain hard FTS exclusions; adaptive terms meeting the per-Vault 30% document-frequency cutoff remain searchable. For the candidate's selected indexed FTS tokens (note title, heading ancestry, and child passage; excluding directory names and expanded parent context), use the maximum matched-term strength: generic/function-like terms that remain after exact filtering receive 0.25, adaptive frequent terms 0.5, and any informative term 1.0. Apply the factor after batch lexical normalization. Raw BM25/RRF inputs remain unchanged, and highlight selection is evaluated separately from score qualification. Preserve existing setting and wire names, requiring no migration or index rebuild. These values are conservative heuristics, not calibrated probabilities or evidence of real-Vault relevance gains; acceptance requires controlled regression and separate relevance evaluation.

Compatibility clarification (2026-10-28): an older engine interprets adaptive=true as hard FTS removal, so health now declares the soft-discount capability explicitly. The plugin keeps the saved preference but sends false and shows inactive status until the connected endpoint declares capability and a bounded Vault recalculation succeeds. This avoids deleting lexical recall on older engines while preserving connection compatibility. A failed preparation remains inactive until a manual recalculation, setting change, or later reconnection; endpoint and request generations reject stale results.

## ADR-0011: Use strength-aware lexical normalization and preserve alphanumeric query tokens

**Status:** Accepted as a bounded invariant repair

**Date:** 2026-10-28

**Nature:** Retrieval candidate behavior; no global weights, model, index, version, or deployment change.

### Context

Applying lexical strength only after the previous shared normalization let weak-evidence rows influence normalization for stronger-evidence rows. Adaptive token extraction could also fragment full alphanumeric names. A separate proposed reservation of 25%/50% of the fixed 16/20 reranker candidate budget for semantic results needed scrutiny for starvation and useful exact matches.

### Alternatives considered

1. Keep shared normalization and current token splitting: weak rows can set stronger rows' scale, and alphanumeric names can be split.
2. Normalize each positive strength against the maximum raw BM25 of rows at least as strong, exclude zero-strength rows from denominators, and reuse full alphanumeric query terms: bounded normalization change with the existing final caps and display rules retained.
3. Reserve part of the fixed reranker budget for semantic candidates: synthetic checks reduced the useful exact count from 1 to 0, radar_service source file was byte-equal to baseline after the rejected code was removed, and starvation remained unresolved.

### Decision and consequences

Accept option 2 as a bounded invariant repair, supported by deterministic defect reproduction and controlled real-model nonregression. Final lexical contribution caps remain 0.25/0.5/1.0; raw BM25/RRF ordering, global weights, model, index, version, and deployment do not change. Single ASCII `C` and `R` may contribute rank evidence only when they equal complete whitespace-delimited indexed tokens; `C++` and `C#` do not qualify as `C` evidence. Display retains the minimum two-character rule for all terms. Adaptive extraction reuses full alphanumeric query terms such as `GPT4o`, `Python3`, and `Go`. Existing stored snapshots require normal recalculation; no automatic production change or migration is performed. `C++`/`C#` conflation with `C` is deferred, and full strength from one ordinary informative word remains a known limitation. Evidence and probe JSON are recorded at `C:/Users/seeyo/Documents/Codex/2026-10-28/semantix-lexical-validation`; the final 89-test engine run passed without pytest warnings in 8.93 seconds. A frozen 12-query/28-note real-model comparison retained identical useful/irrelevant/missing counts (fast 11/31/0; balanced 11/3/0), card order and scores. It shows no measured relevance improvement; the final single-letter boundary repair is separately covered by real-FTS tests and the full suite, since no frozen input exercises that branch. No real-Vault or latency acceptance is claimed.

## ADR-0012: Retain a bounded history window during database maintenance

**Status:** Accepted for local implementation

**Date:** 2026-10-29

### Context

The maintenance button sent a selected retention period but the engine always optimized with zero days. LanceDB 0.29.2 documents that zero days removes every verified version except the latest, and `delete_unverified=True` may remove files from an in-progress write without an age check. The heading-only indexing fallback separately truncated text to 500 characters.

### Decision and consequences

Manual maintenance uses the requested retention, or the current retention when the body is omitted; scheduled maintenance uses the same policy. The minimum is one day, the default remains seven days, and saved zero-day settings migrate to one day. Leave `delete_unverified=False`, retaining LanceDB's age protection for files from incomplete writes. The nonzero window allows ordinary readers on recent snapshots to finish while older history remains eligible for pruning; it is not a guarantee for arbitrarily long reads or independent processes. Do not use disk-size reduction as the correctness criterion. Heading-only text is split into bounded overlapping chunks instead of being truncated; body-bearing notes retain their existing chunking path.

**2026-12-16 Amendment (Manual immediate reclaim & anti-bloat maintenance):** Scheduled background maintenance continues to honor `retention_days >= 1` (default 7 days). Explicit user-triggered "Optimize storage" (`POST /maintenance/run` with `reclaim_now=True`) may instead prune snapshots older than a bounded **60-second** active-reader grace window (`grace_seconds >= 60`, strictly refusing `< 60` and keeping `delete_unverified=False`) so users can immediately reclaim space after rebuilds or bulk deletions without waiting days. Maintenance inspects real fragment and FTS index state before compacting or optimizing indices, preventing LanceDB 0.29.2 `table.optimize()` from fabricating duplicate FTS index copies or doubling disk usage inside the active retention window.

## ADR-0013: Reconcile indexed paths without clearing valid documents first

**Status:** Accepted for local implementation

**Date:** 2026-10-30

### Context and alternatives

File events received only while the plugin is loaded cannot describe changes made while Obsidian is closed. Replacing the currently visible files alone also leaves deleted, renamed or newly excluded paths in storage. Clearing the Vault before rebuilding would destroy valid indexes when a subsequent read, embedding or submission fails. Re-embedding every note on every health poll would impose unnecessary model work.

### Decision and consequences

Expose an explicitly Vault-scoped indexed-path inventory, keep successful local file signatures, and reconcile at connection/lifecycle boundaries and when exclusions change. Expand exclusions to concrete known paths for the exact-path search API, and apply the same matcher to displayed cards. Missing/failed inventory must remain distinguishable from an empty index; destructive cleanup requires a successful inventory and current local file enumeration. Full rebuild replaces eligible files individually and removes obsolete paths without clearing the valid indexes of current files first.

Coordinate reconciliation, full rebuild and clear within the plugin instance, and wait for in-flight incremental work before the clear boundary. A successful clear may discard earlier queued work, while later file events remain eligible for sync. Failed clear retains pending work. This coordination is not a distributed lock for independent clients or processes.

Local mtime/size signatures detect ordinary filesystem changes; they do not prove content identity when another tool preserves both values. An explicit full rebuild remains the repair path for that case. Host acceptance and representative real-Vault cost must be measured separately from controlled regression tests. The shared rerank shortlist and relevance gates remain unchanged; whole-note stream identity is repaired without claiming a new global semantic MMR pass.

## ADR-0014: Dual-M3 model profiles, continuous IDF, adaptive dual-stream and active search

**Status:** Accepted (`v0.14.0`)
**Date:** 2026-12-16

### Context and alternatives

1. **Embedding & inference**: `bge-small-zh-v1.5` (512d) had weak bilingual/code/long-context recall, and FP32 reranking on GPU cost ~150–210 ms per query. Upgrading unconditionally to `bge-m3` (1024d) would hurt pure-CPU machines, while silently dropping mismatched tables would violate index integrity.
2. **Lexical weighting**: The 30% binary adaptive-stopword threshold, manual drawer, capability-negotiation state machine, and hardcoded weak-word/POS lists added disproportionate complexity for fragile lexical scoring.
3. **Product & UX**: Passive writing-only follow lacked a direct semantic search entry, forced empty Discover sections to occupy half the sidebar, and exposed 15+ settings across 4 cards including dead mobile hibernation code.

### Decision and consequences

- **Hardware-aware Model Profiles (`engine/config/model_config.py`)**: Default to `gpu_m3` (`BAAI/bge-m3` 1024d + `BAAI/bge-reranker-v2-m3`, FP16 on CUDA) when CUDA is available, and `cpu_light` (`BAAI/bge-small-zh-v1.5` 512d + `BAAI/bge-reranker-base`, FP32) on pure CPU, overridable via `SEMANTIX_MODEL_PROFILE` or Settings. Vector dimension mismatches surface `requires_rebuild=true` in `/health` rather than silently deleting stored tables.
- **Continuous Vault IDF & protected symbols**: Replace the 30% binary adaptive stopword state machine, hardcoded weak-term lists, and `jieba.posseg` heuristics with Vault-scoped smoothed IDF (`vault_lexical_stats.json`), dynamic Vault domain dictionary registration, protected technical symbol tokens (`C++`, `C#`, `Next.js`, etc.), and IDF-weighted query reduction for long paragraphs.
- **Context-adaptive dual-stream & Discover recovery**: Keep Related + Discover in `focus` mode with an independent Discover rerank overflow budget (`DISCOVER_EXTRA_RERANK_BUDGET=6`), reranker rejection floor (`DISCOVER_MIN_RERANK_NORM=0.05`), and UI auto-collapse when Discover is empty. In `search` mode, return a single unified high-relevance list (`discover: []`). Add `POST /search/note-scan` for single-request multi-part consensus + global MMR.
- **Equal focus on writing follow + active search & 3-tier settings**: Paragraph-first Focus context (260-char cursor-centered window), permanent sidebar semantic search box (Esc/clear returns to Focus), interactive Context Chips (`query_terms`), one-click card ignore, and a 3-tier Settings layout (Health+Index overview, 4-item Daily Settings, collapsed Advanced & Maintenance). Retired `enableOnMobile` and adaptive-stopword UI/preparation code.
- **Trade-offs**: Upgrading from `INDEX_VERSION=1` (512d) to `gpu_m3` (1024d) requires a one-time index rebuild and downloading `BAAI/bge-m3` weights. Real-Vault human relevance labeling and Obsidian host UI acceptance remain separate verification steps.

## ADR-0015: Split device-local settings and IndexedDB index signatures from synced `data.json`

**Status:** Accepted  
**Date:** 2026-12-16  
**Nature:** Plugin persistence layering; no backend HTTP or storage schema change.

### Context

Obsidian Vault sync tools (Obsidian Sync, Git, Syncthing, cloud drives) routinely sync `.obsidian/plugins/semantix/data.json` across machines with different hardware, operating systems, and filesystem layouts (for example, a desktop with an NVIDIA GPU using `gpu_m3` + auto-start vs. a CPU-only laptop needing `cpu_light` and a different `engine/` path). Storing machine-bound engine settings, `apiToken`, and frequently rewritten `indexSignatures` inside `data.json` caused cross-device profile/path overwrites, credential syncing, and frequent merge conflicts during incremental indexing.

### Alternatives considered

1. Keep everything in `data.json` and ask users to exclude it from sync: avoids code changes, but loses cross-device sync for shared retrieval preferences (`exclusionRules`, `rankingMode`, `customStopwords`, etc.).
2. Move both device settings and `indexSignatures` into `app.saveLocalStorage`: minimal code, but shares Chromium's 5–10 MB `localStorage` quota across all vaults/plugins and performs synchronous main-thread JSON serialization on every incremental index write.
3. Move `indexSignatures` into the Python engine storage: ties signatures to the physical vector DB, but requires cross-boundary HTTP contract changes and backward-compatibility negotiation.
4. Store the 7 device-local engine settings via Obsidian's Vault-scoped `app.loadLocalStorage` / `app.saveLocalStorage` (requiring `minAppVersion: "1.8.7"`), store `indexSignatures` in browser-native `IndexedDB` (`semantix-local-state`), and keep only shared UX/retrieval settings in `data.json`.

### Decision and consequences

Choose option 4.

- **Device-local settings (`app.loadLocalStorage` / `app.saveLocalStorage`, key `semantix-local-settings`)**: `backendMode`, `backendUrl`, `apiToken`, `autoStartServer`, `pythonPath`, `backendPath`, and `modelProfile`. Editing local settings or auto-switching ports never writes `data.json`.
- **Synced settings (`data.json`)**: `rankingMode`, `topNResults`, `debounceDelay`, `autoTrigger`, `mmrLambda`, `exclusionRules`, `syncBatchInterval`, `dbRetentionDays`, and `customStopwords`.
- **Index signatures (`IndexedDB`, DB `semantix-local-state`, store `index-signatures`, keyed by `vaultId`)**: asynchronous, non-blocking, high-quota, never written to `.obsidian/`, keeping `data.json` quiet during normal writing and indexing.
- **Migration & foreign-device protection**: On first load with empty local storage, legacy `data.json` entries are migrated when the legacy `backendPath` exists locally (or is empty/remote), migrating only the current `vaultId` signatures and cleaning legacy keys from `data.json`. If a legacy `local` `backendPath` does not exist on the current machine, the plugin treats it as synced from another un-upgraded device, initializes safe local defaults (`modelProfile: "auto"`, `autoStartServer: false`, `backendPath: ""`), and leaves the synced `data.json` untouched until that other machine upgrades.
- **Trade-offs**: Raises `manifest.json` `minAppVersion` from `1.7.2` to `1.8.7`. Multi-device users upgrading from `<= 0.14.1` should upgrade the plugin on all synced machines together so legacy `data.json` cleanup does not affect an older plugin version.

## ADR-0016: CPU/GPU retrieval & reranking acceleration without recall-budget cuts

**Status:** Accepted  
**Date:** 2026-12-22  
**Nature:** Engine inference, lexical recall, and pipeline concurrency optimization; no HTTP wire or LanceDB schema change.

### Context

Profiling on pure CPU (`cpu_light`: `BAAI/bge-small-zh-v1.5` + `BAAI/bge-reranker-base`) showed that CrossEncoder reranking accounted for ~98% of `balanced` query latency (P50 1190ms, P95 2204ms), while on a 10,000-chunk / 30,000-IDF-term Vault, `lexical_idf_coverage` alone consumed ~18.9ms (40% of recall) by recomputing `max(idf_map.values())` per candidate and running regexes over pre-tokenized `fts_tokens`. On CUDA (`gpu_m3` on RTX 3060 Ti), `CrossEncoder.predict(batch_size=8)` issued multiple kernel launches, single-query embedding paid `SentenceTransformer.encode` wrapper overhead, and `Embedding` ran serially before lexical/FTS recall and `note_scan` parts ran serially.

### Alternatives considered

1. **Shrink `RERANK_LIMIT_BALANCED` / `DISCOVER_EXTRA_RERANK_BUDGET` or drop `c.lexical_score > 0` from Discover overflow**: Controlled ablation on `eval_corpus_v2.json` showed shrinking budgets reduced Discover hits (4→2 on CPU) or Recall@4 (1.0000→0.9881 on CUDA), and dropping `c.lexical_score > 0` reduced CPU NDCG@4 (`0.9678→0.9546`). Rejected.
2. **Dynamic INT8 quantization on Embedding or full CrossEncoder**: Controlled probes showed Embedding INT8 degraded cosine parity vs FP32 (`min_cos=0.944`), risking incompatibility with stored FP32 vectors, and full CrossEncoder INT8 drifted logits (`MAE≈2.90`) and hurt Recall@4 at high thread counts. Rejected.
3. **Unconditionally replace all PyTorch inference with ONNX Runtime CPU MLAS**: Benchmarking on Intel 16-thread CPU showed ORT transformer fusion accelerated `bge-small-zh-v1.5` 4.9× (`16.5ms→3.39ms`, `cos=1.000000`), whereas ORT CPU MLAS INT8 on `bge-reranker-base` (~1050ms, ~919MB on disk) was slower than PyTorch `oneDNN` selective FFN-INT8 (~690ms, zero extra disk copy). Unconditional replacement rejected in favor of hardware-optimal hybrid routing.
4. **Hybrid ONNX Runtime + PyTorch inference, zero-wait UX (L1 cache, preemption, CPU two-stage progressive rendering), 3-channel graph recall, contextual chunking, and large-vault ANN**: Delivers maximal speed and quality gains with zero API/Index version break (`API_VERSION="1"`, `INDEX_VERSION="1"`).

### Decision and consequences

Choose option 4:
- **Zero-wait plugin UX & cooperative preemption**: Add in-memory L1 session cache (`src/core/result-cache.ts`, 0ms instant restore on file switch / Esc, invalidated on index or setting mutations); remove head-of-line blocking when engine declares `"radar_stream"` capability and preempt stale reranks across micro-batches via per-vault monotonic `search_generation` (`SearchPreemptedError`); auto-enable two-stage progressive rendering on pure-CPU engines (`Stage 1` fast recall ~13ms -> `Stage 2` reranked update) alongside `POST /search/radar/stream`.
- **Hybrid ONNX Runtime + PyTorch inference (`SEMANTIX_INFERENCE_BACKEND=auto|onnx|torch`)**: Persist fused ONNX graphs under `engine/models/onnx/` (overridable via `SEMANTIX_MODELS_DIR`). In `auto` mode, route CPU embedding to fused FP32 ONNX (`onnx_fp32`, `3.39ms`, `cos=1.000000`), x86 CPU reranking to selective FFN-only dynamic INT8 via PyTorch `oneDNN` (`SEMANTIX_CPU_INT8=1`, `int8_ffn`), Apple Silicon to CoreML EP when available, and CUDA to direct FP16 + TF32 (`max_batch_size=32`, `pad_to_multiple_of=8`). Never quantize embedding models.
- **Runtime thread tuning (`SEMANTIX_CPU_THREADS`, auto up to 16 logical CPUs when `OMP_NUM_THREADS`/`MKL_NUM_THREADS` unset)** and **Reranker `(model, precision, query, passage)` LRU cache (1024 entries)**.
- **O(1) Vault lexical snapshot, 3rd-channel graph recall, contextual chunking & large-vault ANN**: Cache immutable `(idf, median_idf, max_idf, boilerplate_headings, structural_terms)` per Vault in `LanceDBStorage`; precompute per-query IDF coverage specs once per search; overlap `Embedding` with `Lexical + FTS` recall and parallelize `note_scan`; add vault-isolated in-memory `VaultGraphService` (2-hop co-citation & rare cross-folder tag bridges for Focus Discover); inject concise document lead context into multi-chunk body embeddings without schema changes; automatically create `IVF_HNSW_SQ` vector indices during maintenance for vaults with `>= 15,000` chunks.
- **Verification**: On `eval_corpus_v2.json`, CPU `fast` / Stage-1 dropped from 33.3ms to 13.8ms (P50 13.1ms, 2.41×, Discover `4/21→5/21`); CPU `balanced` cold dropped from 1386.8ms to 690.8ms (P95 2203.7ms→976.9ms, 2.01×) with equal Related metrics (`NDCG@4=0.9628, R@4=1.0000`) and improved Discover (`4/21→5/21`); CUDA `balanced` dropped 108.2ms→100.1ms and CUDA `note_scan` 284.2ms→209.9ms with identical quality (`NDCG@4=0.9696, R@4=1.0000`); warm cache hits run in ~7–8ms (and 0ms on L1 plugin cache); 10k-chunk / 30k-IDF `lexical_idf_coverage` dropped 18.9ms→0.28ms (67×). Real-Vault human relevance labeling and macOS CoreML host testing remain open verification items.

## ADR-0017: Directory-agnostic dual-stream refinement and index/display granularity decoupling

**Status:** Accepted  
**Date:** 2026-12-22  
**Nature:** Dual-stream ranking refinement, focused preview UX, backend-local `engine/models/` cache, and legacy UI/config cleanup; keeping `API_VERSION="1"`, `INDEX_VERSION="1"`.

### Context

1. **Directory assumptions hurt flat & PARA vaults**: Treating top-level folder differences (`is_cross_domain`) as domain boundaries failed in flat Zettelkasten vaults (always `False`) and misfired in PARA vaults (treating `1-Projects/` vs `3-Resources/` of the same topic as cross-domain while hiding distinct domains under `3-Resources/`). Single-folder vaults also triggered `RELATED_SAME_FOLDER_BOOST` (+0.02) on every candidate, silently lowering the rejection gate.
2. **Unfiltered 2-hop hubs & direct links in Discover**: Common hub targets (e.g. `[[Home]]`) could claim `DISCOVER_EXTRA_RERANK_BUDGET` and emit false `CONCEPT_BRIDGE` badges, while directly linked notes could still leak into Discover.
3. **Chunk merging vs preview readability**: `chunker.py` merges short adjacent paragraphs (`min_child_length=120`) to preserve embedding quality, but `PopoverPreview` expanded unboundedly across non-blank lines, flooding hover previews with unrelated neighboring paragraphs or entire compact lists.

### Alternatives considered

1. **Collapse Related + Discover into a single stream immediately**: Simplifies UI, but deferred until a real-Vault golden evaluation set quantifies how often unlinked distant notes are crowded out of Top-K.
2. **Disable `min_child_length=120` chunk merging or run extra CrossEncoder passes per sub-paragraph**: Disabling merging hurts embedding recall on short bullets; running extra CrossEncoder passes on CPU would add ~300–500ms latency, regressing ADR-0016. Rejected.
3. **Overwrite `source_text` with the narrowed sub-paragraph**: Short sub-paragraphs frequently repeat inside a note, breaking `findSourceLines` unique-match guarantees. Rejected.

### Decision and consequences

- **Directory-agnostic dual-stream**:
  - `RelatedRanker`: remove `RELATED_SAME_FOLDER_BOOST`, tighten `RELATED_DIRECT_LINK_THRESHOLD` (`0.22→0.25`, fast `0.40→0.45`), and add high-threshold near-duplicate deferral (`cos >= 0.90`, backfilling if `< top_k`).
  - `DiscoverRanker` & `VaultGraphService`: hard-exclude `is_direct_link`, inject Vault-scoped `(hub_targets, rare_tags, has_multi_tld)` to filter ubiquitous 2-hop hubs (`>20%` doc frequency, min 20), replace cross-folder tag/domain heuristics with rare shared tags and semantic distance (`ISLAND_WAKE` requires `max_sim_to_related < 0.75`), keep `DISCOVER_MIN_RERANK_NORM=0.05` / `DISCOVER_MIN_RELEVANCE=0.26` until calibrated by real-Vault golden eval, and use asymmetric Focus quotas (`Related=topN`, `Discover=2..3`) with a remembered collapse toggle.
  - Remove the `MMR λ` slider from Settings UI (keeping `mmrLambda` default compatibility) and prune 12 unused legacy `LABEL_*` mappings/keys.
- **Index/display granularity decoupling**:
  - Keep `chunker.py` merging intact. Add `<1ms` zero-model `snippet_focus.py` to select the most relevant sub-paragraph as additive `focus_text` + focused `snippet`, while preserving full `source_text` as the unique anchor.
  - Upgrade `PopoverPreview` and jump-to-note to two-stage locating (`source_text` chunk anchor -> `focus_text` sub-paragraph), bounded expansion (stopping at headings, list boundaries, or 3 lines/side), keyword highlighting, and an on-demand "Show surrounding context" toggle.

## ADR-0018: Search/Focus gate separation, reranked-only cross-lingual calibration, and single-recall streaming

**Status:** Accepted (`v0.17.1`)  
**Date:** 2026-12-23  
**Nature:** Lexical chip filtering, retrieval/ranking calibration, and streaming/note-scan pipeline consistency; keeping `API_VERSION="1"`, `INDEX_VERSION="1"`.

### Context

Live-vault testing on a 697-note bilingual Obsidian vault (`gpu_m3`) and a subsequent end-to-end pipeline audit exposed four classes of defects:
1. **Focus Context Chips**: Gating `l` POS and colloquial suffix filters on `not in_vault` let colloquial fragments pass once indexed, while raw Vault-IDF sorted `df == 1` singletons (27.5% of chip slots) ahead of `df >= 2` cross-note terms.
2. **Active Search vs. Focus gates & cross-lingual recall**: Sharing Focus's high `RELATED_MIN_RELEVANCE=0.35` starved active search queries, while single-term low-coverage BM25 overlaps inflated negative FPR (30%) and pure-ASCII queries matching CJK notes lost 15% score ceiling (`lexical_norm=0`). However, applying cross-lingual renormalization in `fast` mode (`rr_norm == sem_norm`) inflated `0.85*sem` to `1.0*sem` and raised English negative FPR to 80%.
3. **Pipeline inconsistencies**: `select_by_mmr` returned `len <= top_k` pools unsorted; `execute_note_scan` defeated near-duplicate deferral (`top_k=len(features)`), omitted 3rd-channel graph bridge recall, and skipped dual-passage reranking; `_select_rerank_shortlist` filtered out `< 0.35` cosine 2-hop bridges that `DiscoverRanker` explicitly exempted; `execute_stream` executed Vector/FTS/Graph recall twice.
4. **Markdown sanitization**: `/<[^>]*>?/gm` in `src/utils/markdown.ts` truncated note bodies after unclosed `<` characters.

### Decision and consequences

- **Focus chips**: Apply `l`/`t`/`b` POS and colloquial/generic-ASCII display filters unconditionally in Focus (leaving FTS/Search untouched) and tier `df >= 2` / structural / emphasized terms above `df == 1` singletons when Vault IDF stats are mature (`len(idf_map) >= 50`, `max_idf >= 4.0`).
- **Search & cross-lingual calibration**: Use dedicated `SEARCH_*` gates (`SEARCH_MIN_RELEVANCE=0.22`, `SEARCH_MIN_RERANK_NORM=0.06`, `SEARCH_FAST_MIN_RELEVANCE=0.42`, `SEARCH_RERANK_LIMIT_BALANCED=24`, `SEARCH_RERANK_LIMIT_HIGH_QUALITY=28`), apply `cov / 0.30` damping below `cov=0.30` with `LEXICAL_BM25_NORM_FLOOR=3.0`, and restrict cross-lingual ASCII→CJK weight renormalization to `is_reranked=True` only (avoiding `fast`-mode negative inflation). Add `RELATED_MIN_RERANK_NORM=0.015` (direct-link exempt) for Focus Related.
- **Single-recall streaming & note-scan parity**: Share one `_recall_candidates_stage` across Stage 1 and Stage 2 of `execute_stream` (`-31.2%` total latency); pass note-scan consensus bonuses into `RelatedRanker.rank(..., top_k=top_k_related, extra_bonus_by_path=...)` so near-duplicate deferral remains active, attach single-pass graph bridge recall on part 0, and preserve `max(alt.semantic_score, main.semantic_score)` on dual-passage wins.
- **Trade-offs**: Fixing Markdown `<` truncation benefits notes containing unclosed `<` only after those notes are re-indexed; all Python ranking/lexical improvements take effect immediately on engine restart without rebuilding the index.
