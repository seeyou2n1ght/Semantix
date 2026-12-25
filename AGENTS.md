# Semantix Agent Guide

Global invariants and routing for Semantix (local-first Obsidian semantic retrieval plugin + Python engine). Keep this file under 80 lines; load linked docs only when triggered.

## Core Invariants
- **Vault isolation**: Every stored, retrieved, or deleted record `MUST` scope by `vault_id`.
- **Index integrity**: Failed updates or dimension mismatches `MUST NOT` destroy the prior valid index.
- **Truthful state**: Never present loading, partial, degraded, or schema-mismatch states as healthy success. Drive sidebar, status bar, and Settings from the single `EnginePhase` source of truth.
- **Feedback & logging discipline**: Route all plugin notices through `NoticeCenter` (`plugin.notify`, never unbounded `timeout=0` or scattered raw `new Notice`); keep persistent state in persistent UI and transient events in bounded notices; keep `debugLogging` device-local (`LocalSettings`) and redact secrets in diagnostics.
- **No dead drift**: Prune replaced i18n keys (enforced by `tests/contracts.cjs`) and unreachable branches immediately; never let local concurrency tweaks shrink GPU/CPU native batch sizes or break length bucketing.
- **Safety boundaries**: Default branch is `master`. Never write to `engine/semantix_lance` during dev/tests or kill the user's running engine process. Preserve unrelated uncommitted changes.

## Verification (Single Source of Truth)
- Plugin & contracts: `npm run check` (lint, Obsidian typecheck, production build, all `tests/*.cjs` including i18n/env-var drift checks, and `check:release`)
- Python engine: `npm run engine:sync` then `npm run engine:test`

## Load On Demand
- Modifying `engine/` (models, LanceDB, ranking, lexical) -> read `engine/AGENTS.md`
- Changing HTTP routes, storage schema, or indexing/search contracts -> read `docs/ARCHITECTURE.md`
- Making a durable architectural trade-off -> read `docs/DECISION.md`
- Bumping versions, cutting a release, or handling Obsidian plugin review rules -> read `docs/RELEASE.md`
- Checking current unverified gaps or user operation -> read `docs/PROGRESS.md` or `README.md`

## Doc Sync Triggers
- Changed env vars, startup/install steps, model profiles, defaults, or product limits -> update `README.md` and `README.zh-CN.md`
- Changed HTTP routes, capabilities, or storage/data contracts -> update `docs/ARCHITECTURE.md`
- Made a durable design trade-off (or rejected a tempting alternative) -> append an ADR to `docs/DECISION.md`
- Changed current release status or open unverified gaps -> update `docs/PROGRESS.md`

## Completion
A task is complete only when the relevant verification command above passes with current output and zero warnings. Distinguish verified behavior from unverified runtime or UI paths.
