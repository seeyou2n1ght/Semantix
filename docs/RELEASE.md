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
