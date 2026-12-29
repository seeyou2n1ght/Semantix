import { existsSync, readFileSync, writeFileSync } from "node:fs";
import assert from "node:assert/strict";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const rootDir = dirname(fileURLToPath(import.meta.url));
const paths = {
	package: join(rootDir, "package.json"),
	lock: join(rootDir, "package-lock.json"),
	manifest: join(rootDir, "manifest.json"),
	versions: join(rootDir, "versions.json"),
	readme: join(rootDir, "README.md"),
	readmeZh: join(rootDir, "README.zh-CN.md"),
	engineRecommendation: join(rootDir, "src/core/engine-version.ts"),
};
const recommendationPattern = /^(export const RECOMMENDED_ENGINE_VERSION = ')(\d+\.\d+\.\d+)(';)$/m;
const engineVersionFiles = [
	[join(rootDir, "engine/pyproject.toml"), /^(version = ")([^"]+)(")/m],
	[join(rootDir, "engine/uv.lock"), /^(name = "semantix-engine"\r?\nversion = ")([^"]+)(")/m],
	[join(rootDir, "engine/main.py"), /^(ENGINE_VERSION = ")([^"]+)(")/m],
	[join(rootDir, "engine/tests/test_smoke.py"), /^(    assert data\["engine_version"\] == ")([^"]+)(")/m],
];
const readJson = (path) => JSON.parse(readFileSync(path, "utf8"));
const writeJson = (path, value) => writeFileSync(path, `${JSON.stringify(value, null, "\t")}\n`);

function checkRelease() {
	const pkg = readJson(paths.package);
	const lock = readJson(paths.lock);
	const manifest = readJson(paths.manifest);
	const versions = readJson(paths.versions);
	const readme = readFileSync(paths.readme, "utf8");
	const readmeZh = readFileSync(paths.readmeZh, "utf8");
	const errors = [];
	const recommended = readFileSync(paths.engineRecommendation, "utf8").match(recommendationPattern)?.[2];
	if (!recommended || !Object.hasOwn(versions, recommended) || recommended.localeCompare(pkg.version, "en", { numeric: true }) > 0) {
		errors.push("Recommended engine version must be a known release at or below the product version");
	}

	for (const field of ["id", "name", "version", "minAppVersion", "description", "author"]) {
		if (typeof manifest[field] !== "string" || !manifest[field]) errors.push(`manifest.json has invalid ${field}`);
	}
	if (typeof manifest.isDesktopOnly !== "boolean") errors.push("manifest.json has invalid isDesktopOnly");
	if (!/^\d+\.\d+\.\d+$/.test(manifest.version)) errors.push("manifest.json version must be numeric x.y.z");
	if (manifest.version !== pkg.version) errors.push("manifest.json and package.json versions differ");
	if (lock.version !== pkg.version || lock.packages?.[""]?.version !== pkg.version) errors.push("package-lock.json version differs");
	if (versions[pkg.version] !== manifest.minAppVersion) errors.push("versions.json is missing the current compatibility entry");
	if (!readme.includes(`Version: \`v${pkg.version}\``)) errors.push("README.md current version differs");
	if (!readmeZh.includes(`当前版本：\`v${pkg.version}\``)) errors.push("README.zh-CN.md current version differs");
	for (const [path, pattern] of engineVersionFiles) {
		if (readFileSync(path, "utf8").match(pattern)?.[2] !== pkg.version) errors.push(`${path} version differs`);
	}
	for (const asset of ["main.js", "styles.css"]) {
		if (!existsSync(join(rootDir, asset))) errors.push(`missing ${asset}`);
	}
	if (errors.length) throw new Error(errors.join("\n"));
	console.log(`Release contract valid for ${pkg.version}.`);
}

function nextVersion(current, action) {
	if (/^\d+\.\d+\.\d+$/.test(action)) return action;
	const parts = current.split(".").map(Number);
	if (parts.length !== 3 || parts.some(Number.isNaN)) throw new Error(`Invalid current version: ${current}`);
	if (action === "major") return `${parts[0] + 1}.0.0`;
	if (action === "minor") return `${parts[0]}.${parts[1] + 1}.0`;
	return `${parts[0]}.${parts[1]}.${parts[2] + 1}`;
}

const action = process.argv[2];
if (action === "--check") {
	checkRelease();
	process.exit(0);
}
if (action === "--self-test") {
	assert.equal(nextVersion("1.2.3", "patch"), "1.2.4");
	assert.equal(nextVersion("1.2.3", "minor"), "1.3.0");
	assert.equal(nextVersion("1.2.3", "major"), "2.0.0");
	assert.equal(nextVersion("1.2.3", "4.5.6"), "4.5.6");
	console.log("Version bump self-test passed.");
	process.exit(0);
}

const pkg = readJson(paths.package);
const updateEngine = process.argv[3] === "--engine";
if (!/^(patch|minor|major|\d+\.\d+\.\d+)$/.test(action ?? "") || process.argv.length !== (updateEngine ? 4 : 3)) {
	throw new Error("Usage: npm run version -- patch|minor|major|x.y.z [--engine]");
}

const targetVersion = nextVersion(pkg.version, action);
const recommendation = readFileSync(paths.engineRecommendation, "utf8");
const previous = recommendation.match(recommendationPattern)?.[2];
if (!previous) throw new Error("Recommended engine version marker not found");

const lock = readJson(paths.lock);
const manifest = readJson(paths.manifest);
const versions = readJson(paths.versions);
const readme = readFileSync(paths.readme, "utf8");
const readmeZh = readFileSync(paths.readmeZh, "utf8");
const readmeEnPattern = /(Version: `v)(\d+\.\d+\.\d+)(`)/;
const readmeZhPattern = /(当前版本：`v)(\d+\.\d+\.\d+)(`)/;
if (!readmeEnPattern.test(readme)) throw new Error("README.md current version marker not found");
if (!readmeZhPattern.test(readmeZh)) throw new Error("README.zh-CN.md current version marker not found");
const engineContents = engineVersionFiles.map(([path, pattern]) => {
	const content = readFileSync(path, "utf8");
	if (content.match(pattern)?.[2] !== pkg.version) throw new Error(`${path} version differs from ${pkg.version}`);
	return [path, pattern, content];
});

pkg.version = targetVersion;
lock.version = targetVersion;
lock.packages[""].version = targetVersion;
manifest.version = targetVersion;
versions[targetVersion] = manifest.minAppVersion;

writeJson(paths.package, pkg);
writeJson(paths.lock, lock);
writeJson(paths.manifest, manifest);
writeJson(paths.versions, versions);
writeFileSync(paths.readme, readme.replace(readmeEnPattern, (_match, prefix, _old, suffix) => `${prefix}${targetVersion}${suffix}`));
writeFileSync(paths.readmeZh, readmeZh.replace(readmeZhPattern, (_match, prefix, _old, suffix) => `${prefix}${targetVersion}${suffix}`));
for (const [path, pattern, content] of engineContents) {
	writeFileSync(path, content.replace(pattern, (_match, prefix, _old, suffix) => `${prefix}${targetVersion}${suffix}`));
}
if (updateEngine) {
	writeFileSync(paths.engineRecommendation, recommendation.replace(recommendationPattern,
		(_match, prefix, _old, suffix) => prefix + targetVersion + suffix));
}
console.log(`Updated release version to ${targetVersion}. Recommended engine: ${updateEngine ? targetVersion : previous}.`);
