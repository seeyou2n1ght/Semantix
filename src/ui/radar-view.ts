import { ItemView, WorkspaceLeaf, TFile, MarkdownView, HoverParent, HoverPopover, Keymap, Platform, setIcon } from 'obsidian';
import SemantixPlugin, { EnginePhase, IndexingState } from '../main';
import { RadarCardItem } from '../api/types';
import { t } from '../i18n/helpers';
import { PopoverPreview } from './popover-preview';
import { findFocusedSourceLines } from '../utils/source-location';
import { renderHighlightedText } from './highlight';

const DISCOVER_COLLAPSED_STORAGE_KEY = 'semantix-discover-collapsed';
let radarViewInstanceSequence = 0;
const CONTEXT_LABEL_KEYS = {
    selection: 'CONTEXT_SELECTION',
    line: 'CONTEXT_LINE',
    paragraph: 'CONTEXT_PARAGRAPH',
    note: 'CONTEXT_NOTE',
} as const;

export const WHISPERER_VIEW_TYPE = "semantix-whisperer-view";
export const RADAR_VIEW_TYPE = WHISPERER_VIEW_TYPE;

export class RadarView extends ItemView implements HoverParent {
    plugin: SemantixPlugin;
    hoverPopover: HoverPopover | null = null;
    private indicatorEl!: HTMLElement;
    private statusTextEl!: HTMLElement;
    private scanNoteBtnEl!: HTMLButtonElement;
    private searchInputEl!: HTMLInputElement;
    private searchClearBtnEl!: HTMLButtonElement;
    private chipsContainerEl!: HTMLElement;
    private scanBarEl!: HTMLElement;
    private stateBannerEl!: HTMLElement;
    private searchErrorEl!: HTMLElement;
    private searchInfoEl!: HTMLElement;
    private contextSourceEl!: HTMLElement;
    private isSearching = false;
    private isScanningNote = false;
    private lastQueryMode: 'focus' | 'search' = 'focus';
    private renderedItems = new WeakMap<HTMLElement, string>();
    private progressContainerEl!: HTMLElement;
    private progressTextEl!: HTMLElement;
    private progressCountEl!: HTMLElement;
    private progressBarEl!: HTMLElement;
    private contentAreaEl!: HTMLElement;
    private relatedHeaderEl!: HTMLElement;
    private relatedContainerEl!: HTMLElement;
    private discoverSectionEl!: HTMLElement;
    private discoverToggleBtnEl!: HTMLButtonElement;
    private discoverContainerEl!: HTMLElement;
    private readonly discoverResultsId: string;
    private isDiscoverCollapsed = false;
    private popoverPreview: PopoverPreview;

    constructor(leaf: WorkspaceLeaf, plugin: SemantixPlugin) {
        super(leaf);
        this.plugin = plugin;
        this.discoverResultsId = `semantix-discover-results-${++radarViewInstanceSequence}`;
        this.popoverPreview = new PopoverPreview();
        this.popoverPreview.setCallbacks((item, event) => { void this.handleJumpToNote(item, event); });
    }

    getViewType() {
        return RADAR_VIEW_TYPE;
    }

    getDisplayText() {
        return "Semantix";
    }

    getIcon() {
        return "radar";
    }

    async onOpen() {
        const container = this.containerEl.children[1] as HTMLElement;
        if (!container) return;

        container.empty();

        const wrapper = container.createDiv({ cls: "semantix-sidebar-wrapper" });

        // --- 顶部状态与上下文信息栏 ---
        const topBar = wrapper.createDiv({ cls: "semantix-top-bar" });

        const statusGroup = topBar.createDiv({ cls: "semantix-status-group" });
        this.indicatorEl = statusGroup.createDiv({ cls: "semantix-status-indicator" });
        this.statusTextEl = statusGroup.createSpan({
            text: t('TESTING'),
            cls: "semantix-status-text"
        });

        // Note Mode 扫描按钮（仅设 aria-label，避免与原生 title 触发双层悬浮提示）
        this.scanNoteBtnEl = topBar.createEl("button", {
            cls: "semantix-btn-scan-note",
            text: t('BTN_SCAN_NOTE'),
            attr: { "aria-label": t('BTN_SCAN_NOTE_TOOLTIP') }
        });
        this.scanNoteBtnEl.addEventListener("click", () => {
            if (this.isScanningNote) this.plugin.radar.cancelSearch();
            else void this.plugin.radar.triggerNoteScan();
        });

        // 独立上下文来源副标题行（避免窄侧栏挤压状态文本成单字截断）
        this.contextSourceEl = wrapper.createDiv({ cls: 'semantix-context-source is-hidden' });

        // --- 常驻语义搜索框 (主动检索 / 清空即回写作伴随) ---
        const searchRow = wrapper.createDiv({ cls: "semantix-search-row" });
        this.searchInputEl = searchRow.createEl("input", {
            cls: "semantix-search-input",
            attr: {
                type: "search",
                placeholder: t('SEARCH_PLACEHOLDER'),
                "aria-label": t('SEARCH_PLACEHOLDER')
            }
        });
        this.searchClearBtnEl = searchRow.createEl("button", {
            cls: "semantix-search-clear is-hidden",
            text: "×",
            attr: {
                type: "button",
                "aria-label": t('SEARCH_CLEAR')
            }
        });

        const initialQuery = this.plugin.radar?.getActiveSearchQuery?.() || '';
        if (initialQuery) {
            this.searchInputEl.value = initialQuery;
            this.searchClearBtnEl.removeClass('is-hidden');
        }

        this.searchInputEl.addEventListener("input", () => {
            const val = this.searchInputEl.value;
            this.searchClearBtnEl.toggleClass('is-hidden', val.trim().length === 0);
            this.plugin.radar.scheduleActiveSearch(val);
        });
        this.searchInputEl.addEventListener("keydown", (e: KeyboardEvent) => {
            if (e.key === "Enter") {
                e.preventDefault();
                void this.plugin.radar.triggerActiveSearch(this.searchInputEl.value);
            } else if (e.key === "Escape") {
                e.preventDefault();
                this.plugin.radar.clearActiveSearch();
            }
        });
        this.searchClearBtnEl.addEventListener("click", () => {
            this.plugin.radar.clearActiveSearch();
        });

        // --- 上下文关键词 Chips 透明层 ---
        this.chipsContainerEl = wrapper.createDiv({ cls: "semantix-context-chips is-hidden" });

        // 实时检索微光扫描条
        this.scanBarEl = wrapper.createDiv({ cls: "semantix-scan-bar" });
        this.stateBannerEl = wrapper.createDiv({ cls: "semantix-state-banner is-hidden", attr: { role: "status" } });
        this.searchErrorEl = wrapper.createDiv({ cls: "semantix-search-error is-hidden", attr: { role: "alert" } });
        this.searchInfoEl = wrapper.createDiv({ cls: "semantix-search-info is-hidden", attr: { role: "status" } });

        // --- 动态进度反馈条 ---
        this.progressContainerEl = wrapper.createDiv({
            cls: "semantix-indexing-progress-container is-hidden"
        });
        const progressHeader = this.progressContainerEl.createDiv({ cls: "semantix-progress-header" });
        this.progressTextEl = progressHeader.createSpan({
            cls: "semantix-progress-text",
            text: ""
        });
        this.progressCountEl = progressHeader.createSpan({
            cls: "semantix-progress-count",
            text: ""
        });
        const progressTrack = this.progressContainerEl.createDiv({ cls: "semantix-progress-track" });
        this.progressBarEl = progressTrack.createDiv({ cls: "semantix-progress-bar" });

        // --- 主双流 / 统一搜索卡片区 ---
        this.contentAreaEl = wrapper.createDiv({ cls: "semantix-content-area" });
        this.contentAreaEl.addEventListener("scroll", () => {
            this.popoverPreview.hide();
        }, { passive: true });

        // 1. Related / Search Results 区域
        const relatedSection = this.contentAreaEl.createDiv({ cls: "semantix-section" });
        this.relatedHeaderEl = relatedSection.createDiv({
            cls: "semantix-section-header",
            text: t('STREAM_RELATED_TITLE'),
            attr: { "aria-label": t('STREAM_RELATED_TOOLTIP') }
        });
        this.relatedContainerEl = relatedSection.createDiv({ cls: "semantix-card-list" });
        this.relatedContainerEl.createEl("p", {
            text: t('WAITING_INPUT'),
            cls: "semantix-empty-text"
        });

        // 2. Discover 区域 (默认折叠，仅在有跨界发现结果时展开；支持用户记忆折叠状态)
        this.isDiscoverCollapsed = this.loadDiscoverCollapsedState();
        this.discoverSectionEl = this.contentAreaEl.createDiv({ cls: "semantix-section is-hidden" });
        const discoverHeaderRow = this.discoverSectionEl.createDiv({ cls: "semantix-section-header-row" });
        discoverHeaderRow.createDiv({
            cls: "semantix-section-header",
            text: t('STREAM_DISCOVER_TITLE'),
            attr: { "aria-label": t('STREAM_DISCOVER_TOOLTIP') }
        });
        this.discoverToggleBtnEl = discoverHeaderRow.createEl("button", {
            cls: "semantix-section-toggle",
            text: '',
            attr: {
                type: "button",
                "aria-label": t('DISCOVER_TOGGLE_COLLAPSE'),
                "aria-expanded": String(!this.isDiscoverCollapsed),
                "aria-controls": this.discoverResultsId,
            }
        });
        this.discoverToggleBtnEl.addEventListener("click", () => {
            this.isDiscoverCollapsed = !this.isDiscoverCollapsed;
            this.saveDiscoverCollapsedState(this.isDiscoverCollapsed);
            this.applyDiscoverCollapseState();
        });
        this.discoverContainerEl = this.discoverSectionEl.createDiv({
            cls: "semantix-card-list",
            attr: { id: this.discoverResultsId }
        });
        this.discoverContainerEl.createEl("p", {
            text: t('DISCOVER_INITIAL'),
            cls: "semantix-empty-text"
        });
        this.applyDiscoverCollapseState();

        this.updateStatus(this.plugin.getConnectionStatus());

        const initialIndexingState = this.plugin.getIndexingState();
        if (initialIndexingState && initialIndexingState.active) {
            this.updateIndexingProgress(initialIndexingState);
        }
    }

    async onClose() {
        this.popoverPreview.destroy();
    }

    private loadDiscoverCollapsedState(): boolean {
        try {
            const raw: unknown = this.plugin.app?.loadLocalStorage?.(DISCOVER_COLLAPSED_STORAGE_KEY);
            return raw === true || raw === 'true';
        } catch {
            return false;
        }
    }

    private saveDiscoverCollapsedState(collapsed: boolean): void {
        try {
            this.plugin.app?.saveLocalStorage?.(DISCOVER_COLLAPSED_STORAGE_KEY, collapsed);
        } catch {
            // ignore storage errors
        }
    }

    private applyDiscoverCollapseState(): void {
        this.discoverContainerEl?.toggleClass('is-hidden', this.isDiscoverCollapsed);
        if (this.discoverToggleBtnEl) {
            this.discoverToggleBtnEl.setText(this.isDiscoverCollapsed ? '\u25B8' : '\u25BE');
            this.discoverToggleBtnEl.setAttribute('aria-expanded', String(!this.isDiscoverCollapsed));
            this.discoverToggleBtnEl.setAttribute('data-state', this.isDiscoverCollapsed ? 'collapsed' : 'expanded');
        }
    }

    private updateDiscoverVisibility(hasResults: boolean): void {
        if (!hasResults) {
            this.discoverSectionEl?.addClass('is-hidden');
            return;
        }
        this.discoverSectionEl?.removeClass('is-hidden');
        this.applyDiscoverCollapseState();
    }

    public setSearchInputValue(value: string): void {
        if (!this.searchInputEl) return;
        if (this.searchInputEl.value !== value) {
            this.searchInputEl.value = value;
        }
        this.searchClearBtnEl?.toggleClass('is-hidden', value.trim().length === 0);
    }

    public focusSearchInput(): void {
        this.searchInputEl?.focus();
        this.searchInputEl?.select();
    }

    private renderQueryChips(terms: string[]): void {
        if (!this.chipsContainerEl) return;
        this.chipsContainerEl.empty();
        const unique = [...new Set(terms.map(term => term.trim()).filter(Boolean))].slice(0, 4);
        if (unique.length === 0) {
            this.chipsContainerEl.addClass('is-hidden');
            return;
        }
        this.chipsContainerEl.removeClass('is-hidden');
        for (const term of unique) {
            const chip = this.chipsContainerEl.createDiv({ cls: "semantix-context-chip" });
            const labelBtn = chip.createEl("button", {
                cls: "semantix-chip-label",
                text: term,
                attr: {
                    type: "button",
                    "aria-label": t('CHIP_FOCUS_TOOLTIP', { term })
                }
            });
            labelBtn.addEventListener("click", () => {
                this.plugin.radar.focusChipTerm(term);
            });
            const dismissBtn = chip.createEl("button", {
                cls: "semantix-chip-dismiss",
                text: "×",
                attr: {
                    type: "button",
                    "aria-label": t('CHIP_EXCLUDE_TOOLTIP', { term })
                }
            });
            dismissBtn.addEventListener("click", (e: MouseEvent) => {
                e.stopPropagation();
                this.plugin.radar.excludeChipTerm(term, e.shiftKey);
            });
        }
    }

    public updateContextBreadcrumb(filePath?: string, heading?: string,
        sourceKind?: 'selection' | 'line' | 'paragraph' | 'note', excerpt?: string) {
        if (!this.contextSourceEl) return;
        const baseName = filePath ? (filePath.split('/').pop() || filePath).replace(/\.md$/i, '') : '';
        const kind = sourceKind ? t(CONTEXT_LABEL_KEYS[sourceKind]) : '';
        const visibleText = baseName ? `${baseName}${kind ? ` · ${kind}` : ''}` : '';
        const fullSource = filePath ? [filePath, heading].filter(Boolean).join(' › ') : '';
        const fullAria = fullSource ? `${t('CONTEXT_SOURCE')}: ${fullSource}${kind ? ` · ${kind}` : ''}` : '';
        if (excerpt || fullSource) {
            const cleanExcerpt = excerpt
                ? (excerpt.length > 40 ? `${excerpt.slice(0, 40)}...` : excerpt)
                : '';
            this.contextSourceEl.removeAttribute?.('title');
            this.contextSourceEl.setAttribute?.(
                'aria-label',
                cleanExcerpt ? `${fullAria}. ${t('CONTEXT_EXCERPT_TOOLTIP')}: ${cleanExcerpt}` : fullAria
            );
        } else {
            this.contextSourceEl.removeAttribute?.('title');
            this.contextSourceEl.removeAttribute?.('aria-label');
        }
        this.contextSourceEl.setText(visibleText);
        this.contextSourceEl.toggleClass('is-hidden', !visibleText);
    }

    public showInsufficientContext(
        contextPath?: string,
        contextHeading?: string,
        excerpt?: string,
        sourceKind?: 'selection' | 'line' | 'paragraph' | 'note'
    ) {
        this.clearLoading();
        this.searchErrorEl?.addClass('is-hidden');
        this.renderQueryChips([]);
        this.contentAreaEl?.addClass('is-hidden');
        this.relatedContainerEl?.addClass('is-stale');
        this.discoverContainerEl?.addClass('is-stale');
        this.updateContextBreadcrumb(contextPath, contextHeading, sourceKind, excerpt);
        if (this.searchInfoEl) {
            this.searchInfoEl.setText(t('CONTEXT_TOO_SHORT'));
            this.searchInfoEl.removeClass('is-hidden');
        }
    }

    public filterExcludedCards(isExcluded: (path: string) => boolean) {
        for (const container of [this.relatedContainerEl, this.discoverContainerEl]) {
            if (!container) continue;
            const cards = container.querySelectorAll('.semantix-radar-card');
            cards.forEach(cardEl => {
                const p = (cardEl as HTMLElement).dataset?.path || cardEl.getAttribute?.('data-path');
                if (p && isExcluded(p)) {
                    cardEl.remove();
                    this.renderedItems.delete(container);
                }
            });
            if (container.querySelectorAll('.semantix-radar-card').length === 0) {
                this.renderedItems.delete(container);
                container.empty();
                const emptyText = container === this.relatedContainerEl
                    ? (this.lastQueryMode === 'search' ? t('SEARCH_RESULTS_EMPTY') : t('STREAM_RELATED_EMPTY'))
                    : t('STREAM_DISCOVER_EMPTY');
                container.createEl("p", { text: emptyText, cls: "semantix-empty-text" });
                if (container === this.discoverContainerEl) {
                    this.updateDiscoverVisibility(false);
                }
            } else if (container === this.discoverContainerEl) {
                this.updateDiscoverVisibility(true);
            }
        }
    }

    public renderRadarResults(
        related: RadarCardItem[],
        discover: RadarCardItem[],
        contextPath?: string,
        contextHeading?: string,
        queryText?: string,
        warnings: string[] = [],
        partial = false,
        sourceKind?: 'selection' | 'line' | 'paragraph' | 'note',
        queryMode: 'focus' | 'search' = 'focus',
        queryTerms: string[] = []
    ) {
        if (!partial) this.clearLoading();
        this.lastQueryMode = queryMode;
        this.contentAreaEl?.removeClass("is-hidden");
        this.searchErrorEl?.addClass("is-hidden");
        this.relatedContainerEl?.removeClass("is-stale");
        this.discoverContainerEl?.removeClass("is-stale");
        this.updateContextBreadcrumb(
            queryMode === 'search' ? undefined : contextPath,
            queryMode === 'search' ? undefined : contextHeading,
            queryMode === 'search' ? undefined : sourceKind,
            queryText
        );
        // 主动搜索时输入框已承载查询词，隐藏冗余 Chips；仅 Focus 模式展示可微调芯片
        this.renderQueryChips(queryMode === 'search' ? [] : queryTerms);

        if (this.searchInfoEl) {
            const messages = warnings.length ? [t('SEARCH_DEGRADED')] : [];
            if (partial) {
                messages.unshift(sourceKind === 'note' ? t('SEARCH_PARTIAL') : t('SEARCH_REFINING'));
            }
            this.searchInfoEl.setText(messages.join(' '));
            this.searchInfoEl.toggleClass('is-hidden', messages.length === 0);
        }

        if (queryMode === 'search') {
            this.relatedHeaderEl?.setText(t('SEARCH_RESULTS_TITLE'));
            this.renderCardList(this.relatedContainerEl, related, t('SEARCH_RESULTS_EMPTY'));
            this.discoverSectionEl?.addClass('is-hidden');
            this.renderCardList(this.discoverContainerEl, [], t('STREAM_DISCOVER_EMPTY'));
        } else {
            this.relatedHeaderEl?.setText(t('STREAM_RELATED_TITLE'));
            this.renderCardList(this.relatedContainerEl, related, t('STREAM_RELATED_EMPTY'));
            // Focus 模式下 Discover 为空时自动折叠，避免占据半屏空白
            this.renderCardList(this.discoverContainerEl, discover, t('STREAM_DISCOVER_EMPTY'));
            this.updateDiscoverVisibility(discover.length > 0);
        }
    }

    public showSearchError(retry: () => void) {
        if (!this.searchErrorEl) return;
        this.searchInfoEl?.addClass('is-hidden');
        this.searchErrorEl.empty();
        this.searchErrorEl.createSpan({ text: t('SEARCH_FAILED') });
        const button = this.searchErrorEl.createEl('button', { text: t('SEARCH_RETRY') });
        button.addEventListener('click', retry);
        this.searchErrorEl.removeClass('is-hidden');
        this.relatedContainerEl.addClass('is-stale');
        this.discoverContainerEl.addClass('is-stale');
    }

    public markStaleForFileSwitch() {
        this.lastQueryMode = 'focus';
        this.renderQueryChips([]);
        this.searchErrorEl?.addClass('is-hidden');
        this.searchInfoEl?.addClass('is-hidden');
        this.relatedContainerEl?.addClass('is-stale');
        this.discoverContainerEl?.addClass('is-stale');
    }

    public resetForContext() {
        this.lastQueryMode = 'focus';
        if (this.relatedContainerEl) this.renderedItems.delete(this.relatedContainerEl);
        if (this.discoverContainerEl) this.renderedItems.delete(this.discoverContainerEl);
        this.renderQueryChips([]);
        this.relatedHeaderEl?.setText(t('STREAM_RELATED_TITLE'));
        this.discoverSectionEl?.addClass('is-hidden');
        this.searchInfoEl?.addClass('is-hidden');
        this.updateContextBreadcrumb();
        this.searchErrorEl?.addClass('is-hidden');
        this.relatedContainerEl?.removeClass('is-stale');
        this.discoverContainerEl?.removeClass('is-stale');
        this.relatedContainerEl?.empty();
        this.discoverContainerEl?.empty();
        this.relatedContainerEl?.createEl('p', { text: t('WAITING_INPUT'), cls: 'semantix-empty-text' });
        this.discoverContainerEl?.createEl('p', { text: t('DISCOVER_INITIAL'), cls: 'semantix-empty-text' });
    }

    private cleanSnippetForDisplay(snippet: string): string {
        if (!snippet) return '';
        return snippet
            .replace(/(?:^|\s)(?:```|~~~)[a-zA-Z0-9_+-]*\s*/g, ' ')
            .replace(/\s+/g, ' ')
            .trim();
    }

    private renderHighlightedSnippet(container: HTMLElement, snippet: string, keywords: string[]) {
        const displayText = this.cleanSnippetForDisplay(snippet);
        const p = container.createEl("p", { cls: "semantix-card-snippet" });
        renderHighlightedText(p, displayText, keywords);
    }

    private renderCardList(container: HTMLElement, items: RadarCardItem[], emptyText: string) {
        if (!container) return;
        // Key DOM stability on rendered fields only; ignore floating-point score jitter so focus stays intact.
        const signature = JSON.stringify([
            items.map(item => [
                item.path,
                item.title,
                item.snippet,
                item.source_text ?? '',
                item.focus_text ?? '',
                item.labels ?? [],
                item.matched_terms ?? [],
            ]),
            emptyText,
        ]);
        if (this.renderedItems.get(container) === signature) return;
        this.renderedItems.set(container, signature);
        container.empty();

        if (items.length === 0) {
            container.createEl("p", { text: emptyText, cls: "semantix-empty-text" });
            return;
        }

        for (const item of items) {
            const card = container.createDiv({ cls: "semantix-radar-card" });
            card.setAttribute('data-path', item.path);
            card.setAttribute("tabindex", "0");
            card.setAttribute("role", "button");

            // 顶行：笔记标题 + 悬浮浮现的快捷操作
            // 不在卡片容器上设 aria-label，避免触发 Obsidian 全局黑色 Tooltip 遮挡 PopoverPreview
            const headerRow = card.createDiv({ cls: "semantix-card-header-row" });
            const titleText = item.title ? item.title.replace(/\.md$/i, '') : item.path.split('/').pop()?.replace(/\.md$/i, '') || '';
            headerRow.createSpan({
                cls: "semantix-card-title",
                text: titleText
            });

            const rightGroup = headerRow.createDiv({ cls: "semantix-card-header-right" });

            const insertBtn = rightGroup.createEl("button", {
                cls: "semantix-card-action-btn mod-insert",
                text: typeof setIcon === 'function' ? '' : '🔗',
                attr: {
                    type: "button",
                    "aria-label": t('CARD_INSERT_LINK')
                }
            });
            if (typeof setIcon === 'function') setIcon(insertBtn, 'link-2');
            insertBtn.addEventListener("click", (e: MouseEvent) => {
                e.stopPropagation();
                this.handleInsertLink(item);
            });

            // 目录副标题（仅子目录笔记显示）
            const slashIdx = item.path.lastIndexOf('/');
            if (slashIdx > 0) {
                card.createDiv({
                    cls: "semantix-card-folder",
                    text: item.path.slice(0, slashIdx)
                });
            }

            // 内容行 (摘要行，高亮关键词)
            this.renderHighlightedSnippet(card, item.snippet, item.matched_terms || []);

            // 底部行 (召回原因标签行：至多 1 个高熵徽章)
            if (item.labels && item.labels.length > 0) {
                const labelRow = card.createDiv({ cls: "semantix-badge-row" });
                for (const code of item.labels.slice(0, 1)) {
                    const baseCode = (code.split(':')[0] || '').toLowerCase();
                    labelRow.createSpan({
                        cls: `semantix-badge badge-${baseCode}`,
                        text: this.translateLabel(code)
                    });
                }
            }

            // 悬浮 Popover 预览（对 Mod+Hover 去重，避免 mousemove 重复触发）
            let modHoverTriggered = false;
            const triggerObsidianHover = (e: MouseEvent) => {
                modHoverTriggered = true;
                this.popoverPreview.hide();
                this.app.workspace.trigger('hover-link', {
                    event: e,
                    source: 'semantix',
                    hoverParent: this,
                    targetEl: card,
                    linktext: item.path,
                    sourcePath: this.plugin.app.workspace.getActiveViewOfType(MarkdownView)?.file?.path,
                });
            };
            card.addEventListener("mouseenter", (e: MouseEvent) => {
                modHoverTriggered = false;
                if (Keymap.isModifier(e, 'Mod')) {
                    triggerObsidianHover(e);
                    return;
                }
                this.popoverPreview.scheduleShow(card, item, this.plugin.app, 200, this);
            });
            card.addEventListener("mousemove", (e: MouseEvent) => {
                if (!modHoverTriggered && Keymap.isModifier(e, 'Mod')) {
                    triggerObsidianHover(e);
                }
            });
            card.addEventListener("mouseleave", () => {
                modHoverTriggered = false;
                this.popoverPreview.cancelShow();
                this.popoverPreview.scheduleHide();
            });
            card.addEventListener("focus", () => {
                this.popoverPreview.scheduleShow(card, item, this.plugin.app, 150, this);
            });
            card.addEventListener("blur", () => {
                this.popoverPreview.cancelShow();
                this.popoverPreview.scheduleHide();
            });

            card.addEventListener("click", (e: MouseEvent) => {
                void this.handleJumpToNote(item, e);
            });
            card.addEventListener("auxclick", (e: MouseEvent) => {
                if (e.button === 1) {
                    e.preventDefault();
                    void this.handleJumpToNote(item, e);
                }
            });
            card.addEventListener("keydown", (e: KeyboardEvent) => {
                if (e.key === "Escape") {
                    this.popoverPreview.hide();
                    return;
                }
                if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) {
                    e.preventDefault();
                    e.stopPropagation();
                    this.handleInsertLink(item);
                    return;
                }
                if (e.key === "Enter" || e.key === " ") {
                    e.preventDefault();
                    void this.handleJumpToNote(item, e);
                }
            });
        }
    }

    private translateLabel(code: string): string {
        if (code.startsWith('CONCEPT_BRIDGE:')) {
            const target = code.slice('CONCEPT_BRIDGE:'.length).trim();
            return `[[${target}]]`;
        }
        switch (code) {
            case 'MISSING_LINK': return t('LABEL_MISSING_LINK');
            case 'ISLAND_WAKE': return t('LABEL_ISLAND_WAKE');
            case 'CONCEPT_BRIDGE': return t('LABEL_CONCEPT_BRIDGE');
            case 'TOPIC_TAG': return t('LABEL_TOPIC_TAG');
            default: return code;
        }
    }

    private async handleJumpToNote(item: RadarCardItem, event?: MouseEvent | KeyboardEvent) {
        this.popoverPreview.hide();
        const file = this.plugin.app.vault.getAbstractFileByPath(item.path);
        if (!file || !(file instanceof TFile)) return;

        const isShift = event ? Boolean((event as MouseEvent).shiftKey) : false;
        const paneType = Keymap.isModEvent(event);
        let leaf: WorkspaceLeaf | null = null;

        if (isShift || paneType === 'tab') {
            leaf = this.plugin.app.workspace.getLeaf('tab');
        } else if (paneType) {
            leaf = this.plugin.app.workspace.getLeaf(paneType);
        } else {
            const activeView = this.plugin.app.workspace.getActiveViewOfType(MarkdownView);
            if (activeView && activeView.leaf && !(activeView.leaf.view instanceof RadarView)) {
                leaf = activeView.leaf;
            } else {
                const existingLeaves = this.plugin.app.workspace.getLeavesOfType('markdown');
                const found = existingLeaves.find(l => (l.view as MarkdownView)?.file?.path === file.path);
                if (found) {
                    leaf = found;
                } else {
                    leaf = this.plugin.app.workspace.getLeaf(false);
                    if (!leaf || leaf.view instanceof RadarView) {
                        leaf = this.plugin.app.workspace.getLeaf('tab');
                    }
                }
            }
        }

        if (!leaf) {
            leaf = this.plugin.app.workspace.getLeaf('tab');
        }

        await leaf.openFile(file);
        this.plugin.app.workspace.setActiveLeaf(leaf, { focus: true });

        if (leaf.view instanceof MarkdownView) {
            const editor = leaf.view.editor;
            editor.focus();
            const source = item.source_text || item.snippet.replace(/^\.\.\.|\.\.\.$/g, '').trim();
            const location = findFocusedSourceLines(editor.getValue(), source, item.focus_text);
            if (location) {
                editor.setCursor({ line: location.start, ch: 0 });
                editor.scrollIntoView({ from: { line: location.start, ch: 0 },
                    to: { line: location.end, ch: editor.getLine(location.end).length } }, true);
            } else {
                this.plugin.notify('action', t('MATCH_POSITION_UNAVAILABLE'), { timeoutMs: 2500 });
            }
        }
    }

    private findTargetMarkdownView(): MarkdownView | null {
        const workspace = this.plugin.app.workspace;
        const active = workspace.getActiveViewOfType(MarkdownView);
        if (active?.editor) return active;
        const activeFile = workspace.getActiveFile?.();
        const leaves = workspace.getLeavesOfType('markdown') || [];
        if (activeFile) {
            const matched = leaves.find(
                l => l.view instanceof MarkdownView && l.view.file?.path === activeFile.path
            );
            if (matched?.view instanceof MarkdownView) return matched.view;
        }
        const firstMd = leaves.find(l => l.view instanceof MarkdownView && l.view.editor);
        return firstMd?.view instanceof MarkdownView ? firstMd.view : null;
    }

    private handleInsertLink(item: RadarCardItem) {
        const view = this.findTargetMarkdownView();
        if (!view) {
            this.plugin.notify('action', t('CARD_INSERT_LINK_NO_EDITOR'), { timeoutMs: 2500 });
            return;
        }
        const editor = view.editor;
        const cursor = editor.getCursor();
        let link = `[[${item.title}]]`;
        const file = this.plugin.app.vault.getAbstractFileByPath(item.path);
        if (file instanceof TFile) {
            link = this.plugin.app.fileManager.generateMarkdownLink(file, view.file ? view.file.path : '');
        }
        editor.replaceRange(link, cursor);
        editor.setCursor({ line: cursor.line, ch: cursor.ch + link.length });
        editor.focus();
        const linkMsg = `${t('CARD_INSERT_LINK_NOTICE')}${link}`;
        this.plugin.notify('action', linkMsg, { timeoutMs: 1500 });
    }

    public showLoading() {
        this.isSearching = true;
        this.searchErrorEl?.addClass('is-hidden');
        if (this.scanNoteBtnEl) this.scanNoteBtnEl.disabled = false;
        if (this.scanBarEl) {
            this.scanBarEl.addClass("is-scanning");
        }
        if (this.indicatorEl && this.statusTextEl) {
            this.indicatorEl.className = 'semantix-status-indicator status-scanning';
            this.statusTextEl.setText(t('STATUS_SCANNING'));
        }
    }

    public updateNoteScanProgress(current: number, total: number) {
        this.isScanningNote = true;
        this.statusTextEl?.setText(t('SCAN_NOTE_PROGRESS', { current, total }));
        if (this.scanNoteBtnEl) {
            this.scanNoteBtnEl.disabled = false;
            this.scanNoteBtnEl.setText(t('SCAN_STOP'));
            this.scanNoteBtnEl.setAttribute('aria-label', t('SCAN_STOP'));
        }
    }

    public showScanCancelled() {
        this.clearLoading();
        this.searchInfoEl?.setText(t('SCAN_CANCELLED'));
        this.searchInfoEl?.removeClass('is-hidden');
        this.relatedContainerEl?.addClass('is-stale');
        this.discoverContainerEl?.addClass('is-stale');
    }

    public clearLoading() {
        this.isSearching = false;
        this.isScanningNote = false;
        if (this.scanNoteBtnEl) {
            this.scanNoteBtnEl.disabled = false;
            this.scanNoteBtnEl.setText(t('BTN_SCAN_NOTE'));
            this.scanNoteBtnEl.setAttribute('aria-label', t('BTN_SCAN_NOTE_TOOLTIP'));
        }
        if (this.scanBarEl) {
            this.scanBarEl.removeClass("is-scanning");
        }
        this.updateStatus(this.plugin.getConnectionStatus());
    }

    public updateStatus(status: 'connected' | 'disconnected' | 'syncing' | 'disabled') {
        const indexingActive = Boolean(this.plugin.getIndexingState?.().active);
        const phase = this.plugin.getEnginePhase?.() ?? (status === 'connected'
            ? (this.plugin.apiClient?.lastHealthResponse?.requires_rebuild ? 'rebuild_required' : 'ready')
            : status === 'syncing' ? (indexingActive ? 'indexing' : 'starting') : status);
        const engineConnected = phase === 'ready' || phase === 'ready_degraded'
            || phase === 'rebuild_required' || phase === 'indexing';
        const requiresRebuild = phase === 'rebuild_required';
        const visualStatus = phase === 'ready' || phase === 'ready_degraded' || phase === 'rebuild_required'
            ? 'connected'
            : phase === 'indexing' || phase === 'starting' || phase === 'loading_models'
                ? 'syncing' : phase === 'disabled' ? 'disabled' : 'disconnected';

        if (this.indicatorEl && this.statusTextEl) {
            if (!(this.isSearching && engineConnected && !requiresRebuild)) {
                this.indicatorEl.className = 'semantix-status-indicator';
                if (requiresRebuild) {
                    this.indicatorEl.classList.add('status-warning');
                    this.statusTextEl.setText(t('STATUS_REBUILD_NEEDED'));
                } else {
                    this.indicatorEl.classList.add(phase === 'ready_degraded' ? 'status-warning' : `status-${visualStatus}`);
                    let text = t('STATUS_DISCONNECTED');
                    if (phase === 'ready') text = t('STATUS_CONNECTED');
                    else if (phase === 'ready_degraded') text = t('STATUS_RERANKER_DEGRADED');
                    else if (phase === 'disabled') text = t('STATUS_DISABLED');
                    else if (phase === 'conflict') text = t('STATUS_CONFLICT');
                    else if (phase === 'auth_error') text = t('STATUS_AUTH_ERROR');
                    else if (phase === 'error') text = t('STATUS_ERROR');
                    else if (phase === 'indexing') text = t('STATUS_INDEXING');
                    else if (phase === 'starting' || phase === 'loading_models') text = t('STATUS_LOADING');
                    this.statusTextEl.setText(text);
                }
            }
        }
        this.refreshStateBanner(visualStatus);
        this.syncControlsAvailability(phase, indexingActive);
    }

    private syncControlsAvailability(
        phase: EnginePhase,
        indexingActive: boolean = false
    ) {
        const usable = phase === 'ready' || phase === 'ready_degraded' || phase === 'indexing';
        if (this.scanNoteBtnEl && !this.isScanningNote) {
            this.scanNoteBtnEl.disabled = !usable;
        }
        if (this.searchInputEl) {
            this.searchInputEl.disabled = !usable;
        }
        if (!usable) {
            this.searchErrorEl?.addClass('is-hidden');
            this.searchInfoEl?.addClass('is-hidden');
            this.chipsContainerEl?.addClass('is-hidden');
            this.contextSourceEl?.addClass('is-hidden');
        }
        const hasRenderedCards = Boolean(
            this.relatedContainerEl?.querySelectorAll('.semantix-radar-card').length
            || this.discoverContainerEl?.querySelectorAll('.semantix-radar-card').length
        );
        if (indexingActive && !hasRenderedCards && this.relatedContainerEl) {
            this.renderedItems?.delete(this.relatedContainerEl);
            this.relatedContainerEl.empty();
            this.relatedContainerEl.createEl('p', {
                text: t('INDEXING_EMPTY_HINT'),
                cls: 'semantix-empty-text'
            });
        }
        const hideEmptyStreams = (phase !== 'ready' && phase !== 'ready_degraded' && phase !== 'indexing') && !hasRenderedCards;
        this.contentAreaEl?.toggleClass('is-hidden', hideEmptyStreams);
    }

    private async startLocalEngine(button: HTMLButtonElement): Promise<void> {
        button.disabled = true;
        try {
            this.plugin.serviceManager.setUserIntentStopped(false);
            this.plugin.serviceManager.resetHealing();
            await this.plugin.serviceManager.start({ force: true });
        } catch (error) {
            console.error('Semantix: Could not start the local engine.', error);
        } finally {
            button.disabled = false;
            this.updateStatus(this.plugin.getConnectionStatus());
        }
    }

    public refreshStateBanner(statusOverride?: 'connected' | 'disconnected' | 'syncing' | 'disabled') {
        if (!this.stateBannerEl) return;
        const indexingActive = Boolean(this.plugin.getIndexingState?.().active);
        const status = statusOverride ?? this.plugin.getConnectionStatus?.() ?? 'disconnected';
        const phase = this.plugin.getEnginePhase?.() ?? (status === 'connected'
            ? (this.plugin.apiClient?.lastHealthResponse?.requires_rebuild ? 'rebuild_required' : 'ready')
            : status === 'syncing' ? (indexingActive ? 'indexing' : 'starting') : status);
        const requiresRebuild = phase === 'rebuild_required';

        if (requiresRebuild && !indexingActive) {
            this.stateBannerEl.empty();
            this.stateBannerEl.removeClass('is-hidden', 'is-info');
            this.stateBannerEl.addClass('is-warning');
            this.stateBannerEl.createSpan({ cls: 'semantix-state-banner-text', text: t('SIDEBAR_REBUILD_BANNER') });
            const actions = this.stateBannerEl.createDiv({ cls: 'semantix-state-banner-actions' });
            const settingsBtn = actions.createEl('button', { cls: 'mod-cta', text: t('SIDEBAR_BTN_OPEN_SETTINGS') });
            settingsBtn.addEventListener('click', () => this.plugin.openSettingsTab?.());
            return;
        }

        if (phase === 'disabled') {
            this.stateBannerEl.empty();
            this.stateBannerEl.removeClass('is-hidden', 'is-warning');
            this.stateBannerEl.addClass('is-info');
            this.stateBannerEl.createSpan({ cls: 'semantix-state-banner-text', text: t('SIDEBAR_DISABLED_HINT') });
            const actions = this.stateBannerEl.createDiv({ cls: 'semantix-state-banner-actions' });
            const canStartLocal = Platform?.isDesktop
                && this.plugin.settings?.backendMode === 'local'
                && Boolean(this.plugin.settings?.backendPath?.trim());
            if (canStartLocal) {
                const startBtn = actions.createEl('button', { cls: 'mod-cta', text: t('SIDEBAR_BTN_START_ENGINE') });
                startBtn.addEventListener('click', () => {
                    void this.startLocalEngine(startBtn);
                });
            }
            const settingsBtn = actions.createEl('button', { text: t('SIDEBAR_BTN_OPEN_SETTINGS') });
            settingsBtn.addEventListener('click', () => this.plugin.openSettingsTab?.());
            return;
        }

        if (phase === 'starting' || phase === 'loading_models') {
            this.stateBannerEl.empty();
            this.stateBannerEl.removeClass('is-hidden', 'is-warning');
            this.stateBannerEl.addClass('is-info');
            this.stateBannerEl.createSpan({ cls: 'semantix-state-banner-text', text: t('STATUS_BANNER_LOADING') });
            return;
        }

        if (phase === 'disconnected' || phase === 'conflict' || phase === 'auth_error' || phase === 'error') {
            this.stateBannerEl.empty();
            this.stateBannerEl.removeClass('is-hidden', 'is-warning', 'is-info');
            const isWarningPhase = phase === 'conflict' || phase === 'auth_error' || phase === 'error';
            this.stateBannerEl.addClass(isWarningPhase ? 'is-warning' : 'is-info');
            let hintText = t('SIDEBAR_DISCONNECTED_HINT');
            if (phase === 'conflict') hintText = t('SIDEBAR_CONFLICT_HINT');
            else if (phase === 'auth_error') hintText = t('SIDEBAR_AUTH_ERROR_HINT');
            else if (phase === 'error') hintText = t('SIDEBAR_ERROR_HINT');
            this.stateBannerEl.createSpan({ cls: 'semantix-state-banner-text', text: hintText });
            const actions = this.stateBannerEl.createDiv({ cls: 'semantix-state-banner-actions' });
            const canStartLocal = !isWarningPhase
                && Platform?.isDesktop
                && this.plugin.settings?.backendMode === 'local'
                && Boolean(this.plugin.settings?.backendPath?.trim());
            if (canStartLocal) {
                const startBtn = actions.createEl('button', { cls: 'mod-cta', text: t('SIDEBAR_BTN_START_ENGINE') });
                startBtn.addEventListener('click', () => {
                    void this.startLocalEngine(startBtn);
                });
            }
            const settingsBtn = actions.createEl('button', {
                cls: isWarningPhase ? 'mod-cta' : undefined,
                text: t('SIDEBAR_BTN_OPEN_SETTINGS')
            });
            settingsBtn.addEventListener('click', () => this.plugin.openSettingsTab?.());
            return;
        }

        const indexedCount = this.plugin.getIndexedDocCount?.();
        if ((phase === 'ready' || phase === 'ready_degraded') && !indexingActive && indexedCount === 0) {
            this.stateBannerEl.empty();
            this.stateBannerEl.removeClass('is-hidden', 'is-warning');
            this.stateBannerEl.addClass('is-info');
            this.stateBannerEl.createSpan({ cls: 'semantix-state-banner-text', text: t('SIDEBAR_EMPTY_INDEX_HINT') });
            const actions = this.stateBannerEl.createDiv({ cls: 'semantix-state-banner-actions' });
            const buildBtn = actions.createEl('button', { cls: 'mod-cta', text: t('SIDEBAR_BTN_BUILD_INDEX') });
            buildBtn.addEventListener('click', () => {
                void this.plugin.startFullIndexing({ skipConfirm: true });
            });
            return;
        }

        this.stateBannerEl.addClass('is-hidden');
    }

    public updateIndexingProgress(state: IndexingState) {
        if (!this.progressContainerEl || !this.progressBarEl || !this.progressTextEl || !this.progressCountEl) {
            return;
        }

        const shouldShowBox = state && state.active && state.total > 0 && (state.label === 'full' || state.total >= 5);
        if (shouldShowBox) {
            this.progressContainerEl.removeClass("is-hidden");
            const pct = Math.min(100, Math.max(0, Math.round((state.current / state.total) * 100)));
            this.progressBarEl.setCssStyles({ width: `${pct}%` });
            this.progressCountEl.setText(`(${state.current}/${state.total})`);
            const label = state.label === 'sync' ? t('PROGRESS_LABEL_SYNC') : t('PROGRESS_LABEL_INDEX');
            this.progressTextEl.setText(label);
            this.updateStatus('syncing');
        } else {
            this.progressContainerEl.addClass("is-hidden");
            this.progressBarEl.setCssStyles({ width: '0%' });
            if (state && state.active && state.total > 0) {
                this.updateStatus('syncing');
            } else {
                this.updateStatus(this.plugin.getConnectionStatus());
            }
        }
    }
}
