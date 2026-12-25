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
const notices = [];
class Notice { constructor(message) { notices.push(message); } }
class MarkdownView {}
class TFile {}

const noteScan = require('./note-scan.cjs');
const localStorageMod = loadTs('src/core/local-storage.ts', {
    '../settings': { LOCAL_SETTING_KEYS: [], SYNCED_SETTING_KEYS: [] }
});
const radarExports = loadTs('src/core/radar.ts', {
    obsidian: { MarkdownView, Notice, TFile, debounce: fn => Object.assign(fn, { cancel() {} }) },
    '@codemirror/view': {},
    '../i18n/helpers': { t: (key, vars) => vars?.term ? `${key}:${vars.term}` : key },
    '../ui/radar-view': { RADAR_VIEW_TYPE: 'radar', RadarView },
    './local-storage': localStorageMod,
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
    './result-cache': loadTs('src/core/result-cache.ts'),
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
    const localMap = new Map();
    const savedScopes = [];
    const plugin = {
        settings: {
            debounceDelay: 400,
            topNResults: 4,
            rankingMode: 'balanced',
            customStopwords: '',
            suppressedChipTerms: '',
            autoTrigger: true
        },
        saveSettings: async scope => { savedScopes.push(scope); },
        notify: (_category, message) => notices.push(message),
        getExcludedPathsForQuery: () => [],
        getExclusionMatcher: () => ({ isExcluded: () => false }),
        vaultId: 'v',
        getConnectionStatus: () => 'connected',
        app: {
            loadLocalStorage: key => (localMap.has(key) ? JSON.parse(JSON.stringify(localMap.get(key))) : null),
            saveLocalStorage: (key, val) => { localMap.set(key, JSON.parse(JSON.stringify(val))); },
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

    const streamedSearches = [];
    let failNextStream = false;
    plugin.apiClient.lastHealthResponse = { hardware: { acceleration: 'none' } };
    plugin.apiClient.supportsRadarStream = () => true;
    plugin.apiClient.radarSearchStream = async (req, onRecall) => {
        streamedSearches.push(req);
        if (failNextStream) { failNextStream = false; return null; }
        onRecall({ context_id: req.context_id, related: [{ id: 'fast.md', path: 'fast.md', score: 0.7 }], discover: [] });
        return { context_id: req.context_id, related: [{ id: 'final.md', path: 'final.md', score: 0.9 }], discover: [] };
    };
    const jsonSearchCount = searchRequests.length;
    await radar.triggerActiveSearch('streamed query');
    assert.equal(streamedSearches.length, 1);
    assert.equal(searchRequests.length, jsonSearchCount, 'streaming performs one request instead of separate fast and reranked requests');
    assert.equal(view.lastRender.related[0].path, 'final.md');
    failNextStream = true;
    const fallbackRequestCount = searchRequests.length;
    await radar.triggerActiveSearch('stream fallback query');
    assert.equal(searchRequests.length, fallbackRequestCount + 1, 'failed streaming falls back to the regular search endpoint');
    assert.equal(view.lastRender.related[0].path, 'a.md');
    plugin.apiClient.supportsRadarStream = () => false;
    plugin.apiClient.lastHealthResponse = null;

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

    const longNoteText = Array.from({ length: 21 }, (_, index) => `segment-${index} ${'x'.repeat(220)}`).join('\n\n');
    radar.contextEngine.captureNoteSnapshot = () => ({
        contextId: 'note:long',
        context: { path: 'current.md', scope: 'note', text: longNoteText },
        cleanedText: longNoteText,
        isTooShort: false,
        transitionType: 'NEW_FILE',
        sourceKind: 'note'
    });
    const noteScanRequestCount = noteScanRequests.length;
    await radar.triggerNoteScan();
    const longScanRequests = noteScanRequests.slice(noteScanRequestCount);
    assert.deepEqual(Array.from(longScanRequests, req => req.parts.length), [20, 1]);
    assert.deepEqual(Array.from(longScanRequests.flatMap(req => req.parts)), longNoteText.split('\n\n'));
    assert.equal(view.lastRender.related[0].path, 'b.md');

    // 7. Focus chip dismissal feedback loop:
    //    1st click = session-only suppression + count=1 (no synced settings write);
    //    2nd click across notes = auto-promotes to synced suppressedChipTerms + clears count + shows notice;
    //    Shift+Click = immediate permanent promotion;
    //    Active search is never blocked by suppressedChipTerms.
    radar.excludeChipTerm('叫做');
    await new Promise(r => setTimeout(r, 10));
    assert.ok(searchRequests.at(-1).suppressed_display_terms.includes('叫做'));
    assert.equal(searchRequests.at(-1).custom_stopwords.includes('叫做'), false);
    assert.equal(plugin.settings.suppressedChipTerms, '');
    assert.equal(savedScopes.length, 0);
    assert.equal(localMap.get(localStorageMod.CHIP_DISMISS_COUNTS_STORAGE_KEY)['叫做'], 1);

    // Simulate file switch clearing sessionExcludedTerms, then dismiss '叫做' a 2nd time
    radar.onFileOpen({ path: 'other.md', extension: 'md' });
    radar.excludeChipTerm('叫做');
    await new Promise(r => setTimeout(r, 10));
    assert.equal(plugin.settings.suppressedChipTerms, '叫做');
    assert.deepEqual(savedScopes, ['synced']);
    assert.equal(localMap.get(localStorageMod.CHIP_DISMISS_COUNTS_STORAGE_KEY)['叫做'], undefined);
    assert.ok(notices.includes('CHIP_SUPPRESSED_PERMANENT_NOTICE:叫做'));
    assert.ok(searchRequests.at(-1).suppressed_display_terms.includes('叫做'));

    // Shift+Click promotes immediately on 1st dismissal
    radar.excludeChipTerm('意思', true);
    await new Promise(r => setTimeout(r, 10));
    assert.equal(plugin.settings.suppressedChipTerms, '叫做, 意思');
    assert.deepEqual(savedScopes, ['synced', 'synced']);
    assert.ok(notices.includes('CHIP_SUPPRESSED_PERMANENT_NOTICE:意思'));

    // Note-scan also forwards persisted suppressed_display_terms
    await radar.triggerNoteScan();
    assert.deepEqual(Array.from(noteScanRequests.at(-1).suppressed_display_terms), ['叫做', '意思']);

    // Active search is NOT blocked by Focus suppressedChipTerms
    radar.clearActiveSearch();
    await radar.triggerActiveSearch('叫做');
    assert.equal(searchRequests.at(-1).query_mode, 'search');
    assert.equal(searchRequests.at(-1).suppressed_display_terms, undefined);
    assert.equal(searchRequests.at(-1).custom_stopwords.includes('叫做'), false);

    // 8. When engine is disconnected, active search does NOT stack a redundant Search Failed box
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
