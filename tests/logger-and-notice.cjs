const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const ts = require('typescript');

function loadTs(relPath, sandboxExtras = {}) {
    const source = fs.readFileSync(path.join(__dirname, '..', relPath), 'utf8');
    const code = ts.transpileModule(source, {
        compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020 }
    }).outputText;
    const exportsObject = {};
    vm.runInNewContext(code, {
        exports: exportsObject,
        require: sandboxExtras.require || (() => ({})),
        console: sandboxExtras.console || { debug() {}, warn() {}, error() {}, log() {} },
        Date: sandboxExtras.Date || Date,
        window: sandboxExtras.window || { setTimeout() { return 1; }, clearTimeout() {} },
    });
    return exportsObject;
}

// 1. PluginLogger tests: ring buffer cap, debug gating, engine stream capture, and token redaction
{
    const consoleCalls = { debug: 0, warn: 0, error: 0 };
    const { PluginLogger } = loadTs('src/core/logger.ts', {
        console: {
            debug() { consoleCalls.debug++; },
            warn() { consoleCalls.warn++; },
            error() { consoleCalls.error++; },
            log() {}
        }
    });

    const logger = new PluginLogger({ maxEntries: 5, maxEngineLines: 3, debugEnabled: false });
    logger.debug('test', 'hidden debug');
    assert.equal(logger.getEntries().length, 0, 'debug logs must be skipped when debugLogging is false');
    assert.equal(consoleCalls.debug, 0);

    for (let i = 0; i < 8; i++) {
        logger.info('sync', `event ${i}`);
    }
    assert.equal(logger.getEntries().length, 5, 'ring buffer must enforce maxEntries cap');
    assert.equal(logger.getEntries()[0].message, 'event 3');

    logger.setDebugEnabled(true);
    logger.debug('health', 'probe ok');
    assert.equal(consoleCalls.debug, 1);

    logger.recordEngineOutput('stderr', 'line1\nline2\nX-Semantix-Token: my-secret-token\nline4\n');
    assert.equal(logger.getEngineLines().length, 3, 'engine ring buffer must enforce maxEngineLines cap');

    const report = logger.buildDiagnosticReport({
        pluginVersion: '0.17.1',
        vaultId: 'v1',
        backendMode: 'local',
        backendUrl: 'http://127.0.0.1:8000',
        enginePhase: 'ready',
        debugLogging: true,
        apiToken: 'my-secret-token',
        health: { engine_version: '0.17.1', api_version: '1', status: 'ok', model_profile: 'gpu_m3' }
    });
    assert.ok(report.includes('# Semantix Diagnostic Report'));
    assert.ok(!report.includes('my-secret-token'), 'API token must be redacted from diagnostic report');
    assert.ok(report.includes('[REDACTED]'));
}

// 2. NoticeCenter tests: single-slot replacement, deduplication, fallback auto-hide, and hideAll
{
    let fakeNow = 10_000;
    let nextTimerId = 0;
    const timers = new Map();
    const notices = [];
    class FakeNotice {
        constructor(message, timeout) {
            this.message = message;
            this.timeout = timeout;
            this.hidden = false;
            notices.push(this);
        }
        setMessage(msg) { this.message = msg; }
        hide() { this.hidden = true; }
    }

    const { NoticeCenter } = loadTs('src/core/notice-center.ts', {
        require(name) {
            if (name === 'obsidian') return { Notice: FakeNotice };
            return {};
        },
        Date: { now: () => fakeNow },
        window: {
            setTimeout(cb, delay) { const id = ++nextTimerId; timers.set(id, { cb, delay }); return id; },
            clearTimeout(id) { timers.delete(id); }
        }
    });

    const center = new NoticeCenter();
    center.updateStartup('Waking...', false);
    center.updateStartup('Loading models...', false);
    assert.equal(notices.length, 1, 'startup updates must reuse single notice slot');
    assert.equal(notices[0].message, 'Loading models...');
    assert.ok([...timers.values()].some(t => t.delay === 45000), 'startup notice must arm 45s fallback timeout');

    // Deduplication within cooldown window
    center.show('connection', 'Offline', { timeoutMs: 5000, dedupeMs: 30000 });
    assert.equal(notices.length, 2);
    fakeNow += 5000;
    center.show('connection', 'Offline', { timeoutMs: 5000, dedupeMs: 30000 });
    assert.equal(notices.length, 2, 'duplicate connection notice inside dedupe window must not stack');

    // hideAll cleans up all active notices on unload
    center.hideAll();
    assert.equal(notices[0].hidden, true);
    assert.equal(notices[1].hidden, true);
    assert.equal(timers.size, 0);
}

console.log('logger ring buffer, redaction, and notice center passed');
