import { Editor, MarkdownView, TFile, debounce, Debouncer } from 'obsidian';
import { ViewPlugin, ViewUpdate } from '@codemirror/view';
import type { Extension } from '@codemirror/state';
import SemantixPlugin from '../main';
import { t } from '../i18n/helpers';
import { RADAR_VIEW_TYPE, RadarView } from '../ui/radar-view';
import { ContextEngine, ContextSnapshot } from './context';
import { loadChipDismissCounts, saveChipDismissCounts } from './local-storage';
import { QueryChangeGate } from './query-gate';
import { RadarResultCache } from './result-cache';
import { ResultStabilizer } from './result-stabilizer';
import { groupNoteQueries, mergeNoteResults, splitNoteQueries } from './note-scan';

import { NoteScanRequest, RadarCardItem, RadarSearchRequest, RadarSearchResponse } from '../api/types';

export class RadarEngine {
    plugin: SemantixPlugin;
    private contextEngine: ContextEngine;
    private queryGate: QueryChangeGate;
    private resultCache: RadarResultCache;
    private stabilizer: ResultStabilizer;

    private currentSearchId: number = 0;
    private activeSearch: { id: number; scope: string | undefined } | null = null;
    private lastRenderedScope: string | undefined;
    private refreshScopeAfterSettingsChange: string | undefined;
    private requestInFlight: Promise<RadarSearchResponse | null> | null = null;
    private cursorActivityTimer: number | null = null;
    private activeSearchTimer: number | null = null;
    private activeSearchQuery: string = '';
    private sessionExcludedTerms: string[] = [];
    private lastResponseHadDegradedReranker: boolean = false;
    public debouncedSearch: Debouncer<[], void>;

    constructor(plugin: SemantixPlugin) {
        this.plugin = plugin;
        this.contextEngine = new ContextEngine();
        this.queryGate = new QueryChangeGate();
        this.resultCache = new RadarResultCache();
        this.stabilizer = new ResultStabilizer();
        this.setupDebounce();
    }

    public invalidateResultCache(): void {
        this.resultCache.invalidate();
    }

    private shouldUseProgressiveTwoStage(rankingMode: string): boolean {
        if (rankingMode === 'fast') return false;
        const health = this.plugin.apiClient.lastHealthResponse;
        return health?.hardware?.acceleration === 'none';
    }

    private buildResultCacheKey(parts: Array<string | number | undefined>): string {
        return `${this.resultCache.getRevision()}\0${parts.map(p => (p === undefined ? '' : String(p))).join('\0')}`;
    }

    public isInActiveSearch(): boolean {
        return this.activeSearchQuery.trim().length > 0;
    }

    public getActiveSearchQuery(): string {
        return this.activeSearchQuery;
    }

    public setupDebounce() {
        this.cancelDebounceTimers();
        const delay = this.plugin.settings.debounceDelay || 400;
        this.debouncedSearch = debounce(
            () => { void this.handleFocusTrigger(false); },
            delay,
            false
        );
    }

    public cancelDebounceTimers(): void {
        if (this.cursorActivityTimer !== null) {
            window.clearTimeout(this.cursorActivityTimer);
            this.cursorActivityTimer = null;
        }
        if (this.activeSearchTimer !== null) {
            window.clearTimeout(this.activeSearchTimer);
            this.activeSearchTimer = null;
        }
        this.debouncedSearch?.cancel();
    }

    public onAutoTriggerDisabled(): void {
        this.cancelDebounceTimers();
        if (this.activeSearch?.scope !== 'note' && !this.isInActiveSearch()) {
            this.invalidateActiveSearch();
        }
    }

    public getCursorActivityExtension(): Extension {
        const onCursorActivity = () => this.onCursorActivity();
        return ViewPlugin.fromClass(class {
            update(update: ViewUpdate) {
                if (update.selectionSet && !update.docChanged) {
                    onCursorActivity();
                }
            }
        });
    }

    private getCurrentMarkdownView(): MarkdownView | null {
        const workspace = this.plugin.app.workspace;
        const active = workspace.getActiveViewOfType(MarkdownView);
        if (active?.file) return active;
        const file = workspace.getActiveFile();
        if (!file) return null;
        const leaf = workspace.getLeavesOfType('markdown')
            .find(candidate => candidate.view instanceof MarkdownView && candidate.view.file?.path === file.path);
        return leaf?.view instanceof MarkdownView ? leaf.view : null;
    }

    private parseTermList(raw: string | undefined): string[] {
        return (raw || '').split(/[\s,，]+/).map(item => item.trim()).filter(Boolean);
    }

    private getConfiguredStopwords(): string[] {
        return this.parseTermList(this.plugin.settings.customStopwords);
    }

    private getEffectiveStopwords(): string[] {
        const configured = this.getConfiguredStopwords();
        if (!this.sessionExcludedTerms.length) return configured;
        return [...new Set([...configured, ...this.sessionExcludedTerms])];
    }

    private getSuppressedDisplayTerms(): string[] {
        const configured = this.parseTermList(this.plugin.settings.suppressedChipTerms);
        if (!this.sessionExcludedTerms.length) return configured;
        return [...new Set([...configured, ...this.sessionExcludedTerms])];
    }

    private promoteSuppressedChipTerm(term: string): void {
        const existing = this.parseTermList(this.plugin.settings.suppressedChipTerms);
        const lower = term.toLowerCase();
        if (!existing.some(item => item.toLowerCase() === lower)) {
            existing.push(term);
            this.plugin.settings.suppressedChipTerms = existing.join(', ');
            void this.plugin.saveSettings?.('synced');
            const msg = t('CHIP_SUPPRESSED_PERMANENT_NOTICE', { term });
            this.plugin.notify('action', msg, { timeoutMs: 3000 });
        }
    }

    public onFileOpen(file: TFile | null): void {
        // Keep active search results stable when user clicks a search result to open it.
        if (this.isInActiveSearch()) {
            return;
        }
        this.cancelDebounceTimers();
        this.currentSearchId++;
        this.activeSearch = null;
        this.lastRenderedScope = undefined;
        this.lastResponseHadDegradedReranker = false;
        this.refreshScopeAfterSettingsChange = undefined;
        this.sessionExcludedTerms = [];
        this.clearLoading();
        this.queryGate.reset();
        this.contextEngine.reset();
        this.stabilizer.resetAll();

        if (!file || file.extension !== 'md') {
            this.forEachView(view => view.resetForContext());
            return;
        }

        this.forEachView(view => {
            if (typeof view.markStaleForFileSwitch === 'function') view.markStaleForFileSwitch();
            else view.resetForContext();
        });

        // 切换笔记时让渡微任务与渲染帧，确保 Obsidian 核心完成编辑器挂载与焦点初始化
        window.setTimeout(() => {
            if (this.isInActiveSearch()) return;
            const activeView = this.getCurrentMarkdownView();
            if (activeView && activeView.file && activeView.file.path === file.path) {
                void this.handleFocusTrigger(true);
            }
        }, 120);
    }

    private invalidateActiveSearch(): void {
        if (!this.activeSearch) return;
        const wasNoteScan = this.activeSearch.scope === 'note';
        this.currentSearchId++;
        this.activeSearch = null;
        this.queryGate.reset();
        this.clearLoading();
        if (wasNoteScan) {
            this.forEachView(view => view.showScanCancelled());
        }
    }

    public onEditorChange(_editor: Editor, view: MarkdownView): void {
        if (this.isInActiveSearch()) return;
        if (view !== this.getCurrentMarkdownView()) return;
        if (this.cursorActivityTimer !== null) {
            window.clearTimeout(this.cursorActivityTimer);
            this.cursorActivityTimer = null;
        }
        this.invalidateActiveSearch();
        if (this.plugin.settings.autoTrigger === false) {
            this.cancelDebounceTimers();
            return;
        }
        this.debouncedSearch();
    }

    public onCursorActivity(): void {
        if (this.isInActiveSearch()) return;
        const view = this.getCurrentMarkdownView();
        if (!view || !view.file) return;
        if (this.activeSearch?.scope === 'note') return;
        this.invalidateActiveSearch();
        if (this.plugin.settings.autoTrigger === false) {
            this.cancelDebounceTimers();
            return;
        }

        if (this.cursorActivityTimer !== null) {
            window.clearTimeout(this.cursorActivityTimer);
        }

        this.cursorActivityTimer = window.setTimeout(() => {
            void this.handleFocusTrigger(false);
        }, 300);
    }

    /**
     * 侧栏主动语义搜索（200ms 防抖）
     */
    public scheduleActiveSearch(query: string): void {
        if (this.activeSearchTimer !== null) {
            window.clearTimeout(this.activeSearchTimer);
            this.activeSearchTimer = null;
        }
        const trimmed = query.trim();
        if (!trimmed) {
            this.clearActiveSearch();
            return;
        }
        this.activeSearchQuery = trimmed;
        this.activeSearchTimer = window.setTimeout(() => {
            this.activeSearchTimer = null;
            void this.triggerActiveSearch(trimmed);
        }, 200);
    }

    /**
     * 立即执行主动语义搜索（统一高相关列表模式）
     */
    public async triggerActiveSearch(query: string): Promise<void> {
        if (this.activeSearchTimer !== null) {
            window.clearTimeout(this.activeSearchTimer);
            this.activeSearchTimer = null;
        }
        const trimmed = query.trim();
        if (!trimmed) {
            this.clearActiveSearch();
            return;
        }
        this.activeSearchQuery = trimmed;
        this.forEachView(view => view.setSearchInputValue?.(trimmed));

        const searchId = ++this.currentSearchId;
        this.activeSearch = null;
        if (this.plugin.getConnectionStatus() !== 'connected') {
            this.clearLoading();
            this.forEachView(view => view.refreshStateBanner?.());
            return;
        }

        this.activeSearch = { id: searchId, scope: 'search' };
        this.showLoading();

        const excludes = this.plugin.getExcludedPathsForQuery();
        const contextId = `search:${searchId}`;
        const activeFile = this.getCurrentMarkdownView()?.file;
        const topK = Math.max(6, (this.plugin.settings.topNResults || 4) * 2);
        const rankingMode = this.plugin.settings.rankingMode || 'balanced';
        const effectiveStopwords = this.getEffectiveStopwords();
        const mmrLambda = this.plugin.settings.mmrLambda ?? 0.65;
        const cacheKey = this.buildResultCacheKey([
            this.plugin.vaultId,
            'search',
            trimmed,
            rankingMode,
            topK,
            mmrLambda,
            excludes.join('|'),
            effectiveStopwords.join('|'),
        ]);
        const cached = this.resultCache.get(cacheKey);
        if (cached) {
            this.activeSearch = null;
            this.clearLoading();
            this.lastRenderedScope = 'search';
            this.lastResponseHadDegradedReranker = false;
            this.renderResults(
                cached.related || [],
                [],
                undefined,
                undefined,
                trimmed,
                cached.warnings,
                false,
                undefined,
                'search',
                cached.query_terms || []
            );
            return;
        }

        try {
            const baseReq: RadarSearchRequest = {
                vault_id: this.plugin.vaultId,
                context_id: contextId,
                query_mode: 'search',
                context: {
                    path: activeFile?.path,
                    title: activeFile?.basename,
                    text: trimmed,
                    scope: 'focus'
                },
                top_k_related: topK,
                top_k_discover: 0,
                ranking_mode: rankingMode,
                exclude_paths: excludes,
                custom_stopwords: effectiveStopwords,
                mmr_lambda: mmrLambda
            };

            if (this.shouldUseProgressiveTwoStage(rankingMode)
                && this.plugin.apiClient.supportsRadarStream?.() !== true) {
                const fastResp = await this.requestLatest({ ...baseReq, ranking_mode: 'fast' }, searchId);
                if (searchId !== this.currentSearchId) return;
                if (fastResp && fastResp.context_id === contextId && !fastResp.warnings?.includes('search_preempted')) {
                    this.renderResults(
                        fastResp.related || [],
                        [],
                        undefined,
                        undefined,
                        trimmed,
                        fastResp.warnings,
                        true,
                        undefined,
                        'search',
                        fastResp.query_terms || []
                    );
                }
            }

            const progressive = this.shouldUseProgressiveTwoStage(rankingMode);
            const useStream = progressive && this.plugin.apiClient.supportsRadarStream?.() === true;
            let response: RadarSearchResponse | null;
            if (useStream) {
                response = await this.requestLatestStream(baseReq, searchId, recall => {
                    if (searchId !== this.currentSearchId || recall.context_id !== contextId) return;
                    this.renderResults(
                        recall.related || [], [], undefined, undefined, trimmed, recall.warnings, true,
                        undefined, 'search', recall.query_terms || []
                    );
                });
                if (!response && searchId === this.currentSearchId) {
                    response = await this.requestLatest(baseReq, searchId);
                }
            } else {
                response = await this.requestLatest(baseReq, searchId);
            }

            if (searchId !== this.currentSearchId) return;
            if (!response || response.context_id !== contextId) {
                this.showActiveSearchError(trimmed);
                return;
            }
            if (response.warnings?.includes('search_preempted')) return;

            this.lastRenderedScope = 'search';
            this.lastResponseHadDegradedReranker = Boolean(response.warnings?.includes('reranker_unavailable'));
            if (!this.lastResponseHadDegradedReranker && (!response.warnings || response.warnings.length === 0)) {
                this.resultCache.set(cacheKey, response);
            }
            this.renderResults(
                response.related || [],
                [],
                undefined,
                undefined,
                trimmed,
                response.warnings,
                false,
                undefined,
                'search',
                response.query_terms || []
            );
        } catch (e) {
            console.error("Radar active search error:", e);
            if (searchId === this.currentSearchId) this.showActiveSearchError(trimmed);
        } finally {
            if (searchId === this.currentSearchId) {
                this.activeSearch = null;
                this.clearLoading();
            }
        }
    }

    /**
     * 清空主动搜索并无缝切回写作 Focus 伴随模式
     */
    public clearActiveSearch(): void {
        if (this.activeSearchTimer !== null) {
            window.clearTimeout(this.activeSearchTimer);
            this.activeSearchTimer = null;
        }
        this.activeSearchQuery = '';
        this.sessionExcludedTerms = [];
        this.currentSearchId++;
        this.activeSearch = null;
        this.queryGate.reset();
        this.stabilizer.resetAll();
        this.clearLoading();
        this.forEachView(view => {
            view.setSearchInputValue?.('');
            view.resetForContext();
        });
        void this.handleFocusTrigger(true);
    }

    /**
     * 点击上下文 Chip 的 ×：在当前会话中抑制噪音词并重查；
     * Focus 模式下累计点 × 两次，或 Shift+点击 ×，将自动加入「隐藏的跟随关键词」持久化配置。
     */
    public excludeChipTerm(term: string, permanent: boolean = false): void {
        const normalized = term.trim();
        if (!normalized) return;
        if (!this.sessionExcludedTerms.includes(normalized)) {
            this.sessionExcludedTerms.push(normalized);
        }
        const key = normalized.toLowerCase();
        if (this.isInActiveSearch()) {
            if (permanent) {
                const counts = loadChipDismissCounts(this.plugin.app);
                delete counts[key];
                saveChipDismissCounts(this.plugin.app, counts);
                this.promoteSuppressedChipTerm(normalized);
            }
            void this.triggerActiveSearch(this.activeSearchQuery);
        } else {
            const counts = loadChipDismissCounts(this.plugin.app);
            const nextCount = (counts[key] || 0) + 1;
            if (permanent || nextCount >= 2) {
                delete counts[key];
                saveChipDismissCounts(this.plugin.app, counts);
                this.promoteSuppressedChipTerm(normalized);
            } else {
                delete counts[key];
                counts[key] = nextCount;
                saveChipDismissCounts(this.plugin.app, counts);
            }
            void this.triggerFocusScan();
        }
    }

    /**
     * 点击上下文 Chip 词本身：以该词聚焦主动搜索
     */
    public focusChipTerm(term: string): void {
        const normalized = term.trim();
        if (!normalized) return;
        this.forEachView(view => view.setSearchInputValue?.(normalized));
        void this.triggerActiveSearch(normalized);
    }

    /**
     * 核心触发逻辑：Focus 模式
     */
    private async handleFocusTrigger(isJump: boolean = false) {
        if (this.isInActiveSearch()) return;
        if (this.activeSearch?.scope === 'note') return;
        if (!isJump && this.plugin.settings.autoTrigger === false) {
            return;
        }
        const view = this.getCurrentMarkdownView();
        if (!view || !view.file) return;

        const snapshot = this.contextEngine.captureFocusSnapshot(view.editor, view);
        if (!snapshot) return;

        if (snapshot.isTooShort) {
            this.showInsufficientContext(snapshot);
            return;
        }

        const isContextJump = isJump || (
            snapshot.transitionType !== 'SAME_PARAGRAPH'
            && snapshot.transitionType !== 'LINE_CHANGE'
        );
        const decision = this.queryGate.evaluate(snapshot.cleanedText, isContextJump);
        if (!decision.shouldTrigger) {
            return;
        }

        await this.executeRadarSearch(snapshot);
    }

    /**
     * 用户主动点击“扫描整篇” (Note Mode)
     */
    public async triggerNoteScan() {
        this.cancelDebounceTimers();
        if (this.isInActiveSearch()) {
            this.activeSearchQuery = '';
            this.forEachView(view => view.setSearchInputValue?.(''));
        }
        const view = this.getCurrentMarkdownView();
        if (!view || !view.file) return;

        const snapshot = this.contextEngine.captureNoteSnapshot(view);
        if (!snapshot) return;

        if (snapshot.isTooShort) {
            this.showInsufficientContext(snapshot);
            return;
        }

        await this.executeRadarSearch(snapshot);
    }

    /** Re-run the visible scope after a search setting changes. */
    public async refreshCurrentScope() {
        if (this.isInActiveSearch()) {
            await this.triggerActiveSearch(this.activeSearchQuery);
            return;
        }
        const scope = this.refreshScopeAfterSettingsChange || this.activeSearch?.scope || this.lastRenderedScope;
        this.refreshScopeAfterSettingsChange = undefined;
        if (scope === 'note') await this.triggerNoteScan();
        else await this.triggerFocusScan();
    }

    public invalidateForSettingsChange() {
        this.resultCache.invalidate();
        this.refreshScopeAfterSettingsChange = this.refreshScopeAfterSettingsChange || this.activeSearch?.scope || this.lastRenderedScope;
        this.currentSearchId++;
        this.activeSearch = null;
        this.clearLoading();
    }

    public cancelSearch(): void {
        // Detach any slow in-flight promise (e.g., note-scan) so subsequent queries are never head-of-line blocked.
        this.requestInFlight = null;
        this.invalidateActiveSearch();
        this.forEachView(view => view.showScanCancelled());
    }

    public maybeAutoHydrateOnReady(rerankerJustBecameReady = false): void {
        if (this.plugin.getConnectionStatus() !== 'connected') return;
        if (this.plugin.apiClient.lastHealthResponse?.requires_rebuild) return;
        if (this.activeSearch) return;
        if (this.isInActiveSearch()) {
            if (rerankerJustBecameReady && this.lastResponseHadDegradedReranker) {
                void this.triggerActiveSearch(this.activeSearchQuery);
            }
            return;
        }
        const shouldRefreshDegraded = rerankerJustBecameReady && this.lastResponseHadDegradedReranker;
        if (this.lastRenderedScope && !shouldRefreshDegraded) return;
        const view = this.getCurrentMarkdownView();
        if (!view || !view.file || view.file.extension !== 'md') return;
        if (shouldRefreshDegraded) {
            this.queryGate.reset();
        }
        void this.handleFocusTrigger(true);
    }

    private async enqueueRequest(
        send: () => Promise<RadarSearchResponse | null>,
        searchId: number
    ): Promise<RadarSearchResponse | null> {
        const supportsPreemption = this.plugin.apiClient.lastHealthResponse?.capabilities?.includes('radar_stream') === true;
        if (this.requestInFlight) {
            if (supportsPreemption) {
                // Coalesce burst triggers in the same turn, then dispatch immediately to preempt stale backend reranking.
                await Promise.resolve();
            } else {
                try { await this.requestInFlight; } catch { /* The owning search reports failure. */ }
            }
        }
        if (searchId !== this.currentSearchId) return null;
        const pending = send();
        this.requestInFlight = pending;
        try {
            return await pending;
        } finally {
            if (this.requestInFlight === pending) this.requestInFlight = null;
        }
    }

    private requestLatest(request: RadarSearchRequest, searchId: number): Promise<RadarSearchResponse | null> {
        return this.enqueueRequest(() => this.plugin.apiClient.radarSearch(request), searchId);
    }

    private requestLatestStream(
        request: RadarSearchRequest,
        searchId: number,
        onRecall: (response: RadarSearchResponse) => void
    ): Promise<RadarSearchResponse | null> {
        return this.enqueueRequest(() => this.plugin.apiClient.radarSearchStream(request, onRecall), searchId);
    }

    private requestLatestNoteScan(request: NoteScanRequest, searchId: number): Promise<RadarSearchResponse | null> {
        return this.enqueueRequest(() => this.plugin.apiClient.noteScan(request), searchId);
    }

    /**
     * 用户主动快捷触发“扫描当前焦点 / 选区”
     */
    public async triggerFocusScan() {
        if (this.isInActiveSearch()) {
            this.activeSearchQuery = '';
            this.forEachView(view => view.setSearchInputValue?.(''));
        }
        const view = this.getCurrentMarkdownView();
        if (!view || !view.file) return;

        const snapshot = this.contextEngine.captureFocusSnapshot(view.editor, view);
        if (!snapshot) return;

        if (snapshot.isTooShort) {
            this.showInsufficientContext(snapshot);
            return;
        }

        await this.executeRadarSearch(snapshot);
    }

    /**
     * 发起 Radar 检索与稳定器渲染
     */
    private async executeRadarSearch(snapshot: ContextSnapshot) {
        const searchId = ++this.currentSearchId;
        this.activeSearch = null;
        if (this.plugin.getConnectionStatus() !== 'connected') {
            this.clearLoading();
            this.forEachView(view => view.refreshStateBanner?.());
            return;
        }

        this.activeSearch = { id: searchId, scope: snapshot.context.scope };
        this.showLoading();

        const excludes: string[] = snapshot.context.path ? [snapshot.context.path] : [];
        const extraExcludes = this.plugin.getExcludedPathsForQuery();
        for (const p of extraExcludes) {
            if (!excludes.includes(p)) excludes.push(p);
        }

        const configuredStopwords = this.getConfiguredStopwords();
        const suppressedDisplayTerms = this.getSuppressedDisplayTerms();
        const rankingMode = this.plugin.settings.rankingMode || 'balanced';
        const topN = this.plugin.settings.topNResults || 4;
        const topKDiscover = Math.min(3, Math.max(2, Math.floor(topN / 2)));
        const mmrLambda = this.plugin.settings.mmrLambda ?? 0.65;

        const focusCacheKey = snapshot.context.scope === 'focus'
            ? this.buildResultCacheKey([
                this.plugin.vaultId,
                'focus',
                snapshot.context.path,
                snapshot.context.heading,
                snapshot.cleanedText,
                rankingMode,
                topN,
                mmrLambda,
                excludes.join('|'),
                configuredStopwords.join('|'),
                suppressedDisplayTerms.join('|'),
            ])
            : null;
        if (focusCacheKey) {
            const cached = this.resultCache.get(focusCacheKey);
            if (cached) {
                this.activeSearch = null;
                this.clearLoading();
                this.lastRenderedScope = 'focus';
                this.lastResponseHadDegradedReranker = false;
                const stabilized = this.stabilizer.stabilize(
                    cached.related || [],
                    cached.discover || [],
                    snapshot.transitionType
                );
                this.renderResults(
                    stabilized.related,
                    stabilized.discover,
                    snapshot.context.path,
                    snapshot.context.heading,
                    snapshot.cleanedText,
                    cached.warnings,
                    false,
                    snapshot.sourceKind,
                    'focus',
                    cached.query_terms || []
                );
                return;
            }
        }

        try {
            const queries = snapshot.context.scope === 'note'
                ? splitNoteQueries(snapshot.cleanedText) : [snapshot.cleanedText];

            let response: RadarSearchResponse | null = null;

            if (
                snapshot.context.scope === 'note'
                && queries.length > 1
                && this.plugin.apiClient.supportsNoteScanBatch()
            ) {
                this.showNoteScanProgress(0, queries.length);
                const scanResponses: RadarSearchResponse[] = [];
                const batches = groupNoteQueries(queries);
                let scannedParts = 0;
                for (const parts of batches) {
                    const partResponse = await this.requestLatestNoteScan({
                        vault_id: this.plugin.vaultId,
                        context_id: snapshot.contextId,
                        path: snapshot.context.path,
                        title: snapshot.context.title,
                        parts,
                        tags: snapshot.context.tags,
                        links: snapshot.context.links,
                        top_k_related: topN,
                        top_k_discover: topKDiscover,
                        ranking_mode: rankingMode,
                        exclude_paths: excludes,
                        custom_stopwords: configuredStopwords,
                        suppressed_display_terms: suppressedDisplayTerms,
                        mmr_lambda: mmrLambda
                    }, searchId);
                    if (searchId !== this.currentSearchId) return;
                    if (!partResponse || partResponse.context_id !== snapshot.contextId) {
                        this.showSearchError(snapshot);
                        return;
                    }
                    if (partResponse.warnings?.includes('search_preempted')) return;
                    scanResponses.push(partResponse);
                    scannedParts += parts.length;
                    this.showNoteScanProgress(scannedParts, queries.length);
                    const partial = mergeNoteResults(scanResponses, topN);
                    this.renderResults(partial.related, partial.discover, snapshot.context.path,
                        snapshot.context.heading, undefined, partial.warnings, scannedParts < queries.length,
                        snapshot.sourceKind, 'focus', [...new Set(scanResponses.flatMap(item => item.query_terms || []))]);
                }
                response = {
                    context_id: snapshot.contextId,
                    ...mergeNoteResults(scanResponses, topN),
                    query_terms: [...new Set(scanResponses.flatMap(item => item.query_terms || []))]
                };
            } else {
                if (snapshot.context.scope === 'note') this.showNoteScanProgress(0, queries.length);
                const responses: RadarSearchResponse[] = [];
                for (const [index, query] of queries.entries()) {
                    const contextId = queries.length === 1 ? snapshot.contextId : `${snapshot.contextId}#${index}`;
                    const reqPayload: RadarSearchRequest = {
                        vault_id: this.plugin.vaultId,
                        context_id: contextId,
                        query_mode: 'focus',
                        context: { ...snapshot.context, text: query },
                        top_k_related: topN,
                        top_k_discover: topKDiscover,
                        ranking_mode: rankingMode,
                        exclude_paths: excludes,
                        custom_stopwords: configuredStopwords,
                        suppressed_display_terms: suppressedDisplayTerms,
                        mmr_lambda: mmrLambda
                    };
                    const progressive = snapshot.context.scope === 'focus'
                        && queries.length === 1
                        && this.shouldUseProgressiveTwoStage(rankingMode);
                    const useStream = progressive && this.plugin.apiClient.supportsRadarStream?.() === true;
                    if (
                        snapshot.context.scope === 'focus'
                        && queries.length === 1
                        && this.shouldUseProgressiveTwoStage(rankingMode)
                        && !useStream
                    ) {
                        const fastResp = await this.requestLatest({ ...reqPayload, ranking_mode: 'fast' }, searchId);
                        if (searchId !== this.currentSearchId) return;
                        if (fastResp && fastResp.context_id === contextId && !fastResp.warnings?.includes('search_preempted')) {
                            const prelim = this.stabilizer.stabilize(
                                fastResp.related || [],
                                fastResp.discover || [],
                                snapshot.transitionType
                            );
                            this.renderResults(
                                prelim.related,
                                prelim.discover,
                                snapshot.context.path,
                                snapshot.context.heading,
                                snapshot.cleanedText,
                                fastResp.warnings,
                                true,
                                snapshot.sourceKind,
                                'focus',
                                fastResp.query_terms || []
                            );
                        }
                    }
                    let partResponse = useStream
                        ? await this.requestLatestStream(reqPayload, searchId, recall => {
                            if (searchId !== this.currentSearchId || recall.context_id !== contextId) return;
                            const prelim = this.stabilizer.stabilize(
                                recall.related || [], recall.discover || [], snapshot.transitionType
                            );
                            this.renderResults(
                                prelim.related, prelim.discover, snapshot.context.path, snapshot.context.heading,
                                snapshot.cleanedText, recall.warnings, true, snapshot.sourceKind, 'focus',
                                recall.query_terms || []
                            );
                        })
                        : await this.requestLatest(reqPayload, searchId);
                    if (useStream && !partResponse && searchId === this.currentSearchId) {
                        partResponse = await this.requestLatest(reqPayload, searchId);
                    }
                    if (searchId !== this.currentSearchId) return;
                    if (!partResponse || partResponse.context_id !== contextId) {
                        this.showSearchError(snapshot);
                        return;
                    }
                    if (partResponse.warnings?.includes('search_preempted')) return;
                    responses.push(partResponse);
                    if (snapshot.context.scope === 'note') {
                        const currentView = this.getCurrentMarkdownView();
                        if (!currentView || currentView.file?.path !== snapshot.context.path
                            || this.contextEngine.captureNoteSnapshot(currentView)?.cleanedText !== snapshot.cleanedText) return;
                        if (index + 1 < queries.length) {
                            const partial = mergeNoteResults(responses, topN);
                            this.renderResults(partial.related, partial.discover, snapshot.context.path,
                                snapshot.context.heading, undefined, partial.warnings, true, snapshot.sourceKind,
                                'focus', partResponse.query_terms || []);
                        }
                        this.showNoteScanProgress(index + 1, queries.length);
                    }
                }
                response = responses.length === 1 ? (responses[0] ?? null)
                    : { context_id: snapshot.contextId, ...mergeNoteResults(responses, topN) };
            }

            if (searchId !== this.currentSearchId) {
                return;
            }
            const activeView = this.getCurrentMarkdownView();
            if (!activeView?.file || activeView.file.path !== snapshot.context.path) {
                return;
            }
            if (snapshot.context.scope === 'note'
                && this.contextEngine.captureNoteSnapshot(activeView)?.cleanedText !== snapshot.cleanedText) {
                return;
            }

            if (response) {
                this.lastRenderedScope = snapshot.context.scope;
                this.lastResponseHadDegradedReranker = Boolean(response.warnings?.includes('reranker_unavailable'));
                if (
                    focusCacheKey
                    && !this.lastResponseHadDegradedReranker
                    && (!response.warnings || response.warnings.length === 0)
                ) {
                    this.resultCache.set(focusCacheKey, response);
                }
                const stabilized = this.stabilizer.stabilize(
                    response.related || [],
                    response.discover || [],
                    snapshot.transitionType
                );

                this.renderResults(
                    stabilized.related,
                    stabilized.discover,
                    snapshot.context.path,
                    snapshot.context.heading,
                    snapshot.context.scope === 'note' ? undefined : snapshot.cleanedText,
                    response.warnings,
                    false,
                    snapshot.sourceKind,
                    'focus',
                    response.query_terms || []
                );
            }
        } catch (e) {
            console.error("Radar search execution error:", e);
            if (searchId === this.currentSearchId) this.showSearchError(snapshot);
        } finally {
            if (searchId === this.currentSearchId) {
                this.activeSearch = null;
                this.clearLoading();
            }
        }
    }

    private showNoteScanProgress(current: number, total: number) {
        this.forEachView(view => view.updateNoteScanProgress(current, total));
    }

    private showInsufficientContext(snapshot: ContextSnapshot) {
        this.currentSearchId++;
        this.activeSearch = null;
        this.queryGate.reset();
        this.clearLoading();
        this.forEachView(view => {
            view.showInsufficientContext?.(
                snapshot.context.path,
                snapshot.context.heading,
                snapshot.rawExcerpt,
                snapshot.sourceKind
            );
        });
    }

    private showRetryableError(retryAction: () => Promise<void>, errorLabel: string, onRetryFail: () => void) {
        this.forEachView(view => {
            view.showSearchError(() => {
                void (async () => {
                    try {
                        await this.plugin.checkConnection({ silent: true });
                        await retryAction();
                    } catch (error) {
                        console.error(`Semantix: ${errorLabel}.`, error);
                        onRetryFail();
                    }
                })();
            });
        });
    }

    private showActiveSearchError(query: string) {
        this.showRetryableError(
            () => this.triggerActiveSearch(query),
            'Active search retry failed',
            () => this.showActiveSearchError(query)
        );
    }

    private showSearchError(snapshot: ContextSnapshot) {
        const activeView = this.getCurrentMarkdownView();
        if (activeView?.file?.path !== snapshot.context.path) return;
        this.showRetryableError(
            () => (snapshot.context.scope === 'note' ? this.triggerNoteScan() : this.triggerFocusScan()),
            'Search retry failed',
            () => this.showSearchError(snapshot)
        );
    }

    private renderResults(
        related: RadarCardItem[],
        discover: RadarCardItem[],
        contextPath?: string,
        contextHeading?: string,
        queryText?: string,
        warnings?: string[],
        partial = false,
        sourceKind?: ContextSnapshot['sourceKind'],
        queryMode: 'focus' | 'search' = 'focus',
        queryTerms: string[] = []
    ) {
        const matcher = this.plugin.getExclusionMatcher();
        const available = (item: RadarCardItem) => !matcher.isExcluded(item.path)
            && this.plugin.app.vault.getAbstractFileByPath(item.path) instanceof TFile;
        related = related.filter(available);
        discover = discover.filter(available);
        this.forEachView(view => {
            view.renderRadarResults(
                related,
                discover,
                contextPath,
                contextHeading,
                queryText,
                warnings,
                partial,
                sourceKind,
                queryMode,
                queryTerms
            );
        });
    }

    private forEachView(update: (view: RadarView) => void): void {
        for (const leaf of this.plugin.app.workspace.getLeavesOfType(RADAR_VIEW_TYPE)) {
            if (leaf.view instanceof RadarView) update(leaf.view);
        }
    }

    private showLoading() {
        this.forEachView(view => view.showLoading());
    }

    private clearLoading() {
        this.forEachView(view => view.clearLoading());
    }
}
