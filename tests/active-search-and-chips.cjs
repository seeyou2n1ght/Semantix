const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const ts = require('typescript');

function loadTs(file, modules = {}, globals = {}) {
    const source = fs.readFileSync(path.join(__dirname, '..', file), 'utf8');
    const code = ts.transpileModule(source, {
        compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 }
    }).outputText;
    const exported = {};
    vm.runInNewContext(code, { exports: exported, require: name => modules[name] || {}, console, ...globals });
    return exported;
}

class RadarView {
    searchInput = '';
    lastRender = null;
    resets = 0;
    searchErrors = 0;
    bannerRefreshes = 0;
    showLoading() {}
    clearLoading() {}
    resetForContext() { this.resets++; }
    showSearchError() { this.searchErrors++; }
    refreshStateBanner() { this.bannerRefreshes++; }
    updateNoteScanProgress() {}
    setSearchInputValue(val) { this.searchInput = val; }
    renderRadarResults(related, discover, _p, _h, _q, _w, _partial, _kind, queryMode, queryTerms) {
        this.lastRender = { related, discover, queryMode, queryTerms };
    }
    showScanCancelled() {}
}
class MarkdownView {}
class TFile {}

const noteScan = require('./note-scan.cjs');
const radarExports = loadTs('src/core/radar.ts', {
    obsidian: { MarkdownView, TFile, debounce: fn => Object.assign(fn, { cancel() {} }) },
    '@codemirror/view': {},
    '../ui/radar-view': { RADAR_VIEW_TYPE: 'radar', RadarView },
    './context': {
        ContextEngine: class {
            reset() {}
            captureFocusSnapshot() {
                return {
                    contextId: 'focus:1',
                    context: { path: 'current.md', scope: 'focus', text: 'focus paragraph text' },
                    cleanedText: 'focus paragraph text',
                    isTooShort: false,
                    transitionType: 'NEW_FILE',
                    sourceKind: 'paragraph'
                };
            }
            captureNoteSnapshot() {
                return {
                    contextId: 'note:1',
                    context: { path: 'current.md', scope: 'note', text: 'a'.repeat(2500) },
                    cleanedText: `${'Alpha beta gamma delta. '.repeat(60)}\n\n${'Epsilon zeta eta theta. '.repeat(60)}`,
                    isTooShort: false,
                    transitionType: 'NEW_FILE',
                    sourceKind: 'note'
                };
            }
        }
    },
    './query-gate': {
        QueryChangeGate: class {
            reset() {}
            evaluate() { return { shouldTrigger: true }; }
        }
    },
    './result-stabilizer': {
        ResultStabilizer: class {
            resetAll() {}
            stabilize(related, discover) { return { related, discover }; }
        }
    },
    './note-scan': noteScan
}, {
    window: { setTimeout: () => 1, clearTimeout() {} }
});

(async () => {
    const view = new RadarView();
    const markdownView = Object.assign(new MarkdownView(), { file: { path: 'current.md', basename: 'current', extension: 'md' } });
    const searchRequests = [];
    const noteScanRequests = [];
    const plugin = {
        settings: { debounceDelay: 400, topNResults: 4, rankingMode: 'balanced', customStopwords: '', autoTrigger: true },
        getExcludedPathsForQuery: () => [],
        getExclusionMatcher: () => ({ isExcluded: () => false }),
        vaultId: 'v',
        getConnectionStatus: () => 'connected',
        app: {
            vault: { getAbstractFileByPath: () => new TFile() },
            workspace: {
                getActiveViewOfType: () => markdownView,
                getActiveFile: () => markdownView.file,
                getLeavesOfType: type => type === 'markdown' ? [{ view: markdownView }] : [{ view }]
            }
        },
        apiClient: {
            supportsNoteScanBatch: () => true,
            radarSearch: async req => {
                searchRequests.push(req);
                return {
                    context_id: req.context_id,
                    related: [{ id: 'a.md', path: 'a.md', title: 'A', snippet: 'hit', score: 0.9, labels: [] }],
                    discover: [],
                    query_terms: ['Rust', '内存安全']
                };
            },
            noteScan: async req => {
                noteScanRequests.push(req);
                return {
                    context_id: req.context_id,
                    related: [{ id: 'b.md', path: 'b.md', title: 'B', snippet: 'hit', score: 0.85, labels: [] }],
                    discover: [],
                    query_terms: ['Alpha']
                };
            }
        }
    };

    const radar = new radarExports.RadarEngine(plugin);

    // 1. Active search sends query_mode='search' & top_k_discover=0 and returns query_terms
    await radar.triggerActiveSearch('Rust 内存安全');
    assert.equal(radar.isInActiveSearch(), true);
    assert.equal(searchRequests.at(-1).query_mode, 'search');
    assert.equal(searchRequests.at(-1).top_k_discover, 0);
    assert.equal(view.lastRender.queryMode, 'search');
    assert.deepEqual(Array.from(view.lastRender.queryTerms), ['Rust', '内存安全']);

    // 2. File open & cursor activity do NOT overwrite active search results
    const countBefore = searchRequests.length;
    radar.onFileOpen({ path: 'other.md', extension: 'md' });
    radar.onCursorActivity();
    assert.equal(searchRequests.length, countBefore);
    assert.equal(radar.isInActiveSearch(), true);

    // 3. Excluding a chip term appends to custom_stopwords and re-queries
    radar.excludeChipTerm('内存安全');
    await new Promise(r => setTimeout(r, 10));
    assert.ok(searchRequests.at(-1).custom_stopwords.includes('内存安全'));

    // 4. Focusing a chip term switches active search query to that term
    radar.focusChipTerm('Rust');
    await new Promise(r => setTimeout(r, 10));
    assert.equal(view.searchInput, 'Rust');
    assert.equal(searchRequests.at(-1).context.text, 'Rust');

    // 5. Clearing active search returns to Focus mode
    radar.clearActiveSearch();
    await new Promise(r => setTimeout(r, 10));
    assert.equal(radar.isInActiveSearch(), false);
    assert.equal(view.searchInput, '');
    assert.equal(searchRequests.at(-1).query_mode, 'focus');

    // 6. Batch note-scan uses apiClient.noteScan when supported
    await radar.triggerNoteScan();
    assert.equal(noteScanRequests.length, 1);
    assert.ok(noteScanRequests[0].parts.length > 1);
    assert.equal(view.lastRender.related[0].path, 'b.md');

    // 7. When engine is disconnected, active search does NOT stack a redundant Search Failed box
    plugin.getConnectionStatus = () => 'disconnected';
    const errorsBefore = view.searchErrors;
    const bannersBefore = view.bannerRefreshes;
    await radar.triggerActiveSearch('offline query');
    assert.equal(view.searchErrors, errorsBefore, 'disconnected active search must not show redundant search-failed card');
    assert.equal(view.bannerRefreshes, bannersBefore + 1, 'disconnected active search refreshes disconnected banner');

    console.log('active search, context chips and batch note-scan passed');
})().catch(error => {
    console.error(error);
    process.exitCode = 1;
});
