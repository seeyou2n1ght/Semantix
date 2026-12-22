import { resolveFocusedPreview } from '../utils/source-location';
import { App, TFile, Keymap, HoverParent, setIcon } from 'obsidian';
import { RadarCardItem } from '../api/types';
import { t } from '../i18n/helpers';
import { renderHighlightedText } from './highlight';

export class PopoverPreview {
    private popoverEl: HTMLElement | null = null;
    private hideTimer: number | null = null;
    private showTimer: number | null = null;
    private onInsertLinkCallback?: (item: RadarCardItem) => void;
    private onOpenNoteCallback?: (item: RadarCardItem, event?: MouseEvent) => void;
    private readonly onWindowResize = () => this.hide();
    private resizeBound = false;

    constructor() {
        this.createPopoverElement();
    }

    private createPopoverElement() {
        if (this.popoverEl) return;
        this.popoverEl = document.body.createDiv({ cls: "semantix-popover-preview is-hidden" });

        this.popoverEl.addEventListener("mouseenter", () => {
            this.cancelHide();
        });
        this.popoverEl.addEventListener("mouseleave", () => {
            this.scheduleHide();
        });
        if (!this.resizeBound && typeof window !== 'undefined' && typeof window.addEventListener === 'function') {
            window.addEventListener('resize', this.onWindowResize);
            this.resizeBound = true;
        }
    }

    public setCallbacks(
        onInsertLink: (item: RadarCardItem) => void,
        onOpenNote: (item: RadarCardItem, event?: MouseEvent) => void
    ) {
        this.onInsertLinkCallback = onInsertLink;
        this.onOpenNoteCallback = onOpenNote;
    }

    public scheduleShow(
        targetEl: HTMLElement,
        item: RadarCardItem,
        app?: App,
        delayMs: number = 200,
        hoverParent?: HoverParent
    ) {
        this.cancelShow();
        this.cancelHide();
        this.showTimer = window.setTimeout(() => {
            this.show(targetEl, item, app, hoverParent);
        }, delayMs);
    }

    public cancelShow() {
        if (this.showTimer !== null) {
            window.clearTimeout(this.showTimer);
            this.showTimer = null;
        }
    }

    private positionNear(rect: DOMRect) {
        if (!this.popoverEl) return;
        const margin = 10;
        const vw = (typeof window !== 'undefined' && window.innerWidth) ? window.innerWidth : 1200;
        const vh = (typeof window !== 'undefined' && window.innerHeight) ? window.innerHeight : 800;
        const width = this.popoverEl.offsetWidth || 360;
        const height = this.popoverEl.offsetHeight || 280;

        let left = rect.left - width - margin;
        if (left < margin) {
            left = rect.right + margin;
        }
        left = Math.max(margin, Math.min(left, Math.max(margin, vw - width - margin)));

        let top = rect.top;
        if (top + height + margin > vh) {
            top = vh - height - margin;
        }
        top = Math.max(margin, top);

        this.popoverEl.style.setProperty('left', `${Math.round(left)}px`);
        this.popoverEl.style.setProperty('top', `${Math.round(top)}px`);
    }

    public show(targetEl: HTMLElement, item: RadarCardItem, app?: App, hoverParent?: HoverParent) {
        this.cancelShow();
        this.cancelHide();
        if (!this.popoverEl) this.createPopoverElement();
        if (!this.popoverEl) return;

        this.popoverEl.empty();

        const bindModHover = (el: HTMLElement) => {
            el.addEventListener("mouseover", (e: MouseEvent) => {
                if (Keymap.isModifier(e, 'Mod') && app) {
                    this.hide();
                    app.workspace.trigger('hover-link', {
                        event: e,
                        source: 'semantix',
                        hoverParent: hoverParent ?? targetEl,
                        targetEl: el,
                        linktext: item.path,
                    });
                }
            });
        };

        // 1. 顶部标题栏与定位层级（点击标题行打开，正文支持自由划词复制）
        const header = this.popoverEl.createDiv({ cls: "semantix-popover-header" });
        const titleRow = header.createDiv({ cls: "semantix-popover-title-row" });
        const cleanTitle = item.title
            ? item.title.replace(/\.md$/i, '')
            : item.path.split('/').pop()?.replace(/\.md$/i, '') || '';

        const titleLeft = titleRow.createDiv({ cls: "semantix-popover-title-group" });
        const docIconEl = titleLeft.createSpan({ cls: "semantix-popover-icon" });
        if (typeof setIcon === 'function') setIcon(docIconEl, 'file-text');
        titleLeft.createSpan({ cls: "semantix-popover-title", text: cleanTitle });
        const headingEl = titleLeft.createSpan({ cls: "semantix-popover-heading", text: "" });
        bindModHover(titleLeft);
        titleRow.addEventListener("click", (e: MouseEvent) => {
            this.hide();
            this.onOpenNoteCallback?.(item, e);
        });
        titleRow.addEventListener("auxclick", (e: MouseEvent) => {
            if (e.button === 1) {
                this.hide();
                this.onOpenNoteCallback?.(item, e);
            }
        });

        // 子目录笔记才显示路径行，根目录笔记不再重复显示文件名.md
        const slashIdx = item.path ? item.path.lastIndexOf('/') : -1;
        if (item.path && slashIdx > 0) {
            const metaBar = header.createDiv({ cls: "semantix-popover-meta" });
            const folderIconEl = metaBar.createSpan({ cls: "semantix-popover-meta-icon" });
            if (typeof setIcon === 'function') setIcon(folderIconEl, 'folder');
            const pathEl = metaBar.createSpan({ cls: "semantix-popover-path", text: item.path });
            bindModHover(pathEl);
            pathEl.addEventListener("click", (e: MouseEvent) => {
                this.hide();
                this.onOpenNoteCallback?.(item, e);
            });
        }

        // 2. 来源片段：默认仅聚焦核心命中段落并高亮关键词，支持按需展开前后上下文
        const body = this.popoverEl.createDiv({ cls: "semantix-popover-body" });
        const beforeContextEl = body.createEl("p", { cls: "semantix-popover-context is-hidden" });
        const textEl = body.createEl("p", { cls: "semantix-popover-text" });
        renderHighlightedText(textEl, item.focus_text || item.snippet, item.matched_terms || []);
        const afterContextEl = body.createEl("p", { cls: "semantix-popover-context is-hidden" });
        const contextToggleBtn = body.createEl("button", {
            cls: "semantix-popover-context-toggle is-hidden",
            text: t('POPOVER_EXPAND_CONTEXT'),
            attr: { type: "button" }
        });

        const rect = targetEl.getBoundingClientRect();

        if (app && item.path) {
            const file = app.vault.getAbstractFileByPath(item.path);
            if (file instanceof TFile) {
                app.vault.cachedRead(file).then((rawText) => {
                    if (!this.popoverEl || !this.popoverEl.contains(textEl)) return;
                    const source = item.source_text || item.snippet.replace(/^\.\.\.|\.\.\.$/g, '').trim();
                    const preview = resolveFocusedPreview(rawText, source, item.focus_text);
                    if (!preview) return;
                    if (preview.heading && headingEl) headingEl.setText(` › ${preview.heading}`);
                    renderHighlightedText(textEl, preview.focusText, item.matched_terms || []);

                    const hasBefore = Boolean(preview.beforeContext);
                    const hasAfter = Boolean(preview.afterContext);
                    if (hasBefore || hasAfter) {
                        if (hasBefore) beforeContextEl.setText(preview.beforeContext);
                        if (hasAfter) afterContextEl.setText(preview.afterContext);
                        let expanded = false;
                        contextToggleBtn.removeClass('is-hidden');
                        contextToggleBtn.addEventListener("click", (e: MouseEvent) => {
                            e.stopPropagation();
                            expanded = !expanded;
                            if (hasBefore) beforeContextEl.toggleClass('is-hidden', !expanded);
                            if (hasAfter) afterContextEl.toggleClass('is-hidden', !expanded);
                            contextToggleBtn.setText(expanded ? t('POPOVER_COLLAPSE_CONTEXT') : t('POPOVER_EXPAND_CONTEXT'));
                            this.positionNear(rect);
                        });
                    }
                    this.positionNear(rect);
                }).catch(() => {
                    // ignore
                });
            }
        }

        // 3. 精简底部操作栏（支持快捷插入双链或打开笔记，正文可自由划词复制）
        const footer = this.popoverEl.createDiv({ cls: "semantix-popover-footer" });
        footer.createSpan({
            cls: "semantix-popover-footer-hint",
            text: t('POPOVER_CLICK_HINT')
        });
        const footerActions = footer.createDiv({ cls: "semantix-popover-footer-actions" });
        const insertBtn = footerActions.createEl("button", {
            cls: "semantix-popover-action-btn",
            text: t('POPOVER_INSERT_LINK'),
            attr: { type: "button" }
        });
        insertBtn.addEventListener("click", (e: MouseEvent) => {
            e.stopPropagation();
            this.hide();
            this.onInsertLinkCallback?.(item);
        });
        const openBtn = footerActions.createEl("button", {
            cls: "semantix-popover-action-btn",
            text: t('POPOVER_OPEN_NOTE'),
            attr: { type: "button" }
        });
        openBtn.addEventListener("click", (e: MouseEvent) => {
            e.stopPropagation();
            this.hide();
            this.onOpenNoteCallback?.(item, e);
        });

        // 4. 先显示再按实际渲染宽高定位，避免裁切越界
        this.popoverEl.removeClass("is-hidden");
        this.popoverEl.addClass("is-visible");
        this.positionNear(rect);
    }

    public scheduleHide(delayMs: number = 200) {
        this.cancelHide();
        this.hideTimer = window.setTimeout(() => {
            this.hide();
        }, delayMs);
    }

    public cancelHide() {
        if (this.hideTimer !== null) {
            window.clearTimeout(this.hideTimer);
            this.hideTimer = null;
        }
    }

    public hide() {
        this.cancelShow();
        this.cancelHide();
        if (this.popoverEl) {
            this.popoverEl.removeClass("is-visible");
            this.popoverEl.addClass("is-hidden");
        }
    }

    public destroy() {
        this.cancelShow();
        this.cancelHide();
        if (this.resizeBound && typeof window !== 'undefined' && typeof window.removeEventListener === 'function') {
            window.removeEventListener('resize', this.onWindowResize);
            this.resizeBound = false;
        }
        if (this.popoverEl) {
            this.popoverEl.remove();
            this.popoverEl = null;
        }
    }
}
