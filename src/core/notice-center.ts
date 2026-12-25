import { Notice } from 'obsidian';

export type NoticeCategory = 'startup' | 'connection' | 'indexing' | 'action';

export interface NoticeOptions {
    /** 自动消失时长（ms），默认 3500ms；即使传 0 也会受 maxFallbackMs 兜底约束 */
    timeoutMs?: number;
    /** 同类别内相同文案的冷却去重窗口（ms），默认 0 表示不去重 */
    dedupeMs?: number;
    /** 若同类别当前有在显浮窗，原地更新文案而非新建堆叠 */
    replace?: boolean;
    /** 持久浮窗的硬超时兜底（ms），防止异常情况下右上角永久残留 */
    maxFallbackMs?: number;
}

interface SlotState {
    notice: Notice;
    message: string;
    shownAt: number;
    autoHideTimer: number | null;
}

/**
 * 统一右上角 Notice 调度器：
 * - 按类别（startup / connection / indexing / action）单槽替换，防止浮窗堆叠；
 * - 支持同类冷却去重；
 * - 强制为长驻浮窗添加兜底超时并在 onunload() 时统一清理，杜绝浮窗永久残留。
 */
export class NoticeCenter {
    private slots = new Map<NoticeCategory, SlotState>();
    private lastSent = new Map<string, number>();

    public show(category: NoticeCategory, message: string, options: NoticeOptions = {}): Notice | null {
        const trimmed = (message || '').trim();
        if (!trimmed) return null;

        const now = Date.now();
        const dedupeMs = options.dedupeMs ?? 0;
        const dedupeKey = `${category}\0${trimmed}`;
        if (dedupeMs > 0) {
            const prev = this.lastSent.get(dedupeKey);
            if (prev !== undefined && (now - prev) < dedupeMs) {
                return this.slots.get(category)?.notice ?? null;
            }
        }
        this.lastSent.set(dedupeKey, now);

        const timeoutMs = options.timeoutMs ?? 3500;
        const replace = options.replace ?? (category === 'startup' || category === 'connection');
        const existing = this.slots.get(category);

        if (replace && existing) {
            this.clearSlotTimer(existing);
            existing.notice.setMessage(trimmed);
            existing.message = trimmed;
            existing.shownAt = now;
            this.armAutoHide(category, existing, timeoutMs, options.maxFallbackMs);
            return existing.notice;
        }

        if (existing) {
            this.hideCategory(category);
        }

        const effectiveCtorTimeout = timeoutMs > 0 ? timeoutMs : 0;
        const notice = new Notice(trimmed, effectiveCtorTimeout);
        const slot: SlotState = {
            notice,
            message: trimmed,
            shownAt: now,
            autoHideTimer: null,
        };
        this.slots.set(category, slot);
        this.armAutoHide(category, slot, timeoutMs, options.maxFallbackMs);
        return notice;
    }

    /**
     * 更新启动期单槽提示：若为结束态则延迟 3s 自动收起，否则受 45s 硬超时兜底。
     */
    public updateStartup(message: string, isFinal: boolean = false): void {
        if (isFinal) {
            this.show('startup', message, {
                timeoutMs: 3000,
                replace: true,
            });
            return;
        }
        this.show('startup', message, {
            timeoutMs: 0,
            replace: true,
            maxFallbackMs: 45000,
        });
    }

    public hideCategory(category: NoticeCategory): void {
        const slot = this.slots.get(category);
        if (!slot) return;
        this.clearSlotTimer(slot);
        this.slots.delete(category);
        try {
            slot.notice.hide();
        } catch {
            // ignore
        }
    }

    public hideAll(): void {
        for (const category of Array.from(this.slots.keys())) {
            this.hideCategory(category);
        }
    }

    private armAutoHide(
        category: NoticeCategory,
        slot: SlotState,
        timeoutMs: number,
        maxFallbackMs?: number
    ): void {
        const hideAfter = timeoutMs > 0 ? timeoutMs : (maxFallbackMs ?? 45000);
        if (hideAfter <= 0) return;
        if (typeof window !== 'undefined' && typeof window.setTimeout === 'function') {
            slot.autoHideTimer = window.setTimeout(() => {
                slot.autoHideTimer = null;
                if (this.slots.get(category) === slot) {
                    this.slots.delete(category);
                    try {
                        slot.notice.hide();
                    } catch {
                        // ignore
                    }
                }
            }, hideAfter);
        }
    }

    private clearSlotTimer(slot: SlotState): void {
        if (slot.autoHideTimer !== null && typeof window !== 'undefined' && typeof window.clearTimeout === 'function') {
            window.clearTimeout(slot.autoHideTimer);
            slot.autoHideTimer = null;
        }
    }
}
