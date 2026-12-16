const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const ts = require('typescript');

const ROOT = path.resolve(__dirname, '..');

function loadLocaleKeys(relPath) {
    const source = fs.readFileSync(path.join(ROOT, relPath), 'utf8');
    const code = ts.transpileModule(source, {
        compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 }
    }).outputText;
    const exported = {};
    vm.runInNewContext(code, { exports: exported });
    const locale = Object.values(exported).find(v => v && typeof v === 'object');
    assert.ok(locale, `Expected locale object export in ${relPath}`);
    return new Set(Object.keys(locale));
}

function collectPythonFiles(dir) {
    const out = [];
    for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
        if (entry.name === 'tests' || entry.name === '.venv' || entry.name === '__pycache__') continue;
        const full = path.join(dir, entry.name);
        if (entry.isDirectory()) out.push(...collectPythonFiles(full));
        else if (entry.isFile() && entry.name.endsWith('.py')) out.push(full);
    }
    return out;
}

// 1. i18n locale key parity check (en.ts <-> zh-cn.ts)
const enKeys = loadLocaleKeys('src/i18n/locales/en.ts');
const zhKeys = loadLocaleKeys('src/i18n/locales/zh-cn.ts');
const missingInZh = [...enKeys].filter(k => !zhKeys.has(k));
const missingInEn = [...zhKeys].filter(k => !enKeys.has(k));
assert.deepEqual(missingInZh, [], `Keys in en.ts missing from zh-cn.ts: ${missingInZh.join(', ')}`);
assert.deepEqual(missingInEn, [], `Keys in zh-cn.ts missing from en.ts: ${missingInEn.join(', ')}`);

// 2. Runtime SEMANTIX_* env var documentation drift check (engine/ -> README.md)
const INTERNAL_ENV_VARS = new Set(['SEMANTIX_TESTING']);
const readme = fs.readFileSync(path.join(ROOT, 'README.md'), 'utf8');
const envVars = new Set();
for (const file of collectPythonFiles(path.join(ROOT, 'engine'))) {
    const text = fs.readFileSync(file, 'utf8');
    for (const match of text.matchAll(/\bSEMANTIX_[A-Z0-9_]+\b/g)) {
        if (!INTERNAL_ENV_VARS.has(match[0])) envVars.add(match[0]);
    }
}
const undocumented = [...envVars].sort().filter(name => !readme.includes(`\`${name}\``));
assert.deepEqual(
    undocumented,
    [],
    `Undocumented engine env vars missing from README.md: ${undocumented.join(', ')}`
);

console.log(`contracts: ${enKeys.size} i18n keys aligned and ${envVars.size} engine env vars documented in README.md`);
