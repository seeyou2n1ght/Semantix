# Releasing Semantix

## Prepare a version

The plugin and Python engine share one release number. Users install them separately. The plugin recommends an update only when the running engine is older than [`RECOMMENDED_ENGINE_VERSION`](../src/core/engine-version.ts). The reminder does not block use.

### Choose the engine recommendation

Start from a clean working tree. Review the changes since the previous release and run **one** command from the repository root. Replace `patch` with `minor`, `major` or an explicit `x.y.z` as needed.

| Changes in this release | Command | Recommended engine |
| --- | --- | --- |
| Plugin UI or behavior only, docs, tests or version metadata | `npm run version -- patch` | Keep the previous recommendation |
| Engine improvements or fixes users should install, including releases that also change the plugin | `npm run version -- patch --engine` | Advance to the new product version |

For example, if `0.19.3` improved retrieval and `0.19.4` only changed the sidebar, the `0.19.4` plugin still recommends updating engines older than `0.19.3`. An engine running `0.19.3` gets no reminder.

### Review the version changes

- Check the `Recommended engine` value printed by the [version script](../version-bump.mjs) against the table above. The script relies on the maintainer to choose `--engine`. Both commands update the plugin and engine version markers, lockfiles, smoke test and both readmes.
- Review installation instructions, defaults, migration steps and [project status](PROGRESS.md) separately. For an engine update, explain what users gain and how to update and restart the engine in the release notes.

## Verify locally

```powershell
npm run check
npm run engine:sync
npm run engine:test
```

`npm run check` includes `check:release`. It verifies that the recommended engine version appears in `versions.json` and does not exceed the product version. It cannot detect a missed `--engine` flag.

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
