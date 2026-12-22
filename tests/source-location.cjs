const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
const ts = require('typescript');
function load(file, modules = {}) {
    const exports = {};
    const source = fs.readFileSync(path.join(__dirname, '..', file), 'utf8');
    const code = ts.transpileModule(source, { compilerOptions: {
        module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020
    } }).outputText;
    vm.runInNewContext(code, { exports, require: name => modules[name] });
    return exports;
}
const markdown = load('src/utils/markdown.ts');
const { findSourceLines, findFocusedSourceLines, resolveFocusedPreview } = load('src/utils/source-location.ts', { './markdown': markdown });
const raw = '---\ntitle: sample\n---\n\n# Heading\n\n- **Docker** uses [[containers|containers]].\nSee [the guide](https://example.com).\n\nOther text.';
const found = findSourceLines(raw, 'Docker uses containers.\nSee the guide.');
assert.equal(found.start, 6);
assert.equal(found.end, 7);
assert.equal(findSourceLines('same passage\n\nsame passage', 'same passage'), null);
assert.equal(findSourceLines(raw, 'deleted content'), null);
assert.equal(findSourceLines(raw, 'title: sample'), null);

// Two-stage locator: even when `focus_text` repeats elsewhere in the note, `source_text` anchors uniquely first
const multiDoc = [
    '# Section 1',
    'Summary: performance improved.',
    '',
    '# Section 2',
    'Unique setup context for LanceDB optimization.',
    '',
    'Summary: performance improved.',
    '',
    'Follow-up action item.',
].join('\n');
const chunkAnchor = 'Unique setup context for LanceDB optimization.\n\nSummary: performance improved.';
const focusedLoc = findFocusedSourceLines(multiDoc, chunkAnchor, 'Summary: performance improved.');
assert.equal(focusedLoc.start, 6);
assert.equal(focusedLoc.end, 6);

// Compact list guard: resolveFocusedPreview stops at list item boundaries instead of pulling the whole list
const listDoc = [
    '# Ideas',
    '- First item about weekly schedule.',
    '- Second item about ONNX Runtime acceleration.',
    '- Third item about grocery shopping.',
].join('\n');
const preview = resolveFocusedPreview(
    listDoc,
    '- First item about weekly schedule.\n- Second item about ONNX Runtime acceleration.\n- Third item about grocery shopping.',
    '- Second item about ONNX Runtime acceleration.'
);
assert.ok(preview);
assert.equal(preview.heading, 'Ideas');
assert.equal(preview.focusText, '- Second item about ONNX Runtime acceleration.');
assert.equal(preview.beforeContext, '- First item about weekly schedule.');
assert.equal(preview.afterContext, '- Third item about grocery shopping.');

console.log('source mapping: multiline, formatting, frontmatter, duplicates, two-stage focus and list bounds passed');
