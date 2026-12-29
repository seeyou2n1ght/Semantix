# Releasing Semantix

## Prepare a version

Start from a clean working tree. The [version script](../version-bump.mjs) reads `package.json` and updates the plugin, lockfiles, engine version, smoke test and version markers in both readmes. Choose `patch`, `minor`, `major` or an explicit numeric version.

```powershell
npm run version -- patch
```

Review the changes, including installation instructions and [project status](PROGRESS.md). The script updates version markers only. Check the descriptions of any new defaults, limitations and migration steps separately.

## Verify locally

```powershell
npm run check
npm run engine:sync
npm run engine:test
```

Resolve failures and warnings before release. For model, chunking or ranking changes, run the [retrieval benchmarks](../benchmarks/README.md) with cached models. Record which devices were tested.

## Publish

After the reviewed changes are merged into `master` and the release is approved, push the release commit and an annotated numeric tag matching `manifest.json` exactly. The tag has no `v` prefix.

```powershell
$version = (Get-Content -Raw manifest.json | ConvertFrom-Json).version
git tag -a $version -m "Release $version"
git push origin master
git push origin $version
```

Check the [release workflow](../.github/workflows/release.yml) and confirm the release includes `main.js`, `manifest.json` and `styles.css`. Publish the tag only from the intended release commit. Pushing the tag starts publication.

## Review details

- Keep desktop support and the minimum Obsidian version aligned in the manifest and version map. Local settings use `app.loadLocalStorage` and `app.saveLocalStorage`, available from 1.8.7. Keep device settings and file signatures out of synced `data.json`.
- Build the plugin in the repository root. Keep generated bundles out of Git. The Python engine is installed separately.
- Remove redundant TypeScript assertions after narrowing. Keep `getSettingDefinitions()` on plugin settings tabs that build controls with `new Setting(...)`. Use one tooltip per control. Obsidian already uses `aria-label` for tooltips.
- Confirm the plugin passes the selected model profile when starting the engine. Automatic selection uses `gpu_m3` only on CUDA. Startup may preload cached rerankers. Fast mode must work without downloading a reranker.
