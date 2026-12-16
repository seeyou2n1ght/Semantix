# Semantix Release Runbook

Load this runbook only when bumping versions or cutting a GitHub Release.

## 1. Pre-Release Checks

1. Ensure the working tree is clean on `master` (or your release branch ready to merge into `master`).
2. Confirm `README.md`, `README.zh-CN.md`, and `docs/PROGRESS.md` match the release behavior.
3. Bump versions exclusively via the release script (`package.json` is SSOT):
   ```powershell
   npm run version -- patch   # or minor / major
   ```
   This updates `package.json`, `package-lock.json`, `manifest.json`, `versions.json`, `README.md` (``Version: `vX.Y.Z` ``), `README.zh-CN.md` (``当前版本：`vX.Y.Z` ``), `engine/pyproject.toml`, `engine/uv.lock`, `engine/main.py`, and `engine/tests/test_smoke.py`.

## 2. Verification Gate

Run both suites and confirm zero failures and zero warnings:

```powershell
npm run check
npm run engine:sync
npm run engine:test
```

## 3. Merge, Tag & Publish

1. Commit release changes and merge into `master`.
2. Push `master` to `origin`.
3. Create and push a **numeric tag without a `v` prefix** matching `manifest.json` (for example `0.14.0`):
   ```powershell
   git tag -a "0.14.0" -m "Release 0.14.0"
   git push origin "0.14.0"
   ```
4. Verify `.github/workflows/release.yml` succeeds and publishes `main.js`, `manifest.json`, and `styles.css`.

## 4. Obsidian Community Plugin Review Guidelines & Learned Pitfalls

Concrete rules and pitfalls encountered during Semantix releases and Obsidian Community Plugin automated review:

- **No redundant `as` type assertions**: Obsidian's review bot runs a newer `@typescript-eslint/no-unnecessary-type-assertion` than older local `typescript-eslint` versions and flags contextual assertions (`This assertion is unnecessary since the receiver accepts the original type of the expression`). For example, once `raw: unknown` is narrowed to `object`, pass `raw` directly to `Partial<T>` receivers instead of `raw as Partial<T>`.
- **Keep `eslint-plugin-obsidianmd` at 0 warnings**: Run `npm run lint` (`eslint src --max-warnings 0`) and keep `getSettingDefinitions()` implemented on `PluginSettingTab` when rendering imperative `new Setting(...)` controls.
- **No duplicate Obsidian tooltips**: Obsidian renders styled tooltips directly from `aria-label`. Never set both native `title` and `aria-label` on the same element, or two overlapping tooltips will appear.
- **Keep `data.json` sync-safe & align `minAppVersion`**: Never persist machine-specific paths, ports, tokens, hardware profiles, or high-churn index signatures in synced `data.json`. Use `app.loadLocalStorage` / `app.saveLocalStorage` (requires `minAppVersion >= "1.8.7"` in `manifest.json` and `versions.json`) and IndexedDB for local-only state.
- **Flat root build & numeric tag contract**: `esbuild` must emit ignored `main.js` and `styles.css` at the repo root (`isDesktopOnly: true`, valid `authorUrl`), and GitHub Release tags must match `manifest.json` strictly without a `v` prefix (`*.*.*`).
- **On-demand model downloads & strict CUDA profile gating**: Never unconditionally download missing rerankers at engine startup (preload only when locally cached; download on demand when `balanced` / `high_quality` requests reranking so `fast` mode stays reranker-free). Keep `auto` profile on `gpu_m3` only for CUDA and pass `SEMANTIX_MODEL_PROFILE` explicitly from `ServiceManager` so inherited shell env vars cannot leak across machines.
