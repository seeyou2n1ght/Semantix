const { execFileSync } = require('node:child_process');
const path = require('node:path');

const SUITES = [
    'indexing.cjs',
    'index-consistency.cjs',
    'local-storage.cjs',
    'radar-ux.cjs',
    'radar-state.cjs',
    'service-manager.cjs',
    'plugin-lifecycle.cjs',
    'api-health.cjs',
    'logger-and-notice.cjs',
    'card-hover-hints.cjs',
    'regressions.cjs',
    'contracts.cjs',
];

for (const suite of SUITES) {
    execFileSync(process.execPath, [path.join(__dirname, suite)], { stdio: 'inherit' });
}
