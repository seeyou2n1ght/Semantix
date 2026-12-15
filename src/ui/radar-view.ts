import { ItemView, WorkspaceLeaf, TFile, MarkdownView, Notice, HoverParent, HoverPopover, Keymap } from 'obsidian';
import SemantixPlugin, { IndexingState } from '../main';
import { RadarCardItem } from '../api/types';
import { t } from '../i18n/helpers';
import { PopoverPreview } from './popover-preview';
import { findSourceLines } from '../utils/source-location';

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
    private searchErrorEl!: HTMLElement;
    private searchInfoEl!: HTMLElement;
    private contextSourceEl!: HTMLElement;
    private isSearching = false;
    private isScanningNote = false;
    private renderedItems = new WeakMap<HTMLElement, string>();
    private progressContainerEl!: HTMLElement;
    private progressTextEl!: HTMLElement;
    private progressCountEl!: HTMLElement;
    private progressBarEl!: HTMLElement;
    private relatedHeaderEl!: HTMLElement;
    private relatedContainerEl!: HTMLElement;
    private discoverSectionEl!: HTMLElement;
    private discoverContainerEl!: HTMLElement;
    private popoverPreview: PopoverPreview;

    constructor(leaf: WorkspaceLeaf, plugin: SemantixPlugin) {
        super(leaf);
        this.plugin = plugin;
        this.popoverPreview = new PopoverPreview();
        this.popoverPreview.setCallbacks(
            (item) => this.handleInsertLink(item),
            (item, event) => { void this.handleJumpToNote(item, event); }
        );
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
        this.contextSourceEl = statusGroup.createSpan({ cls: 'semantix-context-source is-hidden' });

        // Note Mode 扫描按钮
        this.scanNoteBtnEl = topBar.createEl("button", {
            cls: "semantix-btn-scan-note",
            text: t('BTN_SCAN_NOTE'),
            attr: { "title": t('BTN_SCAN_NOTE_TOOLTIP'), "aria-label": t('BTN_SCAN_NOTE') }
        });
        this.scanNoteBtnEl.addEventListener("click", () => {
            if (this.isScanningNote) this.plugin.radar.cancelSearch();
            else void this.plugin.radar.triggerNoteScan();
        });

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
                title: t('SEARCH_CLEAR'),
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
        const contentArea = wrapper.createDiv({ cls: "semantix-content-area" });

        // 1. Related / Search Results 区域
        const relatedSection = contentArea.createDiv({ cls: "semantix-section" });
        this.relatedHeaderEl = relatedSection.createDiv({
            cls: "semantix-section-header",
            text: t('STREAM_RELATED_TITLE'),
            attr: { "title": t('STREAM_RELATED_TOOLTIP') }
        });
        this.relatedContainerEl = relatedSection.createDiv({ cls: "semantix-card-list" });
        this.relatedContainerEl.createEl("p", {
            text: t('WAITING_INPUT'),
            cls: "semantix-empty-text"
        });

        // 2. Discover 区域 (Focus 模式下自动折叠空态；Search 模式下隐藏)
        this.discoverSectionEl = contentArea.createDiv({ cls: "semantix-section" });
        this.discoverSectionEl.createDiv({
            cls: "semantix-section-header",
            text: t('STREAM_DISCOVER_TITLE'),
            attr: { "title": t('STREAM_DISCOVER_TOOLTIP') }
        });
        this.discoverContainerEl = this.discoverSectionEl.createDiv({ cls: "semantix-card-list" });
        this.discoverContainerEl.createEl("p", {
            text: t('DISCOVER_INITIAL'),
            cls: "semantix-empty-text"
        });

        this.updateStatus(this.plugin.getConnectionStatus());

        const initialIndexingState = this.plugin.getIndexingState();
        if (initialIndexingState && initialIndexingState.active) {
            this.updateIndexingProgress(initialIndexingState);
        }
    }

    async onClose() {
        this.popoverPreview.destroy();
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
        const unique = [...new Set(terms.map(term => term.trim()).filter(Boolean))].slice(0, 6);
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
                    title: t('CHIP_FOCUS_TOOLTIP', { term }),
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
                    title: t('CHIP_EXCLUDE_TOOLTIP', { term }),
                    "aria-label": t('CHIP_EXCLUDE_TOOLTIP', { term })
                }
            });
            dismissBtn.addEventListener("click", (e: MouseEvent) => {
                e.stopPropagation();
                this.plugin.radar.excludeChipTerm(term);
            });
        }
    }

    public updateContextBreadcrumb(filePath?: string, heading?: string,
        sourceKind?: 'selection' | 'line' | 'paragraph' | 'note', excerpt?: string) {
        if (!this.contextSourceEl) return;
        const source = filePath ? [filePath, heading].filter(Boolean).join(' › ') : '';
        const kind = sourceKind ? t(`CONTEXT_${sourceKind.toUpperCase()}` as 'CONTEXT_SELECTION') : '';
        const baseText = source ? `${t('CONTEXT_SOURCE')}: ${source}${kind ? ` · ${kind}` : ''}` : '';
        if (excerpt) {
            const cleanExcerpt = excerpt.length > 40 ? `${excerpt.slice(0, 40)}...` : excerpt;
            this.contextSourceEl.setAttribute?.('title', `${t('CONTEXT_EXCERPT_TOOLTIP')}: "${cleanExcerpt}"`);
            this.contextSourceEl.setAttribute?.('aria-label', `${baseText}. ${t('CONTEXT_EXCERPT_TOOLTIP')}: ${cleanExcerpt}`);
        } else {
            this.contextSourceEl.removeAttribute?.('title');
            this.contextSourceEl.removeAttribute?.('aria-label');
        }
        this.contextSourceEl.setText(baseText);
        this.contextSourceEl.toggleClass('is-hidden', !source);
    }

    public showInsufficientContext(
        contextPath?: string,
        contextHeading?: string,
        excerpt?: string,
        sourceKind?: 'selection' | 'line' | 'paragraph' | 'note'
    ) {
        this.clearLoading();
        this.searchErrorEl?.addClass('is-hidden');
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
                    ? t('STREAM_RELATED_EMPTY') : t('STREAM_DISCOVER_EMPTY');
                container.createEl("p", { text: emptyText, cls: "semantix-empty-text" });
                if (container === this.discoverContainerEl) {
                    this.discoverSectionEl?.addClass('is-hidden');
                }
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
        this.searchErrorEl?.addClass("is-hidden");
        this.relatedContainerEl?.removeClass("is-stale");
        this.discoverContainerEl?.removeClass("is-stale");
        this.updateContextBreadcrumb(
            queryMode === 'search' ? undefined : contextPath,
            queryMode === 'search' ? undefined : contextHeading,
            queryMode === 'search' ? undefined : sourceKind,
            queryText
        );
        this.renderQueryChips(queryTerms);

        if (this.searchInfoEl) {
            const messages = warnings.length ? [t('SEARCH_DEGRADED')] : [];
            if (partial) messages.unshift(t('SEARCH_PARTIAL'));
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
            this.discoverSectionEl?.toggleClass('is-hidden', discover.length === 0);
            this.renderCardList(this.discoverContainerEl, discover, t('STREAM_DISCOVER_EMPTY'));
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

    public resetForContext() {
        if (this.relatedContainerEl) this.renderedItems.delete(this.relatedContainerEl);
        if (this.discoverContainerEl) this.renderedItems.delete(this.discoverContainerEl);
        this.renderQueryChips([]);
        this.relatedHeaderEl?.setText(t('STREAM_RELATED_TITLE'));
        this.discoverSectionEl?.removeClass('is-hidden');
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

    private renderHighlightedSnippet(container: HTMLElement, snippet: string, keywords: string[]) {
        const p = container.createEl("p", { cls: "semantix-card-snippet" });
        if (!keywords || keywords.length === 0) {
            p.setText(snippet);
            return;
        }

        const escaped = [...new Set(keywords)]
            .filter(k => k.length >= 2)
            .sort((a, b) => b.length - a.length)
            .map(k => {
                const left = /^[a-zA-Z0-9_]/.test(k) ? '(?<![a-zA-Z0-9_])' : '';
                const right = /[a-zA-Z0-9_]$/.test(k) ? '(?![a-zA-Z0-9_])' : '';
                return left + k.replace(/[.*+?^${}()|[\]\\]/g, '\\$&') + right;
            });
        if (!escaped.length) {
            p.setText(snippet);
            return;
        }
        const regex = new RegExp(`(${escaped.join('|')})`, 'gi');
        const parts = snippet.split(regex);

        for (const [index, part] of parts.entries()) {
            if (!part) continue;
            if (index % 2 === 1) {
                p.createEl("mark", { cls: "semantix-highlight", text: part });
            } else {
                p.appendText(part);
            }
        }
    }

    private renderCardList(container: HTMLElement, items: RadarCardItem[], emptyText: string) {
        if (!container) return;
        const signature = JSON.stringify([items, emptyText]);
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

            // 顶行：左侧笔记名称，右侧快捷操作
            const headerRow = card.createDiv({ cls: "semantix-card-header-row" });
            const titleText = item.title ? item.title.replace(/\.md$/i, '') : item.path.split('/').pop()?.replace(/\.md$/i, '') || '';
            card.setAttribute("aria-label", `${titleText} (${item.path}). ${t('CARD_CLICK_OPEN')}`);
            headerRow.createSpan({
                cls: "semantix-card-title",
                text: titleText
            });

            const rightGroup = headerRow.createDiv({ cls: "semantix-card-header-right" });

            // 悬浮淡现的“引用”按钮
            const insertBtn = rightGroup.createEl("button", {
                cls: "semantix-card-action-btn mod-insert",
                text: "🔗",
                attr: {
                    "aria-label": t('CARD_INSERT_LINK')
                }
            });
            insertBtn.addEventListener("click", (e: MouseEvent) => {
                e.stopPropagation();
                this.handleInsertLink(item);
            });

            // 一键忽略此笔记（加入排除规则并立即移除）
            const ignoreBtn = rightGroup.createEl("button", {
                cls: "semantix-card-action-btn mod-ignore",
                text: "✕",
                attr: {
                    "title": t('CARD_IGNORE_NOTE'),
                    "aria-label": t('CARD_IGNORE_NOTE')
                }
            });
            ignoreBtn.addEventListener("click", (e: MouseEvent) => {
                e.stopPropagation();
                void this.plugin.addExclusionRule(item.path);
            });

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

            // 悬浮 Popover 预览
            card.addEventListener("mouseenter", (e: MouseEvent) => {
                if (Keymap.isModifier(e, 'Mod')) {
                    this.popoverPreview.hide();
                    this.app.workspace.trigger('hover-link', {
                        event: e,
                        source: 'semantix',
                        hoverParent: this,
                        targetEl: card,
                        linktext: item.path,
                        sourcePath: this.plugin.app.workspace.getActiveViewOfType(MarkdownView)?.file?.path,
                    });
                    return;
                }
                this.popoverPreview.scheduleShow(card, item, this.plugin.app, 200);
            });
            card.addEventListener("mousemove", (e: MouseEvent) => {
                if (Keymap.isModifier(e, 'Mod')) {
                    this.popoverPreview.hide();
                    this.app.workspace.trigger('hover-link', {
                        event: e,
                        source: 'semantix',
                        hoverParent: this,
                        targetEl: card,
                        linktext: item.path,
                        sourcePath: this.plugin.app.workspace.getActiveViewOfType(MarkdownView)?.file?.path,
                    });
                }
            });
            card.addEventListener("mouseleave", () => {
                this.popoverPreview.cancelShow();
                this.popoverPreview.scheduleHide();
            });
            card.addEventListener("focus", () => {
                this.popoverPreview.scheduleShow(card, item, this.plugin.app, 150);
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
            return `🌉 [[${target}]]`;
        }
        switch (code) {
            case 'MISSING_LINK': return t('LABEL_MISSING_LINK');
            case 'ISLAND_WAKE': return t('LABEL_ISLAND_WAKE');
            case 'CONCEPT_BRIDGE': return t('LABEL_CONCEPT_BRIDGE');
            case 'CROSS_DOMAIN': return t('LABEL_CROSS_DOMAIN');
            case 'DEEP_ECHO': return t('LABEL_DEEP_ECHO');
            case 'TOPIC_TAG': return t('LABEL_TOPIC_TAG');
            case 'SAME_FOLDER': return t('LABEL_SAME_FOLDER');
            case 'SHARED_TAGS': return t('LABEL_SHARED_TAGS');
            case 'KEYWORD_MATCH': return t('LABEL_KEYWORD_MATCH');
            case 'DEEP_SEMANTIC': return t('LABEL_DEEP_SEMANTIC');
            case 'CROSS_TOPIC': return t('LABEL_CROSS_TOPIC');
            case 'CROSS_FOLDER': return t('LABEL_CROSS_FOLDER');
            case 'UNLINKED': return t('LABEL_UNLINKED');
            case 'SERENDIPITY': return t('LABEL_SERENDIPITY');
            case 'RELEVANT': return t('LABEL_RELEVANT');
            case 'SHARED_CONCEPT': return t('LABEL_SHARED_CONCEPT');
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
            const location = findSourceLines(editor.getValue(), source);
            if (location) {
                editor.setCursor({ line: location.start, ch: 0 });
                editor.scrollIntoView({ from: { line: location.start, ch: 0 },
                    to: { line: location.end, ch: editor.getLine(location.end).length } }, true);
            } else {
                new Notice(t('MATCH_POSITION_UNAVAILABLE'), 2500);
            }
        }
    }

    private handleInsertLink(item: RadarCardItem) {
        const view = this.plugin.app.workspace.getActiveViewOfType(MarkdownView);
        if (!view) return;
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
        new Notice(`${t('CARD_INSERT_LINK_NOTICE')}${link}`, 1500);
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
            this.scanNoteBtnEl.setAttribute('title', t('SCAN_STOP'));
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
            this.scanNoteBtnEl.setAttribute('aria-label', t('BTN_SCAN_NOTE'));
            this.scanNoteBtnEl.setAttribute('title', t('BTN_SCAN_NOTE_TOOLTIP'));
        }
        if (this.scanBarEl) {
            this.scanBarEl.removeClass("is-scanning");
        }
        this.updateStatus(this.plugin.getConnectionStatus());
    }

    public updateStatus(status: 'connected' | 'disconnected' | 'syncing' | 'disabled') {
        if (this.isSearching && status === 'connected') return;
        if (!this.indicatorEl || !this.statusTextEl) return;
        this.indicatorEl.className = 'semantix-status-indicator';
        this.indicatorEl.classList.add(`status-${status}`);

        let text = t('STATUS_DISABLED');
        if (status === 'connected') text = t('STATUS_CONNECTED');
        else if (status === 'disconnected') text = t('STATUS_DISCONNECTED');
        else if (status === 'syncing') text = t('STATUS_SYNCING');
        this.statusTextEl.setText(text);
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

    public updateIndexStatus(_totalNotes: number, _lastUpdated?: string) {
        // 保留接口兼容性
    }
}
