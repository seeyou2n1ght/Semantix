import { findSourceLines } from '../utils/source-location';
import { App, TFile, Keymap, HoverParent, setIcon } from 'obsidian';
import { RadarCardItem } from '../api/types';
import { t } from '../i18n/helpers';

export class PopoverPreview {
    private popoverEl: HTMLElement | null = null;
    private hideTimer: number | null = null;
    private showTimer: number | null = null;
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
        _onInsertLink: (item: RadarCardItem) => void,
        onOpenNote: (item: RadarCardItem, event?: MouseEvent) => void
    ) {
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

        // 1. 顶部标题栏与定位层级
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

        // 文件路径（支持 Mod+Hover 联动 Obsidian 原生预览）
        if (item.path) {
            const metaBar = header.createDiv({ cls: "semantix-popover-meta" });
            const folderIconEl = metaBar.createSpan({ cls: "semantix-popover-meta-icon" });
            if (typeof setIcon === 'function') setIcon(folderIconEl, 'folder');
            const pathEl = metaBar.createSpan({ cls: "semantix-popover-path", text: item.path });
            pathEl.addEventListener("mouseover", (e: MouseEvent) => {
                if (Keymap.isModifier(e, 'Mod') && app) {
                    this.hide();
                    app.workspace.trigger('hover-link', {
                        event: e,
                        source: 'semantix',
                        hoverParent: hoverParent ?? targetEl,
                        targetEl: pathEl,
                        linktext: item.path,
                    });
                }
            });
        }

        // 2. 来源片段；唯一匹配当前文件时再扩展为所在段落
        const body = this.popoverEl.createDiv({ cls: "semantix-popover-body" });
        const textEl = body.createEl("p", { text: item.snippet, cls: "semantix-popover-text" });

        const rect = targetEl.getBoundingClientRect();

        if (app && item.path) {
            const file = app.vault.getAbstractFileByPath(item.path);
            if (file instanceof TFile) {
                app.vault.cachedRead(file).then((rawText) => {
                    if (!this.popoverEl || !this.popoverEl.contains(textEl)) return;
                    const source = item.source_text || item.snippet.replace(/^\.\.\.|\.\.\.$/g, '').trim();
                    const location = findSourceLines(rawText, source);
                    if (!location) return;
                    const lines = rawText.split(/\r?\n/);
                    let heading = '';
                    for (let i = 0; i <= location.start; i++) {
                        const match = lines[i]?.match(/^#{1,6}\s+(.+)$/);
                        if (match?.[1]) heading = match[1].trim();
                    }
                    if (heading && headingEl) headingEl.setText(` › ${heading}`);
                    let start = location.start;
                    let end = location.end;
                    while (start > 0 && lines[start - 1]?.trim()) start--;
                    while (end + 1 < lines.length && lines[end + 1]?.trim()) end++;
                    textEl.setText(lines.slice(start, end + 1).join('\n').trim());
                    this.positionNear(rect);
                }).catch(() => {
                    // ignore
                });
            }
        }

        // 3. 底部操作指引
        this.popoverEl.createDiv({
            cls: "semantix-popover-footer-hint",
            text: t('POPOVER_CLICK_HINT')
        });

        // 统一点击处理：普通点击在当前窗口打开，Shift+点击在新标签页打开
        this.popoverEl.onclick = (e: MouseEvent) => {
            this.hide();
            this.onOpenNoteCallback?.(item, e);
        };
        this.popoverEl.onauxclick = (e: MouseEvent) => {
            if (e.button === 1) {
                this.hide();
                this.onOpenNoteCallback?.(item, e);
            }
        };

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
