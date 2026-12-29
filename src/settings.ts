import { App, PluginSettingTab, Setting, Platform, ButtonComponent } from "obsidian";
import SemantixPlugin from "./main";
import { isEngineOutdated } from "./core/engine-version";
import { t } from "./i18n/helpers";
import { getElectronNodeModule } from "./utils/node-adapter";

interface FsModule {
    existsSync: (path: string) => boolean;
    statSync: (path: string) => { isDirectory: () => boolean };
}

interface PathModule {
    join: (...paths: string[]) => string;
}

function getFs(): FsModule | null {
    return getElectronNodeModule<FsModule>('fs');
}

function getPath(): PathModule | null {
    return getElectronNodeModule<PathModule>('path');
}

export interface LocalSettings {
    // 1. 引擎连接与模型档位（仅本机生效，不随 data.json 同步）
    backendMode: 'local' | 'remote';
    backendUrl: string;
    apiToken: string;
    autoStartServer: boolean;
    pythonPath: string;
    backendPath: string;
    modelProfile: 'auto' | 'gpu_m3' | 'cpu_light';
    debugLogging: boolean;
}

export interface SyncedSettings {
    // 2. 写作与检索体验（随 Vault 配置同步）
    rankingMode: 'fast' | 'balanced' | 'high_quality';
    topNResults: number;
    debounceDelay: number;
    autoTrigger: boolean;
    mmrLambda: number;
    exclusionRules: string;

    // 3. 知识库索引与存储维护偏好（随 Vault 配置同步）
    syncBatchInterval: number;
    dbRetentionDays: number;
    customStopwords: string;
    suppressedChipTerms: string;
}

export type SemantixSettings = LocalSettings & SyncedSettings;

export const DEFAULT_LOCAL_SETTINGS: LocalSettings = {
    backendMode: 'local',
    backendUrl: 'http://127.0.0.1:8000',
    apiToken: '',
    autoStartServer: false,
    pythonPath: 'uv',
    backendPath: '',
    modelProfile: 'auto',
    debugLogging: false,
};

export const DEFAULT_SYNCED_SETTINGS: SyncedSettings = {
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

export const DEFAULT_SETTINGS: SemantixSettings = {
    ...DEFAULT_LOCAL_SETTINGS,
    ...DEFAULT_SYNCED_SETTINGS,
};

export const LOCAL_SETTING_KEYS = Object.keys(DEFAULT_LOCAL_SETTINGS) as (keyof LocalSettings)[];
export const SYNCED_SETTING_KEYS = Object.keys(DEFAULT_SYNCED_SETTINGS) as (keyof SyncedSettings)[];

export class SemantixSettingTab extends PluginSettingTab {
    plugin: SemantixPlugin;
    private pythonStatus: { text: string; kind: 'valid' | 'error' | 'muted' } | null = null;
    private backendStatus: { text: string; kind: 'valid' | 'error' | 'muted' } | null = null;
    private debounceTimer: number | null = null;
    private armTimers = new Map<HTMLElement, number>();
    private isEditingExclusions: boolean = false;

    private statusBannerSlotEl: HTMLElement | null = null;
    private engineProcessSlotEl: HTMLElement | null = null;
    private lastEngineProcessSignature: string = '';
    private backendStatusTextEl: HTMLElement | null = null;
    private debounceSettingEl: HTMLElement | null = null;
    private metricsRequest = 0;
    private indexSnapshotRevision = 0;
    private storageSetting: Setting | null = null;
    private diagnosticsSetting: Setting | null = null;

    // DB Metrics 缓存
    private dbMetrics: {
        db_size_bytes?: number;
        last_maintenance_at?: string;
        total_indexed_docs?: number;
        last_index_at?: string;
        [key: string]: unknown;
    } | null = null;

    constructor(app: App, plugin: SemantixPlugin) {
        super(app, plugin);
        this.plugin = plugin;
    }

    // Required by eslint-plugin-obsidianmd (obsidianmd/settings-tab/prefer-setting-definitions).
    getSettingDefinitions(): unknown[] {
        return [];
    }

    hide(): void {
        this.clearAllArmTimers();
        if (this.debounceTimer !== null) {
            window.clearTimeout(this.debounceTimer);
            this.debounceTimer = null;
        }
        super.hide();
    }

    private clearAllArmTimers(): void {
        for (const timer of this.armTimers.values()) {
            window.clearInterval(timer);
        }
        this.armTimers.clear();
    }

    private updateStatus(type: 'python' | 'backend', text: string, kind: 'valid' | 'error' | 'muted' = 'muted'): void {
        const value = text ? { text, kind } : null;
        if (type === 'python') this.pythonStatus = value;
        else this.backendStatus = value;
        this.updateBackendStatusEl();
    }

    private updateBackendStatusEl(): void {
        if (!this.backendStatusTextEl) return;
        const status = this.pythonStatus || this.backendStatus;
        this.backendStatusTextEl.removeClass('is-valid', 'is-error', 'is-hidden');
        if (!status) {
            this.backendStatusTextEl.setText('');
            this.backendStatusTextEl.addClass('is-hidden');
            return;
        }
        if (status.kind === 'valid') this.backendStatusTextEl.addClass('is-valid');
        else if (status.kind === 'error') this.backendStatusTextEl.addClass('is-error');
        this.backendStatusTextEl.setText(status.text);
    }

    public refreshStatusDisplay(): void {
        if (this.statusBannerSlotEl) {
            const showInstructions = this.statusBannerSlotEl.querySelector('details')?.open;
            this.statusBannerSlotEl.empty();
            this.renderStatusHeader(this.statusBannerSlotEl, showInstructions);
        }
        this.diagnosticsSetting?.setDesc(this.getDiagnosticsDescription());
        // Update process buttons in-place without rebuilding text inputs.
        if (this.engineProcessSlotEl && this.plugin.settings.backendMode === 'local' && Platform.isDesktop) {
            const isRunning = this.plugin.serviceManager.isRunning();
            const lastStatus = this.plugin.serviceManager.getLastStatus();
            const sig = `${isRunning}|${lastStatus}`;
            if (sig !== this.lastEngineProcessSignature) {
                this.renderEngineProcessControls(this.engineProcessSlotEl);
            }
        }
    }

    private formatBytes(bytes?: number): string {
        if (!bytes || bytes <= 0) return "0 B";
        const k = 1024;
        const sizes = ["B", "KB", "MB", "GB"];
        const i = Math.min(sizes.length - 1, Math.floor(Math.log(bytes) / Math.log(k)));
        return `${(bytes / Math.pow(k, i)).toFixed(1)} ${sizes[i]}`;
    }

    private formatRelativeTime(isoString?: string): string {
        if (!isoString) return "";
        try {
            const date = new Date(isoString);
            const diffMs = Date.now() - date.getTime();
            if (!Number.isFinite(diffMs)) return isoString;
            if (diffMs < 60000) return t('TIME_JUST_NOW');
            const diffMins = Math.floor(diffMs / 60000);
            if (diffMins < 60) return t('TIME_MINS_AGO', { count: diffMins });
            const diffHours = Math.floor(diffMins / 60);
            if (diffHours < 24) return t('TIME_HOURS_AGO', { count: diffHours });
            const diffDays = Math.floor(diffHours / 24);
            return t('TIME_DAYS_AGO', { count: diffDays });
        } catch {
            return isoString;
        }
    }

    private validateBackend(backendPath: string): void {
        if (!Platform.isDesktop || !backendPath) {
            this.updateStatus('backend', '', 'muted');
            return;
        }

        const fsMod = getFs();
        const pathMod = getPath();
        if (!fsMod || !pathMod) return;

        try {
            if (!fsMod.existsSync(backendPath)) {
                this.updateStatus('backend', t('PATH_NOT_EXIST'), 'error');
                return;
            }

            const stats = fsMod.statSync(backendPath);
            if (!stats.isDirectory()) {
                this.updateStatus('backend', t('PATH_NOT_DIR'), 'error');
                return;
            }

            const mainPy = pathMod.join(backendPath, 'main.py');
            if (!fsMod.existsSync(mainPy)) {
                this.updateStatus('backend', t('MAIN_NOT_FOUND'), 'error');
                return;
            }

            this.updateStatus('backend', t('PATH_VALID'), 'valid');
            this.autoDetectPythonEnvironment(backendPath);
        } catch (e) {
            const errorMsg = e instanceof Error ? e.message : String(e);
            this.updateStatus('backend', errorMsg, 'error');
        }
    }

    private autoDetectPythonEnvironment(backendPath: string): void {
        if (!Platform.isDesktop) return;
        const fsMod = getFs();
        const pathMod = getPath();
        if (!fsMod || !pathMod) return;

        const venvPython = Platform.isWin
            ? pathMod.join(backendPath, '.venv', 'Scripts', 'python.exe')
            : pathMod.join(backendPath, '.venv', 'bin', 'python');

        const uvLock = pathMod.join(backendPath, 'uv.lock');
        if (fsMod.existsSync(venvPython)) {
            this.plugin.settings.pythonPath = venvPython;
            void this.plugin.saveSettings('local');
            this.updateStatus('python', t('VENV_DETECTED') + venvPython, 'valid');
        } else if (fsMod.existsSync(uvLock)) {
            this.plugin.settings.pythonPath = 'uv';
            void this.plugin.saveSettings('local');
            this.updateStatus('python', t('UV_DETECTED'), 'valid');
        } else {
            this.updateStatus('python', t('VENV_NOT_FOUND'), 'error');
        }
    }

    public updateIndexSnapshot(totalNotes: number, lastUpdated?: string): void {
        this.indexSnapshotRevision++;
        this.dbMetrics = { ...this.dbMetrics, total_indexed_docs: totalNotes, last_index_at: lastUpdated };
    }

    private async refreshMetrics(): Promise<void> {
        const request = ++this.metricsRequest;
        const identity = this.plugin.getIndexIdentity();
        const revision = this.indexSnapshotRevision;
        const metrics = await this.plugin.apiClient.getMetrics();
        if (!metrics || request !== this.metricsRequest || identity !== this.plugin.getIndexIdentity()) return;
        const latestIndex = revision === this.indexSnapshotRevision ? {} : {
            total_indexed_docs: this.dbMetrics?.total_indexed_docs,
            last_index_at: this.dbMetrics?.last_index_at
        };
        this.dbMetrics = { ...metrics, ...latestIndex };
        // Only refresh state slots; keep focused setting inputs and drawers intact.
        this.refreshStatusDisplay();
        this.storageSetting?.setDesc(this.getStorageDescription());
    }

    private armConfirm(
        btn: ButtonComponent,
        actionLabel: string,
        onConfirm: () => Promise<void> | void,
        restoreStyle: 'default' | 'cta' | 'warning' = 'warning'
    ): void {
        const btnEl = btn.buttonEl;
        const applyRestStyle = () => {
            btnEl.removeClass('mod-cta', 'mod-warning');
            if (restoreStyle === 'cta') btnEl.addClass('mod-cta');
            else if (restoreStyle === 'warning') btnEl.addClass('mod-warning');
        };
        const existingTimer = this.armTimers.get(btnEl);
        if (existingTimer !== undefined) {
            window.clearInterval(existingTimer);
            this.armTimers.delete(btnEl);
        }

        if (btnEl.dataset.armed === 'true') {
            btnEl.dataset.armed = 'false';
            btn.setButtonText(actionLabel);
            applyRestStyle();
            void onConfirm();
            return;
        }

        btnEl.dataset.armed = 'true';
        btnEl.removeClass('mod-warning');
        btnEl.addClass('mod-cta');

        let countdown = 3;
        btn.setButtonText(t('ARM_CONFIRM_BTN', { action: actionLabel, seconds: countdown }));

        const timer = window.setInterval(() => {
            countdown--;
            if (countdown <= 0) {
                window.clearInterval(timer);
                this.armTimers.delete(btnEl);
                if (btnEl.dataset.armed === 'true') {
                    btnEl.dataset.armed = 'false';
                    btn.setButtonText(actionLabel);
                    applyRestStyle();
                }
            } else if (btnEl.dataset.armed === 'true') {
                btn.setButtonText(t('ARM_CONFIRM_BTN', { action: actionLabel, seconds: countdown }));
            }
        }, 1000);
        this.armTimers.set(btnEl, timer);
    }

    display(): void {
        const { containerEl } = this;
        const savedScrollTop = containerEl.scrollTop;
        this.clearAllArmTimers();
        containerEl.empty();
        this.statusBannerSlotEl = null;
        this.engineProcessSlotEl = null;
        this.lastEngineProcessSignature = '';
        this.backendStatusTextEl = null;
        this.debounceSettingEl = null;
        this.storageSetting = null;

        // 第 1 层：顶部统一状态与索引概览卡
        this.statusBannerSlotEl = containerEl.createDiv({ cls: 'semantix-status-slot' });
        this.renderStatusHeader(this.statusBannerSlotEl);
        this.renderEngineCard(containerEl);

        // 第 2 层：日常设置（默认展开）
        this.renderDailySettingsCard(containerEl);

        // 第 3 层：高级与维护（默认折叠 <details>）
        this.renderAdvancedDetails(containerEl);

        containerEl.scrollTop = savedScrollTop;
        void this.refreshMetrics();
    }

    /**
     * 第 1 层：顶部统一概览卡（连接状态 + 索引新鲜度 + 快捷动作）
     */
    private renderStatusHeader(containerEl: HTMLElement, showInstructions = false): void {
        const bannerEl = containerEl.createDiv({ cls: 'semantix-status-banner' });
        const infoEl = bannerEl.createDiv({ cls: 'semantix-status-info' });

        const phase = this.plugin.getEnginePhase();
        const isEngineUsable = phase === 'ready' || phase === 'ready_degraded'
            || phase === 'indexing' || phase === 'rebuild_required';
        const isIndexing = this.plugin.isFullIndexingActive();
        const indexingState = this.plugin.getIndexingState();
        const health = this.plugin.apiClient.lastHealthResponse;
        const isLocal = this.plugin.settings.backendMode === 'local';
        const requiresRebuild = phase === 'rebuild_required';

        const titleRow = infoEl.createDiv({ cls: 'semantix-status-title-row' });
        titleRow.createSpan({ text: `Semantix v${this.plugin.manifest.version}` });
        const dotEl = titleRow.createSpan({ cls: 'semantix-status-dot' });
        const titleTextEl = titleRow.createSpan({ cls: 'semantix-status-badge' });

        titleRow.createSpan({
            cls: 'semantix-mode-pill',
            text: isLocal ? t('MODE_LOCAL_BADGE') : t('MODE_REMOTE_BADGE')
        });

        const descEl = infoEl.createDiv({ cls: 'semantix-status-desc' });

        if (indexingState && indexingState.active) {
            dotEl.addClass('dot-indexing');
            const pct = indexingState.total > 0
                ? Math.min(100, Math.round((indexingState.current / indexingState.total) * 100))
                : 0;
            titleTextEl.setText(`${t('STATUS_BANNER_INDEXING')} ${pct}% (${indexingState.current}/${indexingState.total})`);
            descEl.setText(t('PROGRESS_LABEL_SYNC'));
        } else if (isEngineUsable) {
            if (requiresRebuild) {
                dotEl.addClass('dot-indexing');
                titleTextEl.setText(t('STATUS_REBUILD_NEEDED'));
            } else {
                dotEl.addClass('dot-ready');
                titleTextEl.setText(t('STATUS_BANNER_READY'));
            }
            const docsCount = this.dbMetrics?.total_indexed_docs;
            const sizeStr = this.dbMetrics?.db_size_bytes === undefined
                ? '' : this.formatBytes(this.dbMetrics.db_size_bytes);
            const modelName = health?.embedding_model?.split('/').pop() || t('STATUS_UNKNOWN');
            const accel = health?.hardware?.acceleration;
            const accelLabel = accel === 'gpu' ? 'GPU' : (accel === 'mps' ? 'MPS' : (accel === 'none' ? 'CPU' : ''));
            const precTokens: string[] = [];
            if (health?.embedding_precision === 'onnx_fp32') precTokens.push('ONNX');
            else if (health?.embedding_precision === 'fp16') precTokens.push('FP16');
            if (health?.reranker_precision === 'int8_ffn' || health?.reranker_precision === 'onnx_int8') {
                precTokens.push('INT8');
            }
            const runtimeBadgeParts = [accelLabel || health?.model_profile || '', precTokens.join('/')].filter(Boolean);
            const profileTag = runtimeBadgeParts.length > 0 ? ` [${runtimeBadgeParts.join(' · ')}]` : '';
            const relativeTime = this.formatRelativeTime(this.dbMetrics?.last_index_at);
            const pendingCount = this.plugin.syncManager.getPendingCount();

            let indexSummary: string;
            if (pendingCount > 0) {
                indexSummary = `${t('NOTES_INDEXED_COUNT', { count: docsCount ?? t('STATUS_UNKNOWN') })} · ${t('INDEX_SYNC_PENDING', { count: pendingCount })}`;
            } else if (docsCount === undefined) {
                indexSummary = t('INDEX_UNVERIFIED');
            } else if (this.plugin.reconciliationStatus !== 'checked') {
                indexSummary = `${t('NOTES_INDEXED_COUNT', { count: docsCount })} · ${t(this.plugin.reconciliationStatus === 'checking' ? 'INDEX_CHECKING' : 'INDEX_UNVERIFIED')}`;
            } else if (docsCount === 0) {
                indexSummary = t('INDEX_NOT_BUILT');
            } else {
                indexSummary = t('NOTES_INDEXED_COUNT', { count: docsCount });
            }

            const parts = [
                `${modelName}${profileTag}`,
                phase === 'ready_degraded' ? t('STATUS_RERANKER_DEGRADED') : '',
                indexSummary,
                relativeTime ? t('INDEX_LAST_UPDATED', { time: relativeTime }) : '',
                sizeStr
            ].filter(Boolean);
            descEl.setText(parts.join(' · '));
        } else {
            if (phase === 'starting' || phase === 'loading_models') {
                dotEl.addClass('dot-indexing');
                titleTextEl.setText(t('STATUS_BANNER_LOADING'));
                descEl.setText(health?.status === 'loading' && health.message
                    ? health.message
                    : (this.plugin.serviceManager.getLastStatus() || t('SERVICE_LOADING_MODELS')));
            } else if (phase === 'disabled') {
                dotEl.addClass('dot-disconnected');
                titleTextEl.setText(t('STATUS_BANNER_DISABLED'));
                descEl.setText(t('STATUS_BANNER_DISABLED_DESC'));
            } else if (phase === 'conflict') {
                dotEl.addClass('dot-disconnected');
                titleTextEl.setText(t('STATUS_BANNER_CONFLICT'));
                descEl.setText(t('STATUS_BANNER_CONFLICT_DESC'));
            } else if (phase === 'auth_error') {
                dotEl.addClass('dot-disconnected');
                titleTextEl.setText(t('STATUS_BANNER_AUTH_ERROR'));
                descEl.setText(t('STATUS_BANNER_AUTH_ERROR_DESC'));
            } else {
                dotEl.addClass('dot-disconnected');
                titleTextEl.setText(t('STATUS_BANNER_DISCONNECTED'));
                descEl.setText(health?.status === 'error' && health.message
                    ? health.message
                    : (this.plugin.serviceManager.getLastStatus() || t('STATUS_BANNER_DISCONNECTED_DESC')));
            }
        }

        if (requiresRebuild) {
            infoEl.createDiv({
                cls: 'semantix-rebuild-warning',
                text: `${t('REBUILD_REQUIRED_WARNING', { reason: health?.schema_error || 'vector dimension changed' })} ${t('REBUILD_SCHEMA_WARNING')}`
            });
        }

        const current = health?.engine_version;
        if (isEngineUsable && health?.status === 'ok' && current && isEngineOutdated(current)) {
            const warning = infoEl.createDiv({ cls: 'semantix-engine-update' });
            warning.createEl('strong', { text: t('ENGINE_UPDATE_AVAILABLE', { current }) });
            const details = warning.createEl('details');
            details.open = showInstructions;
            details.createEl('summary', { text: t('ENGINE_UPDATE_HOW') });
            details.createDiv({ text: isLocal ? t('ENGINE_UPDATE_LOCAL') : t('ENGINE_UPDATE_REMOTE') });
            if (isLocal) {
                details.createEl('a', {
                    text: t('ENGINE_UPDATE_RELEASE'),
                    href: `https://github.com/seeyou2n1ght/Semantix/releases/tag/${this.plugin.manifest.version}`
                });
            }
        }

        const actionsEl = bannerEl.createDiv({ cls: 'semantix-status-actions' });

        if (isIndexing) {
            const cancelBtn = actionsEl.createEl('button', {
                text: t('CANCEL_INDEXING_BTN')
            });
            cancelBtn.onclick = () => {
                this.plugin.cancelFullIndexing();
                this.refreshStatusDisplay();
            };
            return;
        }

        const checkBtn = actionsEl.createEl('button', {
            text: t('BTN_CHECK_CONNECTION')
        });
        checkBtn.onclick = async () => {
            checkBtn.setText(t('TESTING'));
            checkBtn.disabled = true;
            try {
                await this.plugin.checkConnection({ manual: true });
                this.dbMetrics = await this.plugin.apiClient.getMetrics();
            } catch (error) {
                console.error('Semantix: Connection check failed.', error);
                this.plugin.notify('connection', t('CONNECTION_CHECK_FAILED'), { timeoutMs: 4000 });
            } finally {
                checkBtn.disabled = false;
                checkBtn.setText(t('BTN_CHECK_CONNECTION'));
                this.refreshStatusDisplay();
            }
        };

        const rebuildLabel = requiresRebuild ? t('ARM_ACTION_RECREATE_REBUILD') : t('ARM_ACTION_REBUILD');
        const rebuildBtnComp = new ButtonComponent(actionsEl)
            .setButtonText(rebuildLabel)
            .setDisabled(!isEngineUsable);
        if (requiresRebuild) {
            rebuildBtnComp.setCta();
        }
        rebuildBtnComp.onClick(() => {
            this.armConfirm(
                rebuildBtnComp,
                rebuildLabel,
                () => {
                    rebuildBtnComp.setButtonText(t('REBUILDING'));
                    rebuildBtnComp.setDisabled(true);
                    this.plugin.notify('indexing', t('REBUILDING'), { timeoutMs: 3000 });
                    void this.plugin.checkConnection({ silent: true });
                    try {
                        (this.app as unknown as { setting?: { close: () => void } }).setting?.close();
                    } catch {
                        // ignore
                    }
                    void this.plugin.startFullIndexing({
                        skipConfirm: true,
                        allowSchemaRecreate: requiresRebuild
                    });
                },
                requiresRebuild ? 'cta' : 'default'
            );
        });
    }

    /**
     * 第 2 层：日常设置（默认展开）
     */
    private renderDailySettingsCard(containerEl: HTMLElement): void {
        const card = containerEl.createDiv({ cls: 'semantix-settings-card' });
        const header = card.createDiv({ cls: 'semantix-settings-card-header' });
        header.createDiv({ cls: 'semantix-settings-card-title', text: t('SEC_DAILY_GROUP') });

        // 1. 推荐质量策略
        new Setting(card)
            .setName(t('RANKING_QUALITY_NAME'))
            .setDesc(t('RANKING_QUALITY_DESC'))
            .addDropdown(drop => drop
                .addOption('fast', t('RANKING_FAST'))
                .addOption('balanced', t('RANKING_BALANCED'))
                .addOption('high_quality', t('RANKING_ACCURATE'))
                .setValue(this.plugin.settings.rankingMode || 'balanced')
                .onChange(async (val) => {
                    this.plugin.settings.rankingMode = val as 'fast' | 'balanced' | 'high_quality';
                    await this.plugin.onSearchSettingChanged('rankingMode');
                }));

        // 2. 写作实时自动联想（防抖延迟移至高级参数区，保持日常设置简洁）
        new Setting(card)
            .setName(t('UPDATE_WHILE_WRITING_NAME'))
            .setDesc(t('UPDATE_WHILE_WRITING_DESC'))
            .addToggle(toggle => toggle
                .setValue(this.plugin.settings.autoTrigger ?? true)
                .onChange(async (val) => {
                    this.plugin.settings.autoTrigger = val;
                    if (!val) {
                        this.plugin.radar?.onAutoTriggerDisabled();
                    }
                    await this.plugin.saveSettings('synced');
                    this.debounceSettingEl?.toggleClass('is-disabled', !val);
                }));

        // 3. 单流呈现数量
        new Setting(card)
            .setName(t('RESULTS_PER_SECTION_NAME'))
            .setDesc(t('RESULTS_PER_SECTION_DESC'))
            .addSlider(slider => slider
                .setLimits(2, 8, 1)
                .setValue(this.plugin.settings.topNResults || 4)
                .setDynamicTooltip()
                .onChange(async (val) => {
                    this.plugin.settings.topNResults = val;
                    await this.plugin.onSearchSettingChanged('topNResults');
                }));

        // 4. 排除路径规则
        this.renderExclusionRules(card);
    }

    private renderExclusionRules(containerEl: HTMLElement): void {
        const exclusionSlotEl = containerEl.createDiv({ cls: 'semantix-exclusion-slot' });

        const countRules = () => (this.plugin.settings.exclusionRules || '')
            .split('\n')
            .map(s => s.trim())
            .filter(Boolean).length;

        const renderDrawer = () => {
            exclusionSlotEl.empty();
            const rulesCountText = t('RULES_COUNT', { count: countRules() });
            new Setting(exclusionSlotEl)
                .setName(t('EXCLUDED_PATHS_NAME'))
                .setDesc(t('EXCLUDED_PATHS_DESC'))
                .addButton(btn => btn
                    .setButtonText(this.isEditingExclusions ? t('BTN_COLLAPSE_RULES') : `${rulesCountText} · ${t('BTN_EDIT_RULES')}`)
                    .onClick(() => {
                        this.isEditingExclusions = !this.isEditingExclusions;
                        renderDrawer();
                    }));

            if (this.isEditingExclusions) {
                const drawerEl = exclusionSlotEl.createDiv({ cls: 'semantix-exclusion-drawer' });
                const textarea = drawerEl.createEl('textarea', {
                    cls: 'semantix-exclusion-textarea',
                    attr: { placeholder: t('EXCLUSION_PLACEHOLDER') }
                });
                textarea.value = this.plugin.settings.exclusionRules || '';
                textarea.onchange = async () => {
                    this.plugin.settings.exclusionRules = textarea.value;
                    await this.plugin.onSearchSettingChanged('exclusionRules');
                };
            }
        };

        renderDrawer();
    }

    /**
     * 第 3 层：高级与维护（默认折叠 <details>）
     */
    private renderAdvancedDetails(containerEl: HTMLElement): void {
        const details = containerEl.createEl('details', { cls: 'semantix-settings-advanced' });
        details.createEl('summary', { cls: 'semantix-advanced-summary', text: t('SEC_ADVANCED_GROUP') });
        const content = details.createDiv({ cls: 'semantix-advanced-content' });

        this.renderTuningCard(content);
        this.renderMaintenanceCard(content);
    }

    private renderEngineCard(containerEl: HTMLElement): void {
        const card = containerEl.createDiv({ cls: 'semantix-settings-card' });
        const header = card.createDiv({ cls: 'semantix-settings-card-header' });
        header.createDiv({ cls: 'semantix-settings-card-title', text: t('SEC_ENGINE_GROUP') });
        header.createSpan({ cls: 'semantix-local-scope-badge', text: t('LOCAL_ONLY_BADGE') });
        card.createDiv({ cls: 'semantix-local-scope-hint', text: t('LOCAL_ONLY_ENGINE_HINT') });

        // 先放模式与模型档位选择，再放依赖该模式的分支配置（逻辑顺序自上而下）
        const modeSetting = new Setting(card)
            .setName(t('BACKEND_MODE_NAME'))
            .setDesc(t('BACKEND_MODE_DESC'));

        const branchSlotEl = card.createDiv({ cls: 'semantix-engine-branch-slot' });

        modeSetting.addDropdown(drop => drop
            .addOption('local', t('BACKEND_MODE_LOCAL'))
            .addOption('remote', t('BACKEND_MODE_REMOTE'))
            .setValue(this.plugin.settings.backendMode)
            .onChange(async (val) => {
                this.plugin.settings.backendMode = val as 'local' | 'remote';
                if (val === 'local') {
                    this.plugin.settings.backendUrl = 'http://127.0.0.1:8000';
                }
                await this.plugin.saveSettings('local');
                this.renderEngineBranch(branchSlotEl);
                this.refreshStatusDisplay();
            }));

        this.renderEngineBranch(branchSlotEl);
    }

    private renderEngineProcessControls(slotEl: HTMLElement): void {
        slotEl.empty();
        const isRunning = this.plugin.serviceManager.isRunning();
        const lastStatus = this.plugin.serviceManager.getLastStatus();
        this.lastEngineProcessSignature = `${isRunning}|${lastStatus}`;

        const manageSetting = new Setting(slotEl)
            .setName(t('ENGINE_MANAGE_NAME'))
            .setDesc(lastStatus || (isRunning ? t('ENGINE_MANAGE_DESC_RUNNING') : t('ENGINE_MANAGE_DESC_STOPPED')));

        if (isRunning) {
            manageSetting.addButton(btn => btn
                .setButtonText(t('BTN_STOP_ENGINE'))
                .onClick(async () => {
                    this.plugin.serviceManager.setUserIntentStopped(true);
                    this.plugin.serviceManager.stop();
                    this.plugin.notify('action', t('NOTICE_ENGINE_STOPPED'), { timeoutMs: 2500 });
                    await this.plugin.checkConnection();
                    this.refreshStatusDisplay();
                }));
        } else {
            manageSetting.addButton(btn => btn
                .setButtonText(t('BTN_START_ENGINE'))
                .setCta()
                .onClick(async () => {
                    btn.setDisabled(true);
                    try {
                        this.plugin.serviceManager.setUserIntentStopped(false);
                        this.plugin.serviceManager.resetHealing();
                        await this.plugin.serviceManager.start({ force: true });
                    } finally {
                        btn.setDisabled(false);
                        this.refreshStatusDisplay();
                    }
                }));
        }

        manageSetting.addButton(btn => btn
            .setButtonText(t('BTN_RESTART_PORT_CLEAN'))
            .onClick(async () => {
                btn.setDisabled(true);
                this.plugin.serviceManager.resetHealing();
                await this.plugin.serviceManager.forceKillAndStart();
                this.refreshStatusDisplay();
            }));
    }

    private renderEngineBranch(slotEl: HTMLElement): void {
        slotEl.empty();
        this.engineProcessSlotEl = null;
        this.backendStatusTextEl = null;
        this.lastEngineProcessSignature = '';

        const isLocal = this.plugin.settings.backendMode === 'local';

        if (isLocal) {
            if (Platform.isDesktop) {
                new Setting(slotEl)
                    .setName(t('MODEL_PROFILE_NAME'))
                    .setDesc(t('MODEL_PROFILE_DESC'))
                    .addDropdown(drop => drop
                        .addOption('auto', t('MODEL_PROFILE_AUTO'))
                        .addOption('gpu_m3', t('MODEL_PROFILE_GPU_M3'))
                        .addOption('cpu_light', t('MODEL_PROFILE_CPU_LIGHT'))
                        .setValue(this.plugin.settings.modelProfile || 'auto')
                        .onChange(async (val) => {
                            this.plugin.settings.modelProfile = val as 'auto' | 'gpu_m3' | 'cpu_light';
                            await this.plugin.saveSettings('local');
                        }));

                new Setting(slotEl)
                    .setName(t('AUTO_START_ENGINE_NAME'))
                    .setDesc(t('AUTO_START_ENGINE_DESC'))
                    .addToggle(toggle => toggle
                        .setValue(this.plugin.settings.autoStartServer)
                        .onChange(async (val) => {
                            this.plugin.settings.autoStartServer = val;
                            await this.plugin.saveSettings('local');
                        }));

                this.engineProcessSlotEl = slotEl.createDiv({ cls: 'semantix-engine-process-slot' });
                this.renderEngineProcessControls(this.engineProcessSlotEl);

                new Setting(slotEl)
                    .setName(t('BACKEND_PATH_NAME'))
                    .setDesc(t('BACKEND_PATH_DESC'))
                    .addText(text => {
                        text.inputEl.addClass('semantix-path-input');
                        text.setPlaceholder(t('BACKEND_PATH_PLACEHOLDER'))
                            .setValue(this.plugin.settings.backendPath)
                            .onChange(async (val) => {
                                this.plugin.settings.backendPath = val;
                                await this.plugin.saveSettings('local');
                                if (this.debounceTimer !== null) window.clearTimeout(this.debounceTimer);
                                this.debounceTimer = window.setTimeout(() => this.validateBackend(val), 800);
                            });
                    });

                this.backendStatusTextEl = slotEl.createDiv({ cls: 'semantix-path-indicator is-hidden' });
                this.updateBackendStatusEl();
            }
        } else {
            new Setting(slotEl)
                .setName(t('BACKEND_URL_NAME'))
                .setDesc(t('BACKEND_URL_DESC'))
                .addText(text => {
                    text.inputEl.addClass('semantix-path-input');
                    text.setPlaceholder(t('BACKEND_URL_PLACEHOLDER'))
                        .setValue(this.plugin.settings.backendUrl)
                        .onChange(async (val) => {
                            this.plugin.settings.backendUrl = val;
                            await this.plugin.saveSettings('local');
                        });
                });

            new Setting(slotEl)
                .setName(t('API_TOKEN_NAME'))
                .setDesc(t('API_TOKEN_DESC'))
                .addText(text => {
                    text.setPlaceholder(t('API_TOKEN_PLACEHOLDER'));
                    text.setValue(this.plugin.settings.apiToken);
                    text.inputEl.type = 'password';
                    text.onChange(async (val) => {
                        this.plugin.settings.apiToken = val;
                        await this.plugin.saveSettings('local');
                    });
                });
        }
    }

    private renderTuningCard(containerEl: HTMLElement): void {
        const card = containerEl.createDiv({ cls: 'semantix-settings-card' });
        const header = card.createDiv({ cls: 'semantix-settings-card-header' });
        header.createDiv({ cls: 'semantix-settings-card-title', text: t('ADVANCED_ALGO_HEADER') });

        const debounceSetting = new Setting(card)
            .setName(t('DEBOUNCE_DEPENDENT_NAME'))
            .setDesc(t('DEBOUNCE_DEPENDENT_DESC'))
            .addSlider(slider => slider
                .setLimits(200, 2000, 50)
                .setValue(this.plugin.settings.debounceDelay || 400)
                .setDynamicTooltip()
                .onChange(async (val) => {
                    this.plugin.settings.debounceDelay = val;
                    await this.plugin.saveSettings('synced');
                }));
        this.debounceSettingEl = debounceSetting.settingEl;
        this.debounceSettingEl.addClass('semantix-setting-dependent');
        this.debounceSettingEl.toggleClass('is-disabled', !(this.plugin.settings.autoTrigger ?? true));

        new Setting(card)
            .setName(t('SYNC_INTERVAL_SEC_NAME'))
            .setDesc(t('SYNC_INTERVAL_SEC_DESC'))
            .addText(text => {
                text.inputEl.type = 'number';
                text.inputEl.min = '5';
                text.inputEl.max = '600';
                text.inputEl.step = '1';
                text.setValue(this.plugin.settings.syncBatchInterval.toString())
                    .onChange(async (val) => {
                        const parsed = Number(val);
                        if (!Number.isInteger(parsed) || parsed < 5 || parsed > 600) {
                            text.inputEl.setCustomValidity(t('SYNC_INTERVAL_INVALID'));
                            text.inputEl.reportValidity();
                            return;
                        }
                        text.inputEl.setCustomValidity('');
                        this.plugin.settings.syncBatchInterval = parsed;
                        await this.plugin.saveSettings('synced');
                    });
            });

        new Setting(card)
            .setName(t('CUSTOM_STOPWORDS_NAME'))
            .setDesc(t('CONTINUOUS_IDF_DESC'))
            .addTextArea(text => text
                .setPlaceholder(t('CUSTOM_STOPWORDS_PLACEHOLDER'))
                .setValue(this.plugin.settings.customStopwords || "")
                .onChange(async (val) => {
                    this.plugin.settings.customStopwords = val;
                    await this.plugin.onSearchSettingChanged('customStopwords');
                }));

        new Setting(card)
            .setName(t('SUPPRESSED_CHIP_TERMS_NAME'))
            .setDesc(t('SUPPRESSED_CHIP_TERMS_DESC'))
            .addTextArea(text => text
                .setPlaceholder(t('SUPPRESSED_CHIP_TERMS_PLACEHOLDER'))
                .setValue(this.plugin.settings.suppressedChipTerms || "")
                .onChange(async (val) => {
                    this.plugin.settings.suppressedChipTerms = val;
                    await this.plugin.onSearchSettingChanged('suppressedChipTerms');
                }));
    }

    private getDiagnosticsDescription(): string {
        const health = this.plugin.apiClient.lastHealthResponse;
        const dimStr = health?.embedding_dim ? `${health.embedding_dim}d` : '';
        const precStr = health?.embedding_precision ? ` ${health.embedding_precision}` : '';
        return [
            `Vault: ${this.plugin.vaultId || 'N/A'}`,
            health ? `Engine: v${health.engine_version || '?'}` : '',
            health ? `API: v${health.api_version || '?'}` : '',
            health ? `Profile: ${health.model_profile || '?'}` : '',
            health ? `Model: ${health.embedding_model || '?'} (${dimStr}${precStr})`.trim() : '',
        ].filter(Boolean).join(' · ');
    }

    private getStorageDescription(): string {
        const size = this.dbMetrics?.db_size_bytes === undefined
            ? t('STATUS_UNKNOWN') : this.formatBytes(this.dbMetrics.db_size_bytes);
        const last = this.formatRelativeTime(this.dbMetrics?.last_maintenance_at);
        const usage = t('STORAGE_USAGE_DESC', { size });
        return last ? `${usage} · ${t('STORAGE_LAST_OPTIMIZED', { time: last })}` : usage;
    }

    private renderMaintenanceCard(containerEl: HTMLElement): void {
        const card = containerEl.createDiv({ cls: 'semantix-settings-card' });
        const header = card.createDiv({ cls: 'semantix-settings-card-header' });
        header.createDiv({ cls: 'semantix-settings-card-title', text: t('SEC_MAINTENANCE_GROUP') });

        this.storageSetting = new Setting(card)
            .setName(t('STORAGE_SIZE_NAME'))
            .setDesc(this.getStorageDescription())
            .addButton(btn => btn
                .setButtonText(t('BTN_OPTIMIZE_STORAGE'))
                .onClick(async () => {
                    btn.setDisabled(true);
                    btn.setButtonText(t('MAINTENANCE_RUNNING'));
                    try {
                        const result = await this.plugin.apiClient.runMaintenanceDetailed(
                            this.plugin.settings.dbRetentionDays,
                            { reclaimNow: true }
                        );
                        if (result && result.status === 'ok') {
                            const freedBytes = Math.max(0, (result.bytes_before ?? 0) - (result.bytes_after ?? 0));
                            let deltaText: string;
                            if (freedBytes > 0) {
                                deltaText = t('MAINTENANCE_FREED', { size: this.formatBytes(freedBytes) });
                            } else if (typeof result.grace_seconds === 'number' && result.grace_seconds > 0) {
                                deltaText = t('MAINTENANCE_ALREADY_OPTIMAL', { seconds: result.grace_seconds });
                            } else {
                                deltaText = t('MAINTENANCE_NO_EXPIRED', { days: this.plugin.settings.dbRetentionDays });
                            }
                            this.plugin.notify('indexing', t('MAINTENANCE_RESULT_DETAIL', { delta: deltaText }), { timeoutMs: 4000 });
                            this.dbMetrics = await this.plugin.apiClient.getMetrics();
                            this.storageSetting?.setDesc(this.getStorageDescription());
                            this.refreshStatusDisplay();
                        } else {
                            this.plugin.notify('indexing', t('MAINTENANCE_FAILED'), { timeoutMs: 4500 });
                        }
                    } finally {
                        btn.setDisabled(false);
                        btn.setButtonText(t('BTN_OPTIMIZE_STORAGE'));
                    }
                }));

        new Setting(card)
            .setName(t('STORAGE_RETENTION_NAME'))
            .setDesc(t('STORAGE_RETENTION_DESC'))
            .addSlider(slider => slider
                .setLimits(1, 30, 1)
                .setValue(this.plugin.settings.dbRetentionDays)
                .setDynamicTooltip()
                .onChange(async (val) => {
                    this.plugin.settings.dbRetentionDays = val;
                    await this.plugin.saveSettings('synced');
                }));

        new Setting(card)
            .setName(t('DEBUG_LOGGING_NAME'))
            .setDesc(t('DEBUG_LOGGING_DESC'))
            .addToggle(toggle => toggle
                .setValue(Boolean(this.plugin.settings.debugLogging))
                .onChange(async (val) => {
                    this.plugin.settings.debugLogging = val;
                    this.plugin.logger?.setDebugEnabled(val);
                    await this.plugin.saveSettings('local');
                }));

        this.diagnosticsSetting = new Setting(card)
            .setName(t('DIAGNOSTICS_NAME'))
            .setDesc(this.getDiagnosticsDescription())
            .addButton(btn => btn
                .setButtonText(t('BTN_COPY_DIAGNOSTIC_REPORT'))
                .onClick(async () => {
                    const report = this.plugin.logger
                        ? this.plugin.logger.buildDiagnosticReport({
                            pluginVersion: this.plugin.manifest?.version,
                            vaultId: this.plugin.vaultId,
                            backendMode: this.plugin.settings.backendMode,
                            backendUrl: this.plugin.settings.backendUrl,
                            enginePhase: this.plugin.getEnginePhase?.(),
                            lastServiceStatus: this.plugin.serviceManager?.getLastStatus?.(),
                            debugLogging: this.plugin.settings.debugLogging,
                            health: this.plugin.apiClient.lastHealthResponse as Record<string, unknown> | null,
                            apiToken: this.plugin.settings.apiToken,
                        })
                        : this.getDiagnosticsDescription();
                    try {
                        await navigator.clipboard.writeText(report);
                        this.plugin.notify('action', t('DIAGNOSTIC_REPORT_COPIED'), { timeoutMs: 2500 });
                    } catch (error) {
                        console.error('Semantix: Could not copy diagnostic report.', error);
                        this.plugin.notify('action', t('DIAGNOSTIC_REPORT_COPY_FAILED'), { timeoutMs: 4000 });
                    }
                }));

        // 危险操作区
        const dangerZone = card.createDiv({ cls: 'semantix-danger-zone' });
        const clearSetting = new Setting(dangerZone)
            .setName(t('DANGER_ZONE_CLEAR_TITLE'))
            .setDesc(t('DANGER_ZONE_CLEAR_DESC'));
        clearSetting.nameEl.addClass('semantix-danger-title');
        clearSetting.addButton(btn => {
            btn.setButtonText(t('ARM_ACTION_CLEAR')).setWarning();
            btn.onClick(() => {
                this.armConfirm(btn, t('ARM_ACTION_CLEAR'), async () => {
                    btn.setDisabled(true);
                    btn.setButtonText(t('REBUILDING'));
                    try {
                        const success = await this.plugin.clearVaultIndex();
                        if (success) {
                            this.plugin.notify('indexing', t('CLEAR_SUCCESS'), { timeoutMs: 3500 });
                            await this.plugin.checkConnection({ silent: true });
                            this.dbMetrics = await this.plugin.apiClient.getMetrics();
                            this.storageSetting?.setDesc(this.getStorageDescription());
                            this.refreshStatusDisplay();
                        } else {
                            this.plugin.notify('indexing', t('CLEAR_FAILED'), { timeoutMs: 4500 });
                        }
                    } finally {
                        btn.setDisabled(false);
                        btn.setButtonText(t('ARM_ACTION_CLEAR'));
                    }
                });
            });
        });
    }
}
