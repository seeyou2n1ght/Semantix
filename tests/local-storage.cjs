const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const ts = require('typescript');

function loadTs(file, modules = {}, globals = {}) {
    const exports = {};
    const code = ts.transpileModule(fs.readFileSync(file, 'utf8'), {
        compilerOptions: {
            module: ts.ModuleKind.CommonJS,
            target: ts.ScriptTarget.ES2020,
            esModuleInterop: true
        }
    }).outputText;
    vm.runInNewContext(code, {
        exports,
        require: name => modules[name] || {},
        console,
        ...globals
    });
    return exports;
}

function createFakeIndexedDb(options = {}) {
    const stores = new Map();
    let failOnPut = Boolean(options.failOnPut);

    const makeDb = () => ({
        objectStoreNames: {
            contains: name => stores.has(name)
        },
        createObjectStore: name => {
            if (!stores.has(name)) stores.set(name, new Map());
        },
        close() {},
        transaction: (storeName) => {
            const map = stores.get(storeName);
            const tx = { oncomplete: null, onerror: null, onabort: null, error: null };
            const store = {
                get: (key) => {
                    const req = { result: undefined, error: null, onsuccess: null, onerror: null };
                    queueMicrotask(() => {
                        req.result = map?.has(key) ? JSON.parse(JSON.stringify(map.get(key))) : undefined;
                        if (req.onsuccess) req.onsuccess();
                        if (tx.oncomplete) tx.oncomplete();
                    });
                    return req;
                },
                put: (value, key) => {
                    const req = { result: undefined, error: null, onsuccess: null, onerror: null };
                    queueMicrotask(() => {
                        if (failOnPut) {
                            tx.error = new Error('Simulated IndexedDB write failure');
                            if (tx.onerror) tx.onerror();
                            return;
                        }
                        map.set(key, JSON.parse(JSON.stringify(value)));
                        if (req.onsuccess) req.onsuccess();
                        if (tx.oncomplete) tx.oncomplete();
                    });
                    return req;
                }
            };
            return {
                objectStore: () => store,
                set oncomplete(fn) { tx.oncomplete = fn; },
                set onerror(fn) { tx.onerror = fn; },
                set onabort(fn) { tx.onabort = fn; },
                get error() { return tx.error; }
            };
        }
    });

    return {
        setFailOnPut(v) { failOnPut = v; },
        factory: {
            open: () => {
                const req = { result: null, error: null, onupgradeneeded: null, onsuccess: null, onerror: null, onblocked: null };
                queueMicrotask(() => {
                    const db = makeDb();
                    req.result = db;
                    if (req.onupgradeneeded) req.onupgradeneeded();
                    if (req.onsuccess) req.onsuccess();
                });
                return req;
            }
        }
    };
}

function createHarness(existingPaths = new Set()) {
    const notices = [];
    const timers = new Map();
    let tid = 0;
    const fakeWindow = {
        setTimeout(fn) { timers.set(++tid, fn); return tid; },
        clearTimeout(id) { timers.delete(id); },
        setInterval(fn) { timers.set(++tid, fn); return tid; },
        clearInterval(id) { timers.delete(id); }
    };
    const obsidian = {
        Plugin: class {},
        Modal: class {},
        TFile: class {},
        TFolder: class {},
        Notice: class { constructor(m) { notices.push(m); } },
        Platform: { isDesktop: true }
    };
    const localDefaults = {
        backendMode: 'local',
        backendUrl: 'http://127.0.0.1:8000',
        apiToken: '',
        autoStartServer: false,
        pythonPath: 'uv',
        backendPath: '',
        modelProfile: 'auto'
    };
    const syncedDefaults = {
        rankingMode: 'balanced',
        topNResults: 4,
        debounceDelay: 400,
        autoTrigger: true,
        mmrLambda: 0.65,
        exclusionRules: '',
        syncBatchInterval: 60,
        dbRetentionDays: 7,
        customStopwords: '',
        suppressedChipTerms: ''
    };
    const defaults = { ...localDefaults, ...syncedDefaults };
    const settingsStub = {
        DEFAULT_SETTINGS: defaults,
        DEFAULT_LOCAL_SETTINGS: localDefaults,
        DEFAULT_SYNCED_SETTINGS: syncedDefaults,
        LOCAL_SETTING_KEYS: Object.keys(localDefaults),
        SYNCED_SETTING_KEYS: Object.keys(syncedDefaults)
    };
    const localStorageMod = loadTs('src/core/local-storage.ts', { '../settings': settingsStub }, { window: fakeWindow });
    const nodeAdapterStub = {
        getElectronNodeModule: (name) => {
            if (name === 'fs') {
                return { existsSync: (p) => existingPaths.has(p) };
            }
            return null;
        }
    };
    const SemantixPlugin = loadTs('src/main.ts', {
        obsidian,
        './settings': settingsStub,
        './core/index-batch': {},
        './core/exclusion': { ExclusionMatcher: class { isExcluded() { return false; } expandToPaths() { return []; } } },
        './core/local-storage': localStorageMod,
        './utils/node-adapter': nodeAdapterStub,
        './i18n/helpers': { t: k => k },
        './ui/radar-view': { RadarView: class {}, RADAR_VIEW_TYPE: 'radar' }
    }, { window: fakeWindow }).default;

    return { SemantixPlugin, localStorageMod, localDefaults, syncedDefaults, fakeWindow };
}

function attachDevice(plugin, { vaultId = 'vault-a', syncedRef, localMap, idbFactory }) {
    plugin.vaultId = vaultId;
    plugin.app = {
        vault: { getMarkdownFiles: () => [] },
        workspace: { getLeavesOfType: () => [] },
        loadLocalStorage: key => (localMap.has(key) ? JSON.parse(JSON.stringify(localMap.get(key))) : null),
        saveLocalStorage: (key, val) => {
            if (val === null) localMap.delete(key);
            else localMap.set(key, JSON.parse(JSON.stringify(val)));
        }
    };
    plugin.loadData = async () => (syncedRef.value === null ? null : JSON.parse(JSON.stringify(syncedRef.value)));
    plugin.saveData = async val => {
        syncedRef.saves++;
        syncedRef.value = JSON.parse(JSON.stringify(val));
    };
    plugin.apiClient = { updateSettings() {} };
    plugin.checkConnection = async () => {};
    plugin.startHealthTimer = () => {};
    plugin.radar = { invalidateForSettingsChange() {}, setupDebounce() {} };
    plugin.syncManager = { setConnectionReady() {} };
    if (idbFactory) {
        plugin.signatureStore = new idbFactory.Store({ indexedDB: idbFactory.factory });
    }
}

(async () => {
    // 1. IndexedDbSignatureStore round-trips snapshots, sanitizes malformed entries, and surfaces write errors.
    {
        const { localStorageMod } = createHarness();
        const fakeIdb = createFakeIndexedDb();
        const store = new localStorageMod.IndexedDbSignatureStore({ indexedDB: fakeIdb.factory });
        assert.equal(await store.load('vault-1'), null);

        await store.save('vault-1', {
            'local\0http://127.0.0.1:8000\0vault-1': {
                'a.md': { mtime: 100, size: 200 },
                'bad.md': { mtime: Number.NaN, size: 10 }
            }
        });
        const loaded = await store.load('vault-1');
        assert.deepEqual(JSON.parse(JSON.stringify(loaded)), {
            'local\0http://127.0.0.1:8000\0vault-1': { 'a.md': { mtime: 100, size: 200 } }
        });

        fakeIdb.setFailOnPut(true);
        await assert.rejects(() => store.save('vault-1', {}), /Simulated IndexedDB write failure/);

        // When IndexedDB is absent in the host, load/save degrade gracefully without throwing.
        const noIdbStore = new localStorageMod.IndexedDbSignatureStore({ indexedDB: null });
        assert.equal(await noIdbStore.load('vault-1'), null);
        await noIdbStore.save('vault-1', {});
    }

    // 2. Two devices sharing data.json keep independent GPU/CPU model profiles, paths, and auto-start.
    {
        const { SemantixPlugin, localStorageMod } = createHarness(new Set(['C:\\gpu\\engine', '/cpu/engine']));
        const syncedRef = { value: { rankingMode: 'high_quality', topNResults: 6 }, saves: 0 };

        // Device A (GPU desktop)
        const localA = new Map();
        const idbA = createFakeIndexedDb();
        const deviceA = new SemantixPlugin();
        attachDevice(deviceA, {
            vaultId: 'vault-gpu',
            syncedRef,
            localMap: localA,
            idbFactory: { Store: localStorageMod.IndexedDbSignatureStore, factory: idbA.factory }
        });
        await deviceA.loadSettings();
        assert.equal(deviceA.settings.rankingMode, 'high_quality');
        assert.equal(deviceA.settings.topNResults, 6);

        const savesBeforeLocalEdit = syncedRef.saves;
        deviceA.settings.modelProfile = 'gpu_m3';
        deviceA.settings.autoStartServer = true;
        deviceA.settings.backendPath = 'C:\\gpu\\engine';
        deviceA.settings.apiToken = 'secret-a';
        await deviceA.saveSettings('local');
        assert.equal(syncedRef.saves, savesBeforeLocalEdit, 'saving local settings must never touch synced data.json');

        // Device B (CPU laptop) loads the exact same synced data.json
        const localB = new Map();
        const idbB = createFakeIndexedDb();
        const deviceB = new SemantixPlugin();
        attachDevice(deviceB, {
            vaultId: 'vault-cpu',
            syncedRef,
            localMap: localB,
            idbFactory: { Store: localStorageMod.IndexedDbSignatureStore, factory: idbB.factory }
        });
        await deviceB.loadSettings();
        assert.equal(deviceB.settings.modelProfile, 'auto');
        assert.equal(deviceB.settings.autoStartServer, false);
        assert.equal(deviceB.settings.backendPath, '');
        assert.equal(deviceB.settings.apiToken, '');
        assert.equal(deviceB.settings.rankingMode, 'high_quality', 'shared settings still sync to Device B');

        deviceB.settings.modelProfile = 'cpu_light';
        deviceB.settings.backendPath = '/cpu/engine';
        await deviceB.saveSettings('local');

        // Device B updates a shared setting -> data.json contains ONLY synced keys, never local keys or indexSignatures
        deviceB.settings.exclusionRules = 'Archive/**';
        await deviceB.saveSettings('synced');
        assert.equal(syncedRef.value.exclusionRules, 'Archive/**');
        assert.equal(syncedRef.value.modelProfile, undefined);
        assert.equal(syncedRef.value.backendPath, undefined);
        assert.equal(syncedRef.value.autoStartServer, undefined);
        assert.equal(syncedRef.value.apiToken, undefined);
        assert.equal(syncedRef.value.indexSignatures, undefined);

        // Device A reloads synced data.json -> gets updated exclusionRules while preserving gpu_m3 & autoStartServer
        const deviceAReload = new SemantixPlugin();
        attachDevice(deviceAReload, {
            vaultId: 'vault-gpu',
            syncedRef,
            localMap: localA,
            idbFactory: { Store: localStorageMod.IndexedDbSignatureStore, factory: idbA.factory }
        });
        await deviceAReload.loadSettings();
        assert.equal(deviceAReload.settings.exclusionRules, 'Archive/**');
        assert.equal(deviceAReload.settings.modelProfile, 'gpu_m3');
        assert.equal(deviceAReload.settings.autoStartServer, true);
        assert.equal(deviceAReload.settings.backendPath, 'C:\\gpu\\engine');
        assert.equal(deviceAReload.settings.apiToken, 'secret-a');
    }

    // 3. Single-machine legacy upgrade migrates local settings + matching vaultId signatures and cleans data.json.
    {
        const { SemantixPlugin, localStorageMod } = createHarness(new Set(['C:\\my\\engine']));
        const syncedRef = {
            value: {
                backendMode: 'local',
                backendUrl: 'http://127.0.0.1:8000',
                autoStartServer: true,
                backendPath: 'C:\\my\\engine',
                pythonPath: 'C:\\my\\engine\\.venv\\Scripts\\python.exe',
                modelProfile: 'gpu_m3',
                topNResults: 7,
                indexSignatures: {
                    'local\0http://127.0.0.1:8000\0vault-local': { 'keep.md': { mtime: 55, size: 120 } },
                    'local\0http://127.0.0.1:8000\0vault-other': { 'other.md': { mtime: 99, size: 220 } }
                }
            },
            saves: 0
        };
        const localMap = new Map();
        const fakeIdb = createFakeIndexedDb();
        const plugin = new SemantixPlugin();
        attachDevice(plugin, {
            vaultId: 'vault-local',
            syncedRef,
            localMap,
            idbFactory: { Store: localStorageMod.IndexedDbSignatureStore, factory: fakeIdb.factory }
        });

        await plugin.loadSettings();

        assert.equal(plugin.settings.modelProfile, 'gpu_m3');
        assert.equal(plugin.settings.autoStartServer, true);
        assert.equal(plugin.settings.backendPath, 'C:\\my\\engine');
        assert.equal(plugin.settings.topNResults, 7);
        assert.equal(plugin.fileSignatures['keep.md']?.mtime, 55);
        assert.equal(plugin.fileSignatures['other.md'], undefined);

        // Local storage received migrated local settings
        const storedLocal = localMap.get(localStorageMod.LOCAL_SETTINGS_STORAGE_KEY);
        assert.equal(storedLocal.modelProfile, 'gpu_m3');
        assert.equal(storedLocal.backendPath, 'C:\\my\\engine');

        // IndexedDB received ONLY this vault's signatures
        const idbStore = new localStorageMod.IndexedDbSignatureStore({ indexedDB: fakeIdb.factory });
        const storedSigs = await idbStore.load('vault-local');
        assert.deepEqual(Array.from(Object.keys(storedSigs)), ['local\0http://127.0.0.1:8000\0vault-local']);
        assert.equal(storedSigs['local\0http://127.0.0.1:8000\0vault-local']['keep.md'].mtime, 55);

        // Synced data.json was cleaned of local settings and indexSignatures
        assert.equal(syncedRef.value.topNResults, 7);
        assert.equal(syncedRef.value.modelProfile, undefined);
        assert.equal(syncedRef.value.backendPath, undefined);
        assert.equal(syncedRef.value.indexSignatures, undefined);
    }

    // 4. Foreign legacy data.json (backendPath does not exist on this machine) does NOT pollute this device or wipe old data.json.
    {
        const { SemantixPlugin, localStorageMod } = createHarness(new Set(['/this/machine/only']));
        const syncedRef = {
            value: {
                backendMode: 'local',
                backendUrl: 'http://127.0.0.1:8000',
                autoStartServer: true,
                backendPath: 'D:\\OtherPC\\Semantix\\engine',
                pythonPath: 'D:\\OtherPC\\Semantix\\engine\\.venv\\Scripts\\python.exe',
                modelProfile: 'gpu_m3',
                rankingMode: 'fast'
            },
            saves: 0
        };
        const localMap = new Map();
        const fakeIdb = createFakeIndexedDb();
        const cpuDevice = new SemantixPlugin();
        attachDevice(cpuDevice, {
            vaultId: 'vault-cpu',
            syncedRef,
            localMap,
            idbFactory: { Store: localStorageMod.IndexedDbSignatureStore, factory: fakeIdb.factory }
        });

        await cpuDevice.loadSettings();

        assert.equal(cpuDevice.settings.modelProfile, 'auto', 'foreign gpu_m3 must not pollute CPU device');
        assert.equal(cpuDevice.settings.autoStartServer, false, 'foreign autoStartServer must not pollute CPU device');
        assert.equal(cpuDevice.settings.backendPath, '', 'nonexistent foreign backendPath must not be imported');
        assert.equal(cpuDevice.settings.rankingMode, 'fast', 'shared settings still apply');
        assert.equal(syncedRef.saves, 0, 'must not strip legacy data.json before the un-upgraded foreign machine migrates');
        assert.equal(localMap.get(localStorageMod.LOCAL_SETTINGS_STORAGE_KEY).modelProfile, 'auto');
    }

    // 5. Chip dismiss counts sanitize malformed entries and stay bounded at 200 entries.
    {
        const { localStorageMod } = createHarness();
        const localMap = new Map();
        const fakeApp = {
            loadLocalStorage: key => (localMap.has(key) ? JSON.parse(JSON.stringify(localMap.get(key))) : null),
            saveLocalStorage: (key, val) => { localMap.set(key, JSON.parse(JSON.stringify(val))); }
        };
        const largeCounts = {};
        for (let i = 0; i < 230; i++) {
            largeCounts[`term_${i}`] = 1;
        }
        largeCounts['bad_zero'] = 0;
        largeCounts['bad_float'] = 1.5;
        localStorageMod.saveChipDismissCounts(fakeApp, largeCounts);
        const loaded = localStorageMod.loadChipDismissCounts(fakeApp);
        assert.equal(Object.keys(loaded).length, 200);
        assert.equal(loaded['term_0'], undefined, 'oldest entries evicted beyond cap');
        assert.equal(loaded['term_229'], 1, 'newest entries retained');
        assert.equal(loaded['bad_zero'], undefined);
        assert.equal(loaded['bad_float'], undefined);
    }

    console.log('local storage: device-local settings split, IndexedDB signatures, legacy migration, and foreign-device protection passed');
})().catch(error => {
    console.error(error);
    process.exitCode = 1;
});
