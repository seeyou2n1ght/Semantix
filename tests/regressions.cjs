const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const ts = require('typescript');

function loadTs(file, modules = {}, globals = {}) {
    const source = fs.readFileSync(path.join(__dirname, '..', file), 'utf8');
    const code = ts.transpileModule(source, {
        compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020, esModuleInterop: true }
    }).outputText;
    const exported = {};
    vm.runInNewContext(code, {
        exports: exported,
        require: (name) => modules[name] || {},
        console,
        ...globals
    });
    return exported;
}

class MockEl {
    constructor(options = {}) {
        this.attributes = { ...options.attr };
        this.text = options.text || '';
        this.cls = options.cls || '';
        this.children = [];
        this.listeners = {};
        this.style = { setProperty() {} };
    }
    createDiv(options) { return this.createEl('div', options); }
    createSpan(options) { return this.add(new MockEl(options)); }
    createEl(tag, options) { return this.add(Object.assign(new MockEl(options), { tag })); }
    add(child) { this.children.push(child); return child; }
    setAttribute(k, v) { this.attributes[k] = v; }
    setText(v) { this.text = v; }
    addEventListener(k, fn) { this.listeners[k] = fn; }
    empty() { this.children = []; }
    addClass(cls) { if (!this.cls.includes(cls)) this.cls = `${this.cls} ${cls}`.trim(); }
    removeClass(cls) { this.cls = this.cls.split(/\s+/).filter(c => c !== cls).join(' '); }
    hasClass(cls) { return this.cls.split(/\s+/).includes(cls); }
    querySelector(tag) {
        for (const child of this.children) {
            const hit = child.tag === tag ? child : child.querySelector(tag);
            if (hit) return hit;
        }
        return null;
    }
    find(cls) {
        if (this.cls === cls || this.cls.split(/\s+/).includes(cls)) return this;
        for (const c of this.children) {
            const hit = c.find(cls);
            if (hit) return hit;
        }
        return null;
    }
}

(async () => {
    // 1. loadSettings migrates localhost -> 127.0.0.1 ONLY in local mode and preserves signatureSnapshots.
    {
        const timers = new Map(); let tid = 0;
        const fakeWindow = {
            setTimeout(fn) { timers.set(++tid, fn); return tid; },
            clearTimeout(id) { timers.delete(id); },
            requestIdleCallback(fn) { fn(); }
        };
        const notices = [];
        class TFile { constructor(p) { this.path = p; this.extension = 'md'; this.stat = { mtime: 10, size: 100 }; } }
        const obsidian = { Plugin: class {}, Modal: class {}, TFile, TFolder: class {}, Notice: class { constructor(m) { notices.push(m); } }, Platform: { isDesktop: true } };
        const exclusion = loadTs('src/core/exclusion.ts', { picomatch: require('picomatch') }, { window: fakeWindow });
        const batch = loadTs('src/core/index-batch.ts', { '../utils/markdown': loadTs('src/utils/markdown.ts') }, { window: fakeWindow });
        const localDefaults = { backendMode: 'local', backendUrl: 'http://127.0.0.1:8000', apiToken: '', autoStartServer: false, pythonPath: 'uv', backendPath: '', modelProfile: 'auto' };
        const syncedDefaults = { rankingMode: 'balanced', topNResults: 4, debounceDelay: 400, autoTrigger: true, mmrLambda: 0.65, exclusionRules: '', syncBatchInterval: 60, dbRetentionDays: 7, customStopwords: '' };
        const defaults = { ...localDefaults, ...syncedDefaults };
        const settingsStub = {
            DEFAULT_SETTINGS: defaults,
            DEFAULT_LOCAL_SETTINGS: localDefaults,
            DEFAULT_SYNCED_SETTINGS: syncedDefaults,
            LOCAL_SETTING_KEYS: Object.keys(localDefaults),
            SYNCED_SETTING_KEYS: Object.keys(syncedDefaults)
        };
        const localStorageMod = loadTs('src/core/local-storage.ts', { '../settings': settingsStub }, { window: fakeWindow });
        const SemantixPlugin = loadTs('src/main.ts', {
            obsidian,
            './settings': settingsStub,
            './core/index-batch': batch,
            './core/exclusion': exclusion,
            './core/local-storage': localStorageMod,
            './utils/node-adapter': { getElectronNodeModule: () => null },
            './i18n/helpers': { t: (k, vars) => (vars ? `${k}:${JSON.stringify(vars)}` : k) },
            './ui/radar-view': { RadarView: class {}, RADAR_VIEW_TYPE: 'radar' }
        }, { window: fakeWindow }).default;

        const pluginLocal = new SemantixPlugin();
        pluginLocal.vaultId = 'vaultA';
        pluginLocal.loadData = async () => ({
            backendMode: 'local',
            backendUrl: 'http://localhost:8000',
            indexSignatures: {
                'local\0http://localhost:8000\0vaultA': { 'note.md': { mtime: 42, size: 99 } }
            }
        });
        pluginLocal.saveData = async () => {};
        await pluginLocal.loadSettings();
        assert.equal(pluginLocal.settings.backendUrl, 'http://127.0.0.1:8000');
        assert.equal(pluginLocal.fileSignatures['note.md'].mtime, 42, 'signature snapshot must survive localhost->127.0.0.1 migration');

        const pluginRemote = new SemantixPlugin();
        pluginRemote.vaultId = 'vaultA';
        pluginRemote.loadData = async () => ({
            backendMode: 'remote',
            backendUrl: 'http://localhost:8000',
            indexSignatures: {
                'remote\0http://localhost:8000\0vaultA': { 'note.md': { mtime: 42, size: 99 } }
            }
        });
        pluginRemote.saveData = async () => {};
        await pluginRemote.loadSettings();
        assert.equal(pluginRemote.settings.backendUrl, 'http://localhost:8000', 'remote mode backendUrl must not be rewritten');

        // 1b. startFullIndexing blocks silent rebuild when requires_rebuild is true unless allowSchemaRecreate=true.
        const pluginGuard = new SemantixPlugin();
        pluginGuard.settings = { ...defaults };
        pluginGuard.vaultId = 'vaultA';
        pluginGuard.app = {
            vault: { getMarkdownFiles: () => [new TFile('a.md')], cachedRead: async () => 'hello world' },
            workspace: { getLeavesOfType: () => [] }
        };
        pluginGuard.getFileContext = () => ({ tags: [], links: [] });
        pluginGuard.updateIndexingProgress = () => {};
        pluginGuard.clearIndexingProgress = () => {};
        pluginGuard.checkConnection = async () => {};
        pluginGuard.syncManager = {
            pause() {}, resume() {}, setConnectionReady() {}, isExcludedPath: () => false,
            clearQueue() {}, hasActiveWrite: () => false, waitForCurrentWrite: async () => {},
            dropNewlyExcludedUpdates() {}, dropWorkBefore() {}, getCurrentRevision: () => 0
        };
        let recreated = 0;
        let indexedBatches = 0;
        const apiMock = {
            lastHealthResponse: { requires_rebuild: true, capabilities: ['schema_recreate'] },
            checkHealth: async () => true,
            getIndexedPaths: async () => [],
            supportsSchemaRecreate: () => true,
            recreateSchema: async () => { recreated++; apiMock.lastHealthResponse.requires_rebuild = false; return true; },
            clearIndex: async () => true,
            indexBatch: async () => { indexedBatches++; return { status: 'success' }; },
            rebuildFtsIndex: async () => true
        };
        pluginGuard.apiClient = apiMock;
        pluginGuard.saveData = async () => {};
        pluginGuard.selectSignatureSnapshot();

        notices.length = 0;
        await pluginGuard.startFullIndexing();
        assert.equal(recreated, 0, 'ordinary Rebuild Index must NOT silently recreate incompatible schema');
        assert.equal(indexedBatches, 0);
        assert.ok(notices.some(n => n.includes('REBUILD_SCHEMA_WARNING')));

        await pluginGuard.startFullIndexing({ allowSchemaRecreate: true });
        assert.equal(recreated, 1, 'authorized allowSchemaRecreate must call recreateSchema');
        assert.equal(indexedBatches, 1);
    }

    // 2. ApiClient requestJson times out cleanly when requestUrl hangs forever.
    {
        const timeouts = [];
        const cleared = [];
        let idCounter = 0;
        const fakeWindow = {
            setTimeout(fn, ms) { const id = ++idCounter; timeouts.push({ id, fn, ms }); return id; },
            clearTimeout(id) { cleared.push(id); }
        };
        const { ApiClient } = loadTs('src/api/client.ts', {
            obsidian: { requestUrl: () => new Promise(() => {}) }
        }, { window: fakeWindow });

        const client = new ApiClient({ backendUrl: 'http://127.0.0.1:8000', apiToken: '' });
        const pending = client.noteScan({ context_id: 'ctx1', vault_id: 'v', parts: ['a'] });
        assert.equal(timeouts.length, 1);
        assert.equal(timeouts[0].ms, 30000);
        timeouts[0].fn();
        const res = await pending;
        assert.equal(res, null);
        assert.ok(cleared.includes(timeouts[0].id));
    }

    // 3. RadarEngine: cancelSearch detaches requestInFlight, and typing (docChanged+selectionSet) does NOT trigger cursor timer.
    {
        const timers = new Map(); let tid = 0;
        const fakeWindow = {
            setTimeout(fn, ms) { const id = ++tid; timers.set(id, { fn, ms }); return id; },
            clearTimeout(id) { timers.delete(id); }
        };
        let capturedListener = null;
        const contextMod = loadTs('src/core/context.ts', { obsidian: { Editor: class {}, MarkdownView: class {} } }, { window: fakeWindow });
        const queryGateMod = loadTs('src/core/query-gate.ts', {}, { window: fakeWindow });
        const resultCacheMod = loadTs('src/core/result-cache.ts', {}, { window: fakeWindow });
        const stabilizerMod = loadTs('src/core/result-stabilizer.ts', {}, { window: fakeWindow });
        const noteScanMod = loadTs('src/core/note-scan.ts', { '../utils/markdown': loadTs('src/utils/markdown.ts') }, { window: fakeWindow });
        let capturedPluginClass = null;
        const { RadarEngine } = loadTs('src/core/radar.ts', {
            obsidian: { MarkdownView: class {}, TFile: class {}, Notice: class {}, Editor: class {}, debounce: (fn) => fn },
            './context': contextMod,
            './query-gate': queryGateMod,
            './result-cache': resultCacheMod,
            './result-stabilizer': stabilizerMod,
            './note-scan': noteScanMod,
            '../ui/radar-view': { RADAR_VIEW_TYPE: 'radar', RadarView: class {} },
            '@codemirror/view': { ViewPlugin: { fromClass: (cls) => { capturedPluginClass = cls; return cls; } } },
            '../i18n/helpers': { t: k => k }
        }, { window: fakeWindow });

        let searchCalls = 0;
        let resolveFirstSearch;
        const mockView = {
            setLoading() {}, renderResults() {}, renderFailure() {}, renderEmptyContext() {},
            setContextSource() {}, markStaleForFileSwitch() {}, setScanning() {}, clearResults() {},
            clearActiveSearchInput() {}, showActiveSearchError() {}, showScanCancelled() {},
            showError() {}, resetForContext() {}, setSearchInputValue() {}
        };
        const plugin = {
            settings: { autoTrigger: true, debounceMs: 400, topK: 4, rankingMode: 'balanced', mmrLambda: 0.65, enableAdaptiveFiltering: true, customStopwords: '' },
            vaultId: 'v',
            app: { workspace: { getActiveViewOfType: () => null, getActiveFile: () => null, getLeavesOfType: () => [{ view: mockView }] }, vault: { cachedRead: async () => '' } },
            getFileContext: () => ({ tags: [], links: [] }),
            getExcludedPathsForQuery: () => [],
            getExclusionMatcher: () => ({ isExcluded: () => false }),
            forEachRadarView: (cb) => cb(mockView),
            isConnected: () => true,
            getConnectionStatus: () => 'connected',
            apiClient: {
                radarSearch: (req) => {
                    searchCalls++;
                    if (searchCalls === 1) return new Promise(r => { resolveFirstSearch = r; });
                    return Promise.resolve({ context_id: req.context_id, related: [], discover: [], query_terms: [] });
                }
            }
        };

        const engine = new RadarEngine(plugin);
        // 3a. cancelSearch detaches requestInFlight so a new query runs immediately.
        const slow = engine.triggerActiveSearch('first slow query');
        assert.equal(searchCalls, 1);
        engine.cancelSearch();
        const fast = engine.triggerActiveSearch('second fast query');
        assert.equal(searchCalls, 2, 'second search must not wait for cancelled slow search');
        resolveFirstSearch({ context_id: 'old', related: [], discover: [], query_terms: [] });
        await Promise.all([slow, fast]);

        // 3b. Cursor activity extension ignores typing updates (docChanged: true, selectionSet: true).
        engine.activeSearchQuery = '';
        plugin.app.workspace.getActiveViewOfType = () => ({ file: { path: 'a.md', basename: 'a' } });
        engine.getCursorActivityExtension();
        assert.ok(typeof capturedPluginClass === 'function');
        const cmPlugin = new capturedPluginClass();
        cmPlugin.update({ docChanged: true, selectionSet: true });
        assert.equal(timers.size, 0, 'typing update must not schedule cursor timer');
        cmPlugin.update({ docChanged: false, selectionSet: true });
        assert.equal(timers.size, 1, 'pure cursor move must schedule cursor timer');
    }

    // 4. RadarView: handleInsertLink falls back to open Markdown leaf & shows Notice when none; requires_rebuild shows warning banner.
    {
        const notices = [];
        class TFile { constructor(p) { this.path = p; } }
        class MarkdownView { constructor(editor, file) { this.editor = editor; this.file = file; } }
        const en = loadTs('src/i18n/locales/en.ts').default;
        const { RadarView } = loadTs('src/ui/radar-view.ts', {
            obsidian: { ItemView: class {}, MarkdownView, TFile, Platform: { isDesktop: true }, Notice: class { constructor(m) { notices.push(m); } }, Keymap: { isModifier: () => false }, setIcon: () => {} },
            '../i18n/helpers': { t: k => en[k] || k }
        });

        const view = Object.create(RadarView.prototype);
        const inserted = [];
        const fakeEditor = { getCursor: () => ({ line: 0, ch: 0 }), setCursor() {}, focus() {}, replaceRange: (text) => inserted.push(text) };
        const activeFile = new TFile('current.md');
        const targetFile = new TFile('Folder/Target.md');
        const mdView = new MarkdownView(fakeEditor, activeFile);

        view.plugin = {
            notify: (_category, message) => notices.push(message),
            app: {
                workspace: {
                    getActiveViewOfType: () => null, // sidebar has focus!
                    getActiveFile: () => activeFile,
                    getLeavesOfType: (type) => (type === 'markdown' ? [{ view: mdView }] : [])
                },
                vault: { getAbstractFileByPath: (p) => (p === targetFile.path ? targetFile : null) },
                fileManager: { generateMarkdownLink: (f) => `[[${f.path}]]` }
            }
        };

        view.handleInsertLink({ path: 'Folder/Target.md', title: 'Target' });
        assert.deepEqual(inserted, ['[[Folder/Target.md]]'], 'must insert into open Markdown leaf even when sidebar has focus');

        // When no Markdown leaf exists at all, show Notice instead of silently doing nothing.
        view.plugin.app.workspace.getActiveFile = () => null;
        view.plugin.app.workspace.getLeavesOfType = () => [];
        notices.length = 0;
        view.handleInsertLink({ path: 'Folder/Target.md', title: 'Target' });
        assert.equal(notices.length, 1);
        assert.equal(notices[0], en.CARD_INSERT_LINK_NO_EDITOR);

        // Status & warning banner for requires_rebuild.
        const addedClasses = new Set();
        view.indicatorEl = { className: '', classList: { add: (c) => addedClasses.add(c) } };
        view.statusTextEl = new MockEl();
        view.stateBannerEl = new MockEl();
        view.scanNoteBtn = new MockEl();
        view.plugin.apiClient = { lastHealthResponse: { requires_rebuild: true, schema_incompatible_reason: 'dim mismatch' } };
        view.plugin.getIndexedDocCount = () => 10;
        view.plugin.settings = { backendMode: 'local', backendPath: '' };
        view.updateStatus('connected');
        assert.equal(view.statusTextEl.text, en.STATUS_REBUILD_NEEDED);
        assert.ok(addedClasses.has('status-warning'));
        assert.ok(view.stateBannerEl.find('mod-cta'), 'must render Open Settings CTA in banner');

        // showInsufficientContext must hide stale cards & chips instead of showing contradictory results.
        view.clearLoading = () => {};
        view.updateContextBreadcrumb = () => {};
        view.searchErrorEl = new MockEl();
        view.chipsContainerEl = new MockEl();
        view.contentAreaEl = new MockEl();
        view.relatedContainerEl = new MockEl();
        view.discoverContainerEl = new MockEl();
        view.searchInfoEl = new MockEl({ cls: 'is-hidden' });
        view.showInsufficientContext('2026-12-22.md', undefined, '', 'line');
        assert.ok(view.contentAreaEl.hasClass('is-hidden'), 'stale cards container must hide on insufficient context');
        assert.ok(view.chipsContainerEl.hasClass('is-hidden'), 'stale chips must hide on insufficient context');
        assert.equal(view.searchInfoEl.text, en.CONTEXT_TOO_SHORT);
        assert.ok(!view.searchInfoEl.hasClass('is-hidden'));
    }

    // 5. cleanMarkdown must never truncate on unclosed `<`, must strip %% comments, and preserve code blocks.
    {
        const { cleanMarkdown } = loadTs('src/utils/markdown.ts');
        const noteWithLessThan = [
            '---',
            'noteType: daily',
            '---',
            '腰高比指标比 BMI 指标更准确，理想应该 < 0.5',
            '',
            '回去看到楼下菜地的舅舅，上前聊了几句。',
            '',
            '<div>可见HTML文字</div> <br/> 普通文本 a <= b 且 c <> d',
            '',
            '%% 单行注释不应该入库 %%',
            '%%',
            '多行注释也不应该入库',
            '%%',
            '```sql',
            'SELECT * FROM orders WHERE price < 100 AND note != "%% keep %%";',
            '```',
            '末尾段落必须保留。'
        ].join('\n');

        const cleaned = cleanMarkdown(noteWithLessThan);
        assert.ok(cleaned.includes('理想应该 < 0.5'), 'comparison operator `< 0.5` must be preserved');
        assert.ok(cleaned.includes('楼下菜地的舅舅'), 'paragraphs after unclosed `<` must not be truncated');
        assert.ok(cleaned.includes('可见HTML文字') && !cleaned.includes('<div>') && !cleaned.includes('<br/>'), 'well-formed HTML tags must be stripped');
        assert.ok(cleaned.includes('a <= b 且 c <> d'), 'math/SQL comparison operators must survive');
        assert.ok(!cleaned.includes('单行注释') && !cleaned.includes('多行注释'), 'Obsidian %% comments outside code blocks must be stripped');
        assert.ok(cleaned.includes('WHERE price < 100 AND note != "%% keep %%"'), 'fenced code block content must stay intact');
        assert.ok(cleaned.includes('末尾段落必须保留。'), 'tail paragraph must survive');
    }

    // 6. The running engine can lag a plugin-only release without needing an update.
    {
        const versions = loadTs('src/core/engine-version.ts');
        const recommended = versions.RECOMMENDED_ENGINE_VERSION;
        const old = '0.9.9';
        for (const version of [undefined, '', 'dev', '0.1', '0.1.x', '0.1.0-beta', recommended, '999.0.0']) {
            assert.equal(versions.isEngineOutdated(version), false, String(version));
        }
        assert.equal(versions.isEngineOutdated(old), true);

        const { HealthStatus } = loadTs('src/api/client.ts');
        const i18n = loadTs('src/i18n/helpers.ts', {
            obsidian: { moment: { locale: () => 'zh-cn' } },
            './locales/en': loadTs('src/i18n/locales/en.ts'),
            './locales/zh-cn': loadTs('src/i18n/locales/zh-cn.ts')
        });
        const modules = {
            obsidian: { Plugin: class {}, PluginSettingTab: class {}, Platform: { isDesktop: true },
                ButtonComponent: class { setButtonText() { return this; } setDisabled() { return this; } setCta() {} onClick() {} } },
            './api/client': { HealthStatus }, './core/engine-version': versions,
            './i18n/helpers': i18n
        };
        const Plugin = loadTs('src/main.ts', modules).default;
        const { SemantixSettingTab } = loadTs('src/settings.ts', modules);
        const plugin = new Plugin();
        const notices = [];
        plugin.manifest = { version: '999.0.0' };
        plugin.settings = { backendMode: 'remote' };
        plugin.app = { workspace: { getLeavesOfType: () => [] } };
        plugin.serviceManager = { onHealthyStable() {}, getLastStatus() { return ''; }, isActivating: () => false, isUserStopped: () => false };
        plugin.syncManager = { setConnectionReady(ready) { this.ready = ready; }, getPendingCount: () => 0 };
        plugin.reconcileVaultIndex = async () => {};
        plugin.notify = (_category, message) => notices.push(message);
        const tab = plugin.settingTab = new SemantixSettingTab(plugin.app, plugin);
        const header = tab.statusBannerSlotEl = new MockEl();
        const warning = () => header.find('semantix-engine-update');
        async function probe(status, version, extra = {}) {
            plugin.apiClient = { checkFullHealth: async () => status, getIndexStatus: async () => null,
                lastHealthResponse: { status: status === HealthStatus.READY ? 'ok' : 'loading', engine_version: version, ...extra } };
            await plugin.checkConnection({ silent: true });
        }
        await probe(HealthStatus.LOADING, old);
        assert.equal(warning(), null);
        await probe(HealthStatus.READY, recommended);
        assert.equal(warning(), null);
        assert.deepEqual(notices, []);
        await probe(HealthStatus.READY, old);
        assert.equal(plugin.syncManager.ready, true);
        assert.equal(plugin.getEnginePhase(), 'ready');
        assert.ok(warning().querySelector('strong').text.includes(old));
        assert.equal(notices.length, 1);
        assert.ok(notices[0].includes(old) && notices[0].includes(plugin.manifest.version));
        assert.equal(warning().querySelector('div').text, i18n.t('ENGINE_UPDATE_REMOTE'));
        warning().querySelector('details').open = true;
        await probe(HealthStatus.READY, old);
        assert.equal(warning().querySelector('details').open, true);
        await probe(HealthStatus.NONE, old);
        assert.equal(warning(), null);
        plugin.settings.backendMode = 'local';
        await probe(HealthStatus.READY, old, { requires_rebuild: true });
        assert.equal(plugin.syncManager.ready, false);
        assert.ok(header.find('semantix-rebuild-warning'));
        assert.equal(warning().querySelector('div').text, i18n.t('ENGINE_UPDATE_LOCAL'));
        assert.ok(warning().querySelector('a'));
        assert.deepEqual(notices, [notices[0], i18n.t('NOTICE_RECOVERED')]);
        await probe(HealthStatus.READY, recommended);
        assert.equal(warning(), null);
        assert.ok(tab.getDiagnosticsDescription().includes('Engine: v' + recommended));
    }

    console.log('engineering regressions passed');
})().catch((err) => {
    console.error(err);
    process.exit(1);
});
