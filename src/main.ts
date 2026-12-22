import { Plugin, Notice, WorkspaceLeaf, TAbstractFile, TFile, MarkdownView, Platform } from 'obsidian';
import {
    SemantixSettings,
    DEFAULT_SETTINGS,
    DEFAULT_LOCAL_SETTINGS,
    LOCAL_SETTING_KEYS,
    SYNCED_SETTING_KEYS,
    SemantixSettingTab
} from "./settings";
import { ApiClient, HealthStatus } from './api/client';
import { IndexDocument } from './api/types';
import { RadarView, RADAR_VIEW_TYPE } from './ui/radar-view';
import { SyncManager } from './core/sync';
import { RadarEngine } from './core/radar';
import { extractTagsFromMetadata } from './core/context';
import { ServiceManager } from './core/service-manager';
import { readIndexDocument, indexBatchWouldOverflow } from './core/index-batch';
import { ExclusionMatcher } from './core/exclusion';
import {
    FileSignature,
    SignatureSnapshots,
    SignatureStore,
    IndexedDbSignatureStore,
    hasAnyLocalSetting,
    loadLocalDeviceSettings,
    saveLocalDeviceSettings,
    pickLocalSettings,
    pickSyncedSettings,
    sanitizeSignatureSnapshots
} from './core/local-storage';
import { getElectronNodeModule } from './utils/node-adapter';
import { t } from './i18n/helpers';

export type { FileSignature };

export type IndexingState = {
    active: boolean;
    current: number;
    total: number;
    label?: string;
};

type SearchSettingsRefresh = boolean;

export default class SemantixPlugin extends Plugin {
    settings: SemantixSettings;
    apiClient: ApiClient;
    syncManager: SyncManager;
    radar: RadarEngine;
    serviceManager: ServiceManager;
    vaultId: string;
    private healthTimer: number | null = null;
    private radarActivation: Promise<void> | null = null;
    private unloaded = false;
    private consolidatingRadar = false;
    private indexingState: IndexingState = { active: false, current: 0, total: 0 };
    private lastConnectionStatus: 'connected' | 'disconnected' | 'syncing' | 'disabled' = 'disabled';
    private isFullIndexing: boolean = false;
    private fullIndexCancelRequested: boolean = false;
    private startupNotice: Notice | null = null;
    private isStartupNoticeCompleted: boolean = false;
    private settingTab: SemantixSettingTab | null = null;
    private statusBarItem: HTMLElement | null = null;
    private connectionCheckId = 0;
    private settingsRefreshPending: SearchSettingsRefresh = false;
    public fileSignatures: Record<string, FileSignature> = {};
    private reconciliationPending = true;
    private indexedPaths = new Set<string>();
    public reconciliationStatus: 'unknown' | 'checking' | 'checked' | 'unavailable' | 'failed' = 'unknown';
    private indexGeneration = 0;
    private signatureKey = '';
    private signatureSnapshots: SignatureSnapshots = {};
    public signatureStore?: SignatureStore;
    private dataSave: Promise<void> = Promise.resolve();
    private syncedDataSave: Promise<void> = Promise.resolve();
    private lastSavedLocalJson = '';
    private lastSavedSyncedJson = '';
    private searchSettingsTimer: number | null = null;
    private cachedExclusionRules: string | null = null;
    private cachedExclusionMatcher: ExclusionMatcher | null = null;
    private cachedExcludedPaths: string[] | null = null;
    private indexedDocCount: number | null = null;
    private lastRerankerStatus: string | null = null;
    public writeCoordinationState: 'idle' | 'full_rebuild' | 'reconciliation' | 'clear' = 'idle';

    async onload() {
        // 1. 加载配置
        this.vaultId = this.computeVaultId();
        await this.loadSettings();

        // 2. 初始化 API Client & Engines
        this.apiClient = new ApiClient(this.settings, this.vaultId);
        this.syncManager = new SyncManager(this);
        this.radar = new RadarEngine(this);
        this.serviceManager = new ServiceManager(this);

        // 2.1 注册状态播报消费者（实现右上角动态 Notice）
        this.serviceManager.setStatusConsumer((msg) => {
            // 如果本轮启动已结束，则不再处理后续杂散日志
            if (this.isStartupNoticeCompleted) return;

            let translatedMsg = msg;
            if (msg.includes("正在唤醒后端服务")) translatedMsg = t('STARTUP_WAKING');
            else if (msg.includes("正在加载语义引擎")) translatedMsg = t('STARTUP_STILL_WAKING');
            else if (msg.includes("启动失败")) translatedMsg = t('STARTUP_FAILED');
            else if (msg.includes("模型下载中")) translatedMsg = msg;

            // 联动：当检测到后端已成功拉起，立即触发一次非阻塞探活，消除 3s 盲等
            if (msg.includes("Uvicorn running on")) {
                void this.checkConnection({ silent: true });
            }

            if (!this.startupNotice) {
                // 创建一个持久化的 Notice (timeout 为 0 表示手动关闭或后续代码关闭)
                this.startupNotice = new Notice(translatedMsg, 0);
            } else {
                this.startupNotice.setMessage(translatedMsg);
            }

            // 如果是结束态，则设置一个较短的延迟后关闭
            const isClosingMsg = msg.includes("✅") || msg.includes("🚀") || msg.includes("❌") || msg.includes("🛑") || msg.includes("就绪");
            if (isClosingMsg) {
                this.isStartupNoticeCompleted = true; // 锁定状态，禁止后续日志复现浮窗
                const noticeToClose = this.startupNotice;
                this.startupNotice = null; 
                window.setTimeout(() => {
                    noticeToClose?.hide();
                }, 4000);
            }
        });

        // 2.1 注册 CodeMirror 扩展（光标活动监听）
        this.registerEditorExtension(this.radar.getCursorActivityExtension());

        // 3. 注册配置面板与底部状态栏
        this.statusBarItem = this.addStatusBarItem();
        this.statusBarItem.addClass('semantix-status-bar-item');

        this.settingTab = new SemantixSettingTab(this.app, this);
        this.addSettingTab(this.settingTab);

        // 4. 注册单一 Semantix Radar 侧栏视图
        this.registerView(
            RADAR_VIEW_TYPE,
            (leaf) => new RadarView(leaf, this)
        );

        // 注册原生悬浮预览源，支持与 Obsidian Page Preview 插件联动
        this.registerHoverLinkSource('semantix', {
            display: t('PLUGIN_NAME'),
            defaultMod: true
        });

        // 5. Ribbon Icon —— 打开 Semantix Radar 视图
        this.addRibbonIcon('radar', t('PLUGIN_NAME'), () => {
            void this.activateRadarView();
        });

        // 6. 全局命令
        this.addCommand({
            id: 'open-sidebar',
            name: `${t('PLUGIN_NAME')}: ${t('CMD_OPEN_SIDEBAR')}`,
            callback: () => {
                void this.activateRadarView();
            }
        });
        this.addCommand({
            id: 'scan-note',
            name: `${t('PLUGIN_NAME')}: ${t('CMD_SCAN_NOTE')}`,
            callback: () => {
                void this.activateRadarView();
                void this.radar.triggerNoteScan();
            }
        });
        this.addCommand({
            id: 'scan-focus',
            name: `${t('PLUGIN_NAME')}: ${t('CMD_SCAN_FOCUS')}`,
            callback: () => {
                void this.activateRadarView();
                void this.radar.triggerFocusScan();
            }
        });
        this.addCommand({
            id: 'focus-search',
            name: `${t('PLUGIN_NAME')}: ${t('CMD_FOCUS_SEARCH')}`,
            callback: () => {
                void this.activateRadarView().then(() => {
                    this.forEachRadarView(view => view.focusSearchInput());
                });
            }
        });

        // 7. 工作区就绪后打开视图、探活并注册文件增量监听
        this.app.workspace.onLayoutReady(() => {
            if (this.unloaded) return;
            this.registerEvent(this.app.workspace.on('layout-change', () => {
                this.consolidateRadarLeaves();
            }));
            void this.activateRadarView();

            // 清空初始队列，防止应用启动扫描期间累积幽灵事件
            this.syncManager.clearQueue();

            // 仓库初始就绪后再注册文件增量变更，彻底规避启动扫描期广播的伪 create 洪泛
            this.registerEvent(this.app.vault.on('modify', (file: TAbstractFile) => {
                this.syncManager.queueUpdate(file);
            }));

            this.registerEvent(this.app.vault.on('create', (file: TAbstractFile) => {
                this.invalidateExcludedPathsCache();
                this.syncManager.queueUpdate(file);
            }));

            this.registerEvent(this.app.vault.on('delete', (file: TAbstractFile) => {
                this.invalidateExcludedPathsCache();
                this.syncManager.queueDelete(file);
            }));

            this.registerEvent(this.app.vault.on('rename', (file: TAbstractFile, oldPath: string) => {
                this.invalidateExcludedPathsCache();
                this.syncManager.queueRename(file, oldPath);
            }));

            // 如果开启了本地自建边车模式，则尝试启动（仅桌面端支持）
            if (Platform.isDesktop && this.settings.backendMode === 'local' && this.settings.autoStartServer) {
                void this.serviceManager.start();
            }
            // 初次自检设为静默，避免启动瞬间的竞态导致误报
            void this.checkConnection({ silent: true });
            this.startHealthTimer();
        });

        // 8. 注册 Radar 事件
        this.registerEvent(this.app.workspace.on('file-open', (file) => {
            this.radar.onFileOpen(file);
        }));

        this.registerEvent(this.app.workspace.on('editor-change', (editor, view) => {
            if (view instanceof MarkdownView) {
                this.radar.onEditorChange(editor, view);
            }
        }));
    }

    /**
     * 打开或聚焦 Radar 视图
     */
    async activateRadarView() {
        if (this.unloaded) return;
        // Layout restoration, commands and ribbon clicks may arrive while setViewState awaits.
        const activation = this.radarActivation ?? this.activateViewByType(RADAR_VIEW_TYPE);
        this.radarActivation = activation;
        try {
            await activation;
        } finally {
            if (this.radarActivation === activation) this.radarActivation = null;
        }
    }

    /**
     * 通用视图激活逻辑：如已存在则聚焦，否则在右侧边栏创建
     */
    private async activateViewByType(viewType: string) {
        const { workspace } = this.app;
        
        let leaf: WorkspaceLeaf | null | undefined = null;
        const leaves = this.getRadarLeaves();

        if (leaves.length > 0) {
            leaf = this.consolidateRadarLeaves();
            if (leaf) await leaf.loadIfDeferred();
            if (this.unloaded) return;
        } else {
            leaf = workspace.getRightLeaf(false);
            if (leaf) {
               await leaf.setViewState({ type: viewType, active: true });
               if (this.unloaded) {
                   leaf.detach();
                   return;
               }
            }
        }

        if (leaf) {
            if ('revealLeaf' in workspace && typeof workspace.revealLeaf === 'function') {
                await workspace.revealLeaf(leaf);
            } else {
                workspace.setActiveLeaf(leaf, { focus: true });
            }
        }
    }

    // Deferred views expose their saved type through getViewState, not their current View.
    private getRadarLeaves(): WorkspaceLeaf[] {
        const leaves: WorkspaceLeaf[] = [];
        this.app.workspace.iterateAllLeaves(leaf => {
            if (leaf.getViewState().type === RADAR_VIEW_TYPE) leaves.push(leaf);
        });
        return leaves;
    }

    private consolidateRadarLeaves(): WorkspaceLeaf | undefined {
        if (this.unloaded || this.consolidatingRadar) return;
        this.consolidatingRadar = true;
        try {
            const leaves = this.getRadarLeaves();
            // Preserve a functioning panel in its current location before a deferred placeholder.
            const retained = leaves.find(leaf => !leaf.isDeferred) ?? leaves[0];
            for (const leaf of leaves) {
                if (leaf !== retained) leaf.detach();
            }
            return retained;
        } finally {
            this.consolidatingRadar = false;
        }
    }

    async checkConnection(options: { silent?: boolean; manual?: boolean } = {}) {
        if (this.unloaded) return;
        const checkId = ++this.connectionCheckId;
        const { silent = false, manual = false } = options;

        // 1. 检查本地边车状态
        if (Platform.isDesktop && this.settings.backendMode === 'local') {
            if (this.serviceManager.isActivating()) {
                this.updateAllViewStatus('syncing');
            } else if (this.serviceManager.isUserStopped()) {
                this.syncManager.setConnectionReady(false);
                this.updateAllViewStatus('disabled');
                this.flushSettingsRefresh();
                return;
            }
        }

        // 2. 探活心跳检测（解耦进程归属与连接可用性，支持外部手动启动的本地引擎）
        const health = await this.apiClient.checkFullHealth();
        if (this.unloaded || checkId !== this.connectionCheckId) return;
        if (Platform.isDesktop && this.settings.backendMode === 'local' && this.serviceManager.isUserStopped()) {
            this.syncManager.setConnectionReady(false);
            this.updateAllViewStatus('disabled');
            this.flushSettingsRefresh();
            return;
        }
        if (health !== HealthStatus.READY) {
            this.indexGeneration++;
            this.reconciliationPending = true;
            this.reconciliationStatus = 'unknown';
            this.lastRerankerStatus = null;
        }
        const requiresRebuild = health === HealthStatus.READY
            && Boolean(this.apiClient.lastHealthResponse?.requires_rebuild);
        this.syncManager.setConnectionReady(health === HealthStatus.READY && !requiresRebuild);
        if (health === HealthStatus.LOADING) {
            this.updateAllViewStatus('syncing');
            this.flushSettingsRefresh();
            return;
        }
        if (health === HealthStatus.ERROR) {
            if (manual || (!silent && this.lastConnectionStatus !== 'disconnected')) {
                new Notice(this.apiClient.lastHealthResponse?.message || t('STARTUP_FAILED'));
            }
            this.updateAllViewStatus('disconnected');
            this.flushSettingsRefresh();
            return;
        }
        const wasConnected = this.lastConnectionStatus === 'connected';
        const prevRerankerStatus = this.lastRerankerStatus;
        const currRerankerStatus = this.apiClient.lastHealthResponse?.reranker_status ?? null;
        if (health === HealthStatus.READY) {
            this.lastRerankerStatus = currRerankerStatus;
        }
        const isConnected = health === HealthStatus.READY;
        if (isConnected) {
            this.serviceManager.onHealthyStable(); // 重置连续失败熔断计数
        }
        const nextStatus = isConnected ? 'connected' : 'disconnected';
        
        // 3. 处理通知逻辑
        if (isConnected) {
            // 情况 A: 连接恢复 (从断连状态转为连接成功)
            if (this.lastConnectionStatus === 'disconnected') {
                new Notice(t('NOTICE_RECOVERED'));
                this.reconciliationPending = true;
            }
            // 情况 B: 手动测试成功 (排除本身已经在连接状态的情形，除非是手动点击)
            else if (manual) {
                this.reconciliationPending = true;
                new Notice(t('NOTICE_HEALTHY'));
            }
            
            // 联动：如果此时启动浮窗还在，说明日志解析可能滞后，强制清理它
            if (this.startupNotice) {
                this.isStartupNoticeCompleted = true;
                const noticeToClose = this.startupNotice;
                this.startupNotice = null;
                noticeToClose.hide();
            }

            // 仅在状态跃迁、手动检查或尚未获取文档计数时查询 /index/status，避免每 30s 静默轮询全表扫描
            if (!wasConnected || manual || this.indexedDocCount === null) {
                const status = await this.apiClient.getIndexStatus();
                if (this.unloaded || checkId !== this.connectionCheckId) return;
                if (status) {
                    this.indexedDocCount = status.total_notes;
                    this.settingTab?.updateIndexSnapshot(status.total_notes, status.last_updated);
                }
            }
        } else {
            // 连接中断时若符合自愈条件，触发自愈机制
            if (Platform.isDesktop && this.settings.backendMode === 'local' && this.settings.autoStartServer && !this.serviceManager.isUserStopped()) {
                this.serviceManager.triggerSelfHealing("心跳无响应");
            }

            // 情况 C: 首次发生断连 (从正常转为异常)
            if (this.lastConnectionStatus === 'connected' && !silent) {
                new Notice(t('NOTICE_DISCONNECTED'));
            }
            // 情况 D: 手动测试失败 (且不是因为 Disabled)
            else if (manual) {
                new Notice(t('NOTICE_DISCONNECTED'));
            }
            // 情况 E: 心跳周期内的持续断连 -> 保持静默
        }

        // 4. 更新 UI 状态
        this.updateAllViewStatus(nextStatus);
        if (isConnected && !requiresRebuild && this.reconciliationPending) void this.reconcileVaultIndex();
        if (isConnected && !requiresRebuild) {
            const rerankerJustReady = (prevRerankerStatus === 'loading' || prevRerankerStatus === 'not_loaded')
                && currRerankerStatus === 'ready';
            this.radar?.maybeAutoHydrateOnReady?.(rerankerJustReady);
        }
        this.flushSettingsRefresh();
    }

    private forEachRadarView(fn: (view: RadarView) => void) {
        for (const leaf of this.app.workspace.getLeavesOfType(RADAR_VIEW_TYPE)) {
            if (leaf.view instanceof RadarView) fn(leaf.view);
        }
    }

    /**
     * 批量更新所有已打开视图的连接状态
     */
    public updateAllViewStatus(status: 'connected' | 'disconnected' | 'syncing' | 'disabled') {
        this.lastConnectionStatus = status; // 同步内部状态标签
        this.forEachRadarView(view => view.updateStatus(status));

        // 同步通知设置面板刷新（如果已打开）
        if (this.settingTab) {
            this.settingTab.refreshStatusDisplay();
        }
    }

    /**
     * 更新并广播索引进度
     */
    public updateIndexingProgress(current: number, total: number, active: boolean = true, label?: string) {
        this.indexingState = { active, current, total, label };
        this.updateAllViewIndexingProgress(this.indexingState);
        if (this.statusBarItem) {
            if (active && total > 0) {
                const pct = Math.min(100, Math.max(0, Math.round((current / total) * 100)));
                const prefix = label === 'sync' ? t('PROGRESS_LABEL_SYNC') : t('PROGRESS_LABEL_INDEX');
                this.statusBarItem.setText(`Semantix: ${prefix} ${pct}% (${current}/${total})`);
            } else {
                this.statusBarItem.setText("");
            }
        }
    }

    public clearIndexingProgress() {
        this.indexingState = { active: false, current: 0, total: 0 };
        this.updateAllViewIndexingProgress(this.indexingState);
        if (this.statusBarItem) {
            this.statusBarItem.setText("");
        }
    }

    public getIndexingState(): IndexingState {
        return this.indexingState;
    }

    /**
     * 获取当前的连接状态
     */
    public getConnectionStatus() {
        return this.lastConnectionStatus;
    }

    public getIndexedDocCount(): number | null {
        return this.indexedDocCount;
    }

    public openSettingsTab(): void {
        try {
            const settingManager = (this.app as unknown as {
                setting?: { open?: () => void; openTabById?: (id: string) => void };
            }).setting;
            settingManager?.open?.();
            settingManager?.openTabById?.(this.manifest?.id || 'semantix');
        } catch {
            // ignore
        }
    }

    private updateAllViewIndexingProgress(state: IndexingState) {
        this.forEachRadarView(view => view.updateIndexingProgress(state));
    }

    public isFullIndexingActive(): boolean {
        return this.isFullIndexing;
    }

    public cancelFullIndexing() {
        if (!this.isFullIndexing) {
            new Notice(t('NOTICE_NO_FULL_INDEX'));
            return;
        }
        this.fullIndexCancelRequested = true;
        new Notice(t('NOTICE_CANCEL_INDEX_REQUESTED'));
    }

    public async startFullIndexing(options?: { skipConfirm?: boolean; allowSchemaRecreate?: boolean }) {
        if (this.writeCoordinationState !== 'idle') {
            new Notice(t('NOTICE_INDEX_BUSY'));
            return;
        }
        this.writeCoordinationState = 'full_rebuild';
        this.isFullIndexing = true;
        this.fullIndexCancelRequested = false;
        this.reconciliationStatus = 'checking';
        const identity = this.getIndexIdentity();
        const current = () => identity === this.getIndexIdentity() && !this.unloaded;
        const failedPaths: string[] = [];
        let completed = false;
        let canceled = false;
        let total = 0;
        let dirtyPersistCount = 0;
        try {
            await this.syncManager.pause();
            if (!current() || !await this.apiClient.checkHealth()) throw new Error('后端未连接或连接已变更');
            if (this.apiClient.lastHealthResponse?.requires_rebuild) {
                if (!options?.allowSchemaRecreate) {
                    throw new Error(t('REBUILD_SCHEMA_WARNING'));
                }
                if (!this.apiClient.supportsSchemaRecreate()) {
                    throw new Error('当前后端版本不支持表结构重构，请先更新 Engine 后重试');
                }
                const recreated = await this.apiClient.recreateSchema();
                if (!current()) throw new Error('索引连接已变更');
                if (!recreated) throw new Error('底层向量表重构失败，请检查后端日志');
                this.fileSignatures = {};
                this.indexedPaths.clear();
                this.signatureSnapshots[this.signatureKey] = this.fileSignatures;
                this.indexedDocCount = 0;
                this.invalidateExcludedPathsCache();
                if (!await this.apiClient.checkHealth()) throw new Error('表结构重构后后端健康检查失败');
            }
            const indexedPaths = await this.apiClient.getIndexedPaths();
            if (!current()) throw new Error('索引连接已变更');
            if (indexedPaths === null) throw new Error('无法获取完整索引路径清单，请更新或检查 Engine 后重试');
            this.indexedPaths = new Set(indexedPaths);
            const files = this.app.vault.getMarkdownFiles().filter(file => !this.syncManager.isExcludedPath(file.path));
            total = files.length;
            let processed = 0;
            let batch: IndexDocument[] = [];
            const flush = async () => {
                if (!current()) throw new Error('索引连接已变更');
                const eligible = batch.filter(doc => !this.syncManager.isExcludedPath(doc.path));
                batch = [];
                if (!eligible.length) return;
                const response = await this.apiClient.indexBatch({ documents: eligible });
                if (!current()) throw new Error('索引连接已变更');
                if (!response || response.status !== 'success') throw new Error('批次提交失败');
                const failed = new Set(response.failed_paths || []);
                failedPaths.push(...failed);
                dirtyPersistCount++;
                const shouldPersistNow = dirtyPersistCount >= 4;
                if (shouldPersistNow) dirtyPersistCount = 0;
                this.onPathsIndexed(eligible.filter(doc => !failed.has(doc.path)), !shouldPersistNow);
            };
            for (const file of files) {
                if (!current()) throw new Error('索引连接已变更');
                if (this.fullIndexCancelRequested) { canceled = true; break; }
                if (!this.syncManager.isExcludedPath(file.path)) {
                    let doc: IndexDocument | null = null;
                    try { doc = await readIndexDocument(this, file); }
                    catch (error) {
                        failedPaths.push(file.path);
                        console.warn('Semantix: Full-index document read failed.', error);
                    }
                    if (doc) {
                        if (indexBatchWouldOverflow(batch, doc)) await flush();
                        batch.push(doc);
                    }
                }
                this.updateIndexingProgress(++processed, total, true, 'full');
                if (processed % 5 === 0) await new Promise<void>(resolve => {
                    const win = window as Window & { requestIdleCallback?: (cb: () => void) => void };
                    if (win.requestIdleCallback) win.requestIdleCallback(resolve);
                    else window.setTimeout(resolve, 0);
                });
            }
            if (this.fullIndexCancelRequested) canceled = true;
            if (!canceled) {
                await flush();
                // Enumerate again after updates: newer create/rename events must not be deleted by an old snapshot.
                const eligiblePaths = new Set(this.app.vault.getMarkdownFiles()
                    .filter(file => !this.syncManager.isExcludedPath(file.path)).map(file => file.path));
                const obsolete = indexedPaths.filter(path => !eligiblePaths.has(path));
                for (let offset = 0; offset < obsolete.length; offset += 25) {
                    if (!current()) throw new Error('索引连接已变更');
                    if (this.fullIndexCancelRequested) { canceled = true; break; }
                    const paths = obsolete.slice(offset, offset + 25).filter(path => {
                        const file = this.app.vault.getAbstractFileByPath(path);
                        return !(file instanceof TFile) || this.syncManager.isExcludedPath(path);
                    });
                    if (!paths.length) continue;
                    const deleted = await this.apiClient.indexDelete({ vault_id: this.vaultId, paths });
                    if (!current()) throw new Error('索引连接已变更');
                    if (!deleted || deleted.status !== 'success') throw new Error('旧索引路径清理失败');
                    this.onPathsDeleted(paths);
                }
                if (!canceled) {
                    const ftsReady = await this.apiClient.rebuildFtsIndex();
                    if (!current()) throw new Error('索引连接已变更');
                    if (!ftsReady) throw new Error('全文索引构建失败');
                    completed = true;
                    this.reconciliationPending = false;
                    if (dirtyPersistCount > 0) {
                        dirtyPersistCount = 0;
                        this.persistIndexState();
                    }
                    await this.dataSave;
                    this.indexedDocCount = this.indexedPaths.size;
                    this.reconciliationStatus = 'checked';
                }
            }
            if (completed) new Notice(failedPaths.length
                ? t('NOTICE_INDEX_PARTIAL', { failed: failedPaths.length })
                : t('NOTICE_INDEX_COMPLETE', { total }));
            else new Notice(t('NOTICE_INDEX_CANCELLED'));
        } catch (error) {
            this.reconciliationStatus = 'failed';
            console.error('Semantix: Full indexing incomplete.', error);
            new Notice(t('NOTICE_INDEX_INCOMPLETE', { reason: error instanceof Error ? error.message : String(error) }));
        } finally {
            if (dirtyPersistCount > 0) {
                dirtyPersistCount = 0;
                this.persistIndexState();
            }
            for (const path of failedPaths) {
                const file = this.app.vault.getAbstractFileByPath(path);
                if (file instanceof TFile) this.syncManager.queueUpdate(file);
            }
            if (!completed && this.reconciliationStatus === 'checking') this.reconciliationStatus = 'unknown';
            this.isFullIndexing = false;
            this.fullIndexCancelRequested = false;
            this.writeCoordinationState = 'idle';
            this.clearIndexingProgress();
            this.syncManager.resume();
            await this.checkConnection();
            if (completed && this.radar) void this.radar.refreshCurrentScope();
        }
    }

    onunload() {
        this.unloaded = true;
        this.indexGeneration++;
        if (this.searchSettingsTimer !== null) window.clearTimeout(this.searchSettingsTimer);
        this.radar?.cancelDebounceTimers();
        this.syncManager.setConnectionReady(false);
        this.syncManager.clearTimer();
        this.clearHealthTimer();
        this.serviceManager.stop();
    }

    private getSignatureStore(): SignatureStore {
        if (!this.signatureStore) {
            this.signatureStore = new IndexedDbSignatureStore();
        }
        return this.signatureStore;
    }

    private isForeignLegacyLocalConfig(saved: Record<string, unknown>): boolean {
        const mode = saved.backendMode === 'remote' ? 'remote' : 'local';
        if (mode !== 'local') return false;
        const backendPath = typeof saved.backendPath === 'string' ? saved.backendPath.trim() : '';
        if (!backendPath) return false;
        const fsMod = getElectronNodeModule<{ existsSync: (path: string) => boolean }>('fs');
        if (!fsMod || typeof fsMod.existsSync !== 'function') return false;
        try {
            return !fsMod.existsSync(backendPath);
        } catch {
            return false;
        }
    }

    async loadSettings() {
        const raw = (await this.loadData()) as Record<string, unknown> | null;
        const saved = (
            raw?.settings && typeof raw.settings === 'object' && !Array.isArray(raw.settings)
                ? raw.settings
                : raw || {}
        ) as Record<string, unknown>;

        this.settings = { ...DEFAULT_SETTINGS };

        // 1. 共享设置：始终从 data.json 加载
        for (const key of SYNCED_SETTING_KEYS) {
            if (saved[key] !== undefined) Object.assign(this.settings, { [key]: saved[key] });
        }
        this.settings.dbRetentionDays = Math.max(1, this.settings.dbRetentionDays);

        // 2. 本机设置：从 Obsidian 本机存储加载；首次升级时按需迁移旧 data.json
        const localStored = loadLocalDeviceSettings(this.app);
        const hasLegacyLocal = hasAnyLocalSetting(saved);
        let isForeignLegacy = false;
        let shouldPersistLocal = false;
        let shouldCleanupLegacyData = false;

        if (localStored !== null) {
            for (const key of LOCAL_SETTING_KEYS) {
                if (localStored[key] !== undefined) Object.assign(this.settings, { [key]: localStored[key] });
            }
        } else if (hasLegacyLocal) {
            isForeignLegacy = this.isForeignLegacyLocalConfig(saved);
            if (isForeignLegacy) {
                // 另一台设备尚未升级同步过来的旧配置：本机使用安全默认值，且不破坏远端旧设备的 data.json
                Object.assign(this.settings, DEFAULT_LOCAL_SETTINGS);
                shouldPersistLocal = true;
            } else {
                for (const key of LOCAL_SETTING_KEYS) {
                    if (saved[key] !== undefined) Object.assign(this.settings, { [key]: saved[key] });
                }
                shouldPersistLocal = true;
                shouldCleanupLegacyData = true;
            }
        } else {
            shouldPersistLocal = true;
        }

        // 3. 索引签名：从本机 IndexedDB 加载；首次升级时迁移当前 vaultId 的旧签名
        this.signatureSnapshots = {};
        const storedSignatures = await this.getSignatureStore().load(this.vaultId);
        let shouldPersistSignatures = false;
        if (storedSignatures !== null) {
            this.signatureSnapshots = storedSignatures;
        } else if (raw?.indexSignatures !== undefined) {
            const legacySnapshots = sanitizeSignatureSnapshots(raw.indexSignatures, this.vaultId);
            if (legacySnapshots) {
                this.signatureSnapshots = legacySnapshots;
                shouldPersistSignatures = true;
            }
            if (!isForeignLegacy) {
                shouldCleanupLegacyData = true;
            }
        }

        // Windows IPv6 fallback avoidance: normalize local localhost -> 127.0.0.1 while preserving signature snapshots.
        if (this.settings.backendMode === 'local' && /^http:\/\/localhost(:\d+)?\/?$/i.test(this.settings.backendUrl)) {
            const oldUrl = this.settings.backendUrl.replace(/\/$/, '');
            const newUrl = oldUrl.replace(/^http:\/\/localhost/i, 'http://127.0.0.1');
            const oldKey = ['local', oldUrl, this.vaultId].join('\0');
            const newKey = ['local', newUrl, this.vaultId].join('\0');
            if (this.signatureSnapshots[oldKey] && !this.signatureSnapshots[newKey]) {
                this.signatureSnapshots[newKey] = this.signatureSnapshots[oldKey];
                delete this.signatureSnapshots[oldKey];
                shouldPersistSignatures = true;
            }
            this.settings.backendUrl = newUrl;
            shouldPersistLocal = true;
        }

        this.signatureKey = '';
        this.selectSignatureSnapshot();

        if (shouldPersistLocal) {
            saveLocalDeviceSettings(this.app, this.settings);
        }
        if (shouldPersistSignatures) {
            try {
                await this.saveIndexSignatures();
            } catch (error) {
                console.warn('Semantix: Could not migrate index signatures to local IndexedDB.', error);
            }
        }
        if (shouldCleanupLegacyData) {
            try {
                await this.saveSyncedSettings();
            } catch (error) {
                console.warn('Semantix: Could not clean migrated local settings from data.json.', error);
            }
        }

        this.lastSavedLocalJson = JSON.stringify(pickLocalSettings(this.settings));
        this.lastSavedSyncedJson = JSON.stringify(pickSyncedSettings(this.settings));
    }

    private indexEndpointKey(): string {
        return [this.settings.backendMode, this.settings.backendUrl.replace(/\/$/, ''), this.vaultId].join('\0');
    }

    public getIndexIdentity(): string {
        return [this.indexEndpointKey(), this.settings.apiToken, this.indexGeneration].join('\0');
    }

    private selectSignatureSnapshot(): void {
        const key = this.indexEndpointKey();
        if (this.signatureKey === key) return;
        this.signatureKey = key;
        this.fileSignatures = this.signatureSnapshots[key] || {};
        this.signatureSnapshots[key] = this.fileSignatures;
        this.indexedPaths = new Set();
        this.indexedDocCount = null;
        this.invalidateExcludedPathsCache();
        this.reconciliationPending = true;
        this.reconciliationStatus = 'unknown';
        this.indexGeneration++;
        this.radar?.invalidateForSettingsChange();
        this.syncManager?.setConnectionReady(false);
    }

    public saveIndexSignatures(): Promise<void> {
        this.signatureSnapshots[this.signatureKey] = this.fileSignatures;
        const snapshot = JSON.parse(JSON.stringify(this.signatureSnapshots)) as SignatureSnapshots;
        const save = this.dataSave.catch(() => undefined).then(() =>
            this.getSignatureStore().save(this.vaultId, snapshot)
        );
        this.dataSave = save;
        return save;
    }

    public saveSyncedSettings(): Promise<void> {
        const payload = JSON.parse(JSON.stringify(pickSyncedSettings(this.settings))) as Record<string, unknown>;
        const serialized = JSON.stringify(payload);
        const save = this.syncedDataSave.catch(() => undefined).then(async () => {
            await this.saveData(payload);
            this.lastSavedSyncedJson = serialized;
        });
        this.syncedDataSave = save;
        return save;
    }

    public savePluginData(): Promise<void> {
        return this.saveIndexSignatures();
    }

    private persistIndexState(): void {
        void this.saveIndexSignatures().catch(error => {
            this.reconciliationStatus = 'failed';
            console.error('Semantix: Could not persist successful index signatures.', error);
            new Notice(t('NOTICE_SYNC_PERSIST_FAILED'));
        });
    }

    async saveSettings(scope: 'all' | 'local' | 'synced' = 'all') {
        this.selectSignatureSnapshot();
        const localJson = JSON.stringify(pickLocalSettings(this.settings));
        const syncedJson = JSON.stringify(pickSyncedSettings(this.settings));

        if (scope === 'local' || (scope === 'all' && localJson !== this.lastSavedLocalJson)) {
            saveLocalDeviceSettings(this.app, this.settings);
            this.lastSavedLocalJson = localJson;
        }
        if (scope === 'synced' || (scope === 'all' && syncedJson !== this.lastSavedSyncedJson)) {
            await this.saveSyncedSettings();
        }
        // 通知 apiClient 更新配置 URL
        this.apiClient.updateSettings(this.settings, this.vaultId);
        // 配置更新后立即重新探活
        void this.checkConnection();
        this.startHealthTimer();
        // 更新防抖设置
        if (this.radar) {
            this.radar.setupDebounce();
        }
    }

    public queueSettingsRefresh(): void {
        this.settingsRefreshPending = true;
    }

    private flushSettingsRefresh(): void {
        if (!this.settingsRefreshPending) return;
        this.settingsRefreshPending = false;
        if (this.radar) void this.radar.refreshCurrentScope();
    }

    public async addExclusionRule(path: string): Promise<void> {
        const trimmed = path.trim();
        if (!trimmed) return;
        const lines = (this.settings.exclusionRules || '')
            .split('\n')
            .map(s => s.trim())
            .filter(Boolean);
        if (!lines.includes(trimmed)) {
            lines.push(trimmed);
            this.settings.exclusionRules = lines.join('\n');
        }
        new Notice(t('CARD_IGNORED_NOTICE', { path: trimmed }));
        await this.onSearchSettingChanged('exclusionRules');
    }


    public invalidateExcludedPathsCache(): void {
        this.cachedExcludedPaths = null;
    }

    public getExclusionMatcher(): ExclusionMatcher {
        const rules = this.settings.exclusionRules || '';
        if (this.cachedExclusionRules !== rules || !this.cachedExclusionMatcher) {
            this.cachedExclusionRules = rules;
            this.cachedExclusionMatcher = new ExclusionMatcher(rules);
            this.cachedExcludedPaths = null;
        }
        return this.cachedExclusionMatcher;
    }

    public getExcludedPathsForQuery(): string[] {
        if (!(this.settings.exclusionRules || '').trim()) return [];
        const matcher = this.getExclusionMatcher();
        if (this.cachedExcludedPaths !== null) return this.cachedExcludedPaths;
        const knownPaths = new Set<string>();
        for (const f of this.app.vault.getMarkdownFiles()) {
            knownPaths.add(f.path);
        }
        for (const p of Object.keys(this.fileSignatures)) {
            knownPaths.add(p);
        }
        for (const p of this.indexedPaths) {
            knownPaths.add(p);
        }
        this.cachedExcludedPaths = matcher.expandToPaths(knownPaths);
        return this.cachedExcludedPaths;
    }

    public onPathsIndexed(documents: IndexDocument[], deferPersist: boolean = false): void {
        for (const doc of documents) {
            if (doc.sourceSignature) this.fileSignatures[doc.path] = { ...doc.sourceSignature };
            if (doc.text) this.indexedPaths.add(doc.path);
            else this.indexedPaths.delete(doc.path);
        }
        this.invalidateExcludedPathsCache();
        this.radar?.invalidateResultCache?.();
        if (this.indexedDocCount !== null) {
            this.indexedDocCount = Math.max(this.indexedDocCount, this.indexedPaths.size);
        }
        if (!deferPersist) this.persistIndexState();
    }

    public onPathsDeleted(paths: string[], deferPersist: boolean = false): void {
        const deleted = new Set(paths);
        for (const path of paths) {
            delete this.fileSignatures[path];
            this.indexedPaths.delete(path);
        }
        this.invalidateExcludedPathsCache();
        this.radar?.invalidateResultCache?.();
        this.forEachRadarView(view => view.filterExcludedCards(path => deleted.has(path)));
        if (!deferPersist) this.persistIndexState();
    }

    public async clearVaultIndex(): Promise<boolean> {
        if (this.writeCoordinationState !== 'idle') {
            new Notice(t('NOTICE_CLEAR_BUSY'));
            return false;
        }
        this.writeCoordinationState = 'clear';
        const identity = this.getIndexIdentity();
        try {
            await this.syncManager.pause();
            if (identity !== this.getIndexIdentity() || this.unloaded) return false;
            const boundary = this.syncManager.getCurrentRevision();
            const success = await this.apiClient.clearIndex(this.vaultId);
            if (!success || identity !== this.getIndexIdentity() || this.unloaded) return false;
            this.syncManager.dropWorkBefore(boundary);
            this.fileSignatures = {};
            this.indexedPaths.clear();
            this.indexedDocCount = 0;
            this.invalidateExcludedPathsCache();
            this.radar?.invalidateResultCache?.();
            this.signatureSnapshots[this.signatureKey] = this.fileSignatures;
            // A deliberate clear stays clear until later file events or explicit rebuild.
            this.reconciliationPending = false;
            this.reconciliationStatus = 'checked';
            this.radar.onFileOpen(null);
            this.forEachRadarView(view => view.refreshStateBanner?.());
            try { await this.saveIndexSignatures(); }
            catch (error) {
                this.reconciliationStatus = 'failed';
                console.error('Semantix: Index was cleared but sync record persistence failed.', error);
                new Notice(t('NOTICE_CLEAR_PERSIST_FAILED'));
            }
            return true;
        } finally {
            this.writeCoordinationState = 'idle';
            this.syncManager.resume();
        }
    }

    public async reconcileVaultIndex(): Promise<void> {
        if (this.unloaded || this.writeCoordinationState !== 'idle' || this.getConnectionStatus() !== 'connected') return;
        this.writeCoordinationState = 'reconciliation';
        this.reconciliationPending = false;
        this.reconciliationStatus = 'checking';
        const identity = this.getIndexIdentity();
        try {
            await this.syncManager.pause();
            if (identity !== this.getIndexIdentity() || this.unloaded) return;
            if (!this.apiClient.supportsIndexedPaths()) {
                this.reconciliationStatus = 'unavailable';
                return;
            }
            const paths = await this.apiClient.getIndexedPaths();
            if (identity !== this.getIndexIdentity() || this.unloaded) return;
            if (paths === null) {
                this.reconciliationStatus = 'failed';
                return;
            }
            this.indexedPaths = new Set(paths);
            this.indexedDocCount = this.indexedPaths.size;
            this.invalidateExcludedPathsCache();
            this.forEachRadarView(view => view.refreshStateBanner?.());
            const files = this.app.vault.getMarkdownFiles();
            const validPaths = new Set(files.filter(file => !this.syncManager.isExcludedPath(file.path)).map(file => file.path));
            const deletes = paths.filter(path => !validPaths.has(path));
            const updates = files.filter(file => {
                if (!validPaths.has(file.path)) return false;
                const signature = this.fileSignatures[file.path];
                return !this.indexedPaths.has(file.path) || !signature
                    || signature.mtime !== file.stat.mtime || signature.size !== file.stat.size;
            });
            this.syncManager.dropNewlyExcludedUpdates();
            this.syncManager.queueReconciliation(updates, deletes);
            this.reconciliationStatus = 'checked';
        } catch (error) {
            this.reconciliationStatus = 'failed';
            console.error('Semantix: Vault index reconciliation failed.', error);
        } finally {
            this.writeCoordinationState = 'idle';
            this.syncManager.resume();
            this.settingTab?.refreshStatusDisplay();
        }
    }

    public async onSearchSettingChanged(settingKey?: string): Promise<void> {
        this.radar.invalidateForSettingsChange();
        this.radar.cancelDebounceTimers();
        if (settingKey === 'exclusionRules') {
            const matcher = this.getExclusionMatcher();
            this.forEachRadarView(view => view.filterExcludedCards(path => matcher.isExcluded(path)));
            this.syncManager.dropNewlyExcludedUpdates();
            this.indexGeneration++;
            this.reconciliationPending = true;
            this.reconciliationStatus = 'unknown';
        }
        if (this.searchSettingsTimer !== null) window.clearTimeout(this.searchSettingsTimer);
        // Invalidate immediately, then coalesce text/slider input before health preparation and refresh.
        this.searchSettingsTimer = window.setTimeout(() => {
            this.searchSettingsTimer = null;
            this.queueSettingsRefresh();
            void this.saveSettings('synced').then(() => this.flushSettingsRefresh()).catch(error => {
                console.error('Semantix: Could not apply search settings.', error);
                new Notice(t('NOTICE_SEARCH_SETTINGS_FAILED'));
            });
        }, 250);
    }

    private startHealthTimer() {
        if (this.healthTimer !== null) return;
        this.healthTimer = window.setInterval(() => {
            void this.checkConnection({ silent: true });
        }, 30000);
    }

    private clearHealthTimer() {
        if (this.healthTimer !== null) {
            window.clearInterval(this.healthTimer);
            this.healthTimer = null;
        }
    }

    /**
     * 重置启动通知状态，允许在手动重启时重新显示启动浮窗
     */
    public resetStartupNotice() {
        this.isStartupNoticeCompleted = false;
        if (this.startupNotice) {
            this.startupNotice.hide();
            this.startupNotice = null;
        }
    }

    private computeVaultId(): string {
        const vaultName = this.app.vault.getName();
        const adapter = this.app.vault.adapter as { getBasePath?: () => string };
        const basePath = typeof adapter.getBasePath === 'function' ? adapter.getBasePath() : '';
        const raw = `${vaultName}:${basePath}`;
        return this.hashString(raw);
    }

    private hashString(input: string): string {
        // FNV-1a 32-bit
        let hash = 2166136261;
        for (let i = 0; i < input.length; i++) {
            hash ^= input.charCodeAt(i);
            hash = Math.imul(hash, 16777619);
        }
        return (hash >>> 0).toString(16);
    }

    /**
     * 核心：提取笔记的元数据上下文 (Tags & Links)
     */
    public getFileContext(file: TAbstractFile): { tags: string[], links: string[] } {
        let tags: string[] = [];
        const links: string[] = [];

        if (file instanceof TFile) {
            const cache = this.app.metadataCache.getFileCache(file);
            if (cache) {
                tags = extractTagsFromMetadata(cache);

                // 提取出链 (Outlinks)：优先从 resolvedLinks 获取规范路径，回退 cache.links
                const resolved = this.app.metadataCache.resolvedLinks?.[file.path];
                if (resolved) {
                    Object.keys(resolved).forEach(targetPath => {
                        if (targetPath) links.push(targetPath);
                    });
                }
                if (cache.links) {
                    cache.links.forEach(l => {
                        const linkPath = l.link.split('#')[0];
                        if (linkPath) {
                            const dest = this.app.metadataCache.getFirstLinkpathDest(linkPath, file.path);
                            links.push(dest ? dest.path : linkPath);
                        }
                    });
                }
            }
        }

        return {
            tags,
            links: [...new Set(links)]
        };
    }
}
