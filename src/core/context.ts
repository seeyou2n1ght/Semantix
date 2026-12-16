import { Editor, MarkdownView, CachedMetadata, TagCache } from 'obsidian';
import { cleanMarkdown } from '../utils/markdown';
import { RadarContext } from '../api/types';

export type ContextTransitionType =
    | 'NEW_FILE'
    | 'NEW_HEADING'
    | 'NEW_PARAGRAPH'
    | 'LINE_CHANGE'
    | 'SAME_PARAGRAPH'
    | 'NOTE_MODE'
    | 'SELECTION';

export interface ContextSnapshot {
    transitionType: ContextTransitionType;
    context: RadarContext;
    contextId: string;
    cleanedText: string;
    paragraphLine: number;
    sourceKind?: 'selection' | 'line' | 'paragraph' | 'note';
    isTooShort?: boolean;
    rawExcerpt?: string;
}

export function extractTagsFromMetadata(metadata: CachedMetadata | null | undefined): string[] {
    const tags: string[] = [];
    if (metadata?.tags) {
        metadata.tags.forEach((t: TagCache) => tags.push(t.tag.replace(/^#/, '')));
    }
    if (metadata?.frontmatter?.tags) {
        const fTags: unknown = metadata.frontmatter.tags;
        if (Array.isArray(fTags)) {
            fTags.forEach((t: unknown) => tags.push(String(t).replace(/^#/, '')));
        } else if (typeof fTags === 'string') {
            fTags.split(',').forEach((t: string) => tags.push(t.trim().replace(/^#/, '')));
        }
    }
    return [...new Set(tags)];
}

export class ContextEngine {
    private lastFilePath: string | null = null;
    private lastHeading: string | null = null;
    private lastParagraphLine: number | null = null;
    private lastCursorLine: number | null = null;

    /**
     * 重置状态（例如关闭文件或失焦）
     */
    public reset() {
        this.lastFilePath = null;
        this.lastHeading = null;
        this.lastParagraphLine = null;
        this.lastCursorLine = null;
    }

    /**
     * 提取当前 Focus 上下文并计算跃迁类型（选区优先）
     */
    public captureFocusSnapshot(editor: Editor, view: MarkdownView): ContextSnapshot | null {
        const file = view.file;
        if (!file || file.extension !== 'md') return null;

        // 选区优先检查：若写作者主动高亮了一段文字，以选区内容为检索核心
        const selectionRaw = editor.getSelection();
        const selectionClean = selectionRaw ? cleanMarkdown(selectionRaw).trim() : '';
        const isSelectionActive = selectionClean.length >= 3;

        const cursor = editor.getCursor();
        const paragraphInfo = this.extractParagraph(editor, cursor.line);
        
        let cleanedText: string;
        let sourceKind: ContextSnapshot['sourceKind'];
        const currentLineRaw = editor.getLine(cursor.line);
        const currentLineClean = cleanMarkdown(currentLineRaw).trim();
        const paragraphClean = cleanMarkdown(paragraphInfo.text).trim();

        if (isSelectionActive) {
            cleanedText = selectionClean;
            sourceKind = 'selection';
        } else if (paragraphClean.length >= 3) {
            sourceKind = 'paragraph';
            cleanedText = this.windowParagraphAroundCursor(editor, cursor.line, paragraphInfo, paragraphClean, 260);
        } else {
            sourceKind = 'line';
            cleanedText = currentLineClean;
        }

        const isTooShort = cleanedText.length < 3;
        const rawExcerpt = isSelectionActive
            ? selectionClean
            : (cleanedText || currentLineClean || currentLineRaw.trim());

        const heading = this.findHeadingHierarchy(editor, cursor.line, view);
        const filePath = file.path;

        let transitionType: ContextTransitionType = 'SAME_PARAGRAPH';

        if (isSelectionActive) {
            transitionType = 'SELECTION';
        } else if (this.lastFilePath !== filePath) {
            transitionType = 'NEW_FILE';
        } else if (this.lastHeading !== heading) {
            transitionType = 'NEW_HEADING';
        } else if (this.lastParagraphLine !== paragraphInfo.startLine) {
            transitionType = 'NEW_PARAGRAPH';
        } else if (this.lastCursorLine !== cursor.line) {
            transitionType = 'LINE_CHANGE';
        } else {
            transitionType = 'SAME_PARAGRAPH';
        }

        this.lastFilePath = filePath;
        this.lastHeading = heading;
        this.lastParagraphLine = paragraphInfo.startLine;
        this.lastCursorLine = cursor.line;

        // 生成稳定的前端 context_id：同段落内移动光标保持稳定，避免高频抖动
        const safeHeading = (heading || 'root').replace(/[#^[\]|{}\\/<>:;`]/g, '_');
        const contextId = isSelectionActive
            ? `${filePath}#${safeHeading}#SEL_L${cursor.line}`
            : `${filePath}#${safeHeading}#P${paragraphInfo.startLine}`;

        const metadata = view.app.metadataCache.getFileCache(file);
        const tags = extractTagsFromMetadata(metadata);
        const resolved = view.app.metadataCache.resolvedLinks[filePath];
        const links = resolved ? Object.keys(resolved) : [];

        const context: RadarContext = {
            path: filePath,
            title: file.basename,
            heading: heading || undefined,
            text: cleanedText,
            tags,
            links,
            scope: 'focus'
        };

        return {
            transitionType,
            context,
            contextId,
            cleanedText,
            paragraphLine: paragraphInfo.startLine,
            sourceKind,
            isTooShort,
            rawExcerpt
        };
    }

    /**
     * 提取全篇笔记上下文 (Note Mode)
     */
    public captureNoteSnapshot(view: MarkdownView): ContextSnapshot | null {
        const file = view.file;
        if (!file || file.extension !== 'md') return null;

        const fullText = view.editor.getValue();
        const cleanedText = cleanMarkdown(fullText).trim();
        const isTooShort = cleanedText.length < 5;
        const rawExcerpt = cleanedText.slice(0, 50);

        const filePath = file.path;
        const contextId = `${filePath}#full_note`;

        const metadata = view.app.metadataCache.getFileCache(file);
        const tags = extractTagsFromMetadata(metadata);
        const resolved = view.app.metadataCache.resolvedLinks[filePath];
        const links = resolved ? Object.keys(resolved) : [];

        const context: RadarContext = {
            path: filePath,
            title: file.basename,
            text: cleanedText,
            tags,
            links,
            scope: 'note'
        };

        return {
            transitionType: 'NOTE_MODE',
            context,
            contextId,
            cleanedText,
            paragraphLine: 0,
            sourceKind: 'note',
            isTooShort,
            rawExcerpt
        };
    }

    /**
     * 判断是否为段落结构边界（空行、Markdown 标题、分隔线或代码块围栏），
     * 避免把紧邻正文的模板章节标题（如 DailyNote 的 ## Note / ## Event）混入段落正文。
     */
    private isParagraphBoundaryLine(line: string): boolean {
        const trimmed = line.trim();
        if (trimmed === '') return true;
        if (/^#{1,6}\s+/.test(trimmed)) return true;
        if (/^([-*_])\1{2,}$/.test(trimmed)) return true;
        if (/^(?:```|~~~)/.test(trimmed)) return true;
        return false;
    }

    /**
     * 提取光标所在段落（向上向下寻找空行或标题/分隔线边界）
     */
    private extractParagraph(editor: Editor, cursorLine: number): { text: string; startLine: number; endLine: number } {
        const currentLine = editor.getLine(cursorLine);
        if (this.isParagraphBoundaryLine(currentLine)) {
            return { text: currentLine, startLine: cursorLine, endLine: cursorLine };
        }

        let text = currentLine;
        let startLine = cursorLine;
        let endLine = cursorLine;

        let curr = cursorLine - 1;
        while (curr >= 0) {
            const line = editor.getLine(curr);
            if (this.isParagraphBoundaryLine(line)) break;
            text = line + '\n' + text;
            startLine = curr;
            curr--;
        }

        curr = cursorLine + 1;
        const total = editor.lineCount();
        while (curr < total) {
            const line = editor.getLine(curr);
            if (this.isParagraphBoundaryLine(line)) break;
            text = text + '\n' + line;
            endLine = curr;
            curr++;
        }

        return { text, startLine, endLine };
    }

    /**
     * 对超长段落以光标所在行为中心截取对称语义窗口，避免语义漂移或尾部截断
     */
    private windowParagraphAroundCursor(
        editor: Editor,
        cursorLine: number,
        paragraphInfo: { text: string; startLine: number; endLine: number },
        cleanedFull: string,
        maxLen: number = 260
    ): string {
        if (cleanedFull.length <= maxLen) {
            return cleanedFull;
        }
        const lines: string[] = [];
        for (let l = paragraphInfo.startLine; l <= paragraphInfo.endLine; l++) {
            lines.push(cleanMarkdown(editor.getLine(l)).trim());
        }
        const cursorIdx = Math.max(0, Math.min(lines.length - 1, cursorLine - paragraphInfo.startLine));
        let acc = lines[cursorIdx] || '';
        let up = cursorIdx - 1;
        let down = cursorIdx + 1;
        while (acc.length < maxLen && (up >= 0 || down < lines.length)) {
            if (up >= 0) {
                const candidate = lines[up] ? `${lines[up]}\n${acc}` : acc;
                if (candidate.length <= maxLen || acc.length < 80) {
                    acc = candidate;
                }
                up--;
            }
            if (down < lines.length && acc.length < maxLen) {
                const candidate = lines[down] ? `${acc}\n${lines[down]}` : acc;
                if (candidate.length <= maxLen || acc.length < 80) {
                    acc = candidate;
                }
                down++;
            }
        }
        return acc.length > maxLen ? acc.slice(0, maxLen).trim() : acc.trim();
    }

    /**
     * 构建光标处的完整标题层级栈（如 "H1 > H2 > H3"），与索引端 chunker 完全对称
     */
    private findHeadingHierarchy(editor: Editor, cursorLine: number, view?: MarkdownView): string | null {
        const stack: Array<{ level: number; heading: string }> = [];
        if (view && view.file) {
            const cache = view.app.metadataCache.getFileCache(view.file);
            const headings = cache?.headings;
            if (headings && headings.length > 0) {
                for (const h of headings) {
                    if (h.position.start.line > cursorLine) break;
                    while (stack.length > 0 && stack[stack.length - 1]!.level >= h.level) {
                        stack.pop();
                    }
                    stack.push({ level: h.level, heading: h.heading.trim() });
                }
                return stack.length > 0 ? stack.map(item => item.heading).join(' > ') : null;
            }
        }

        // 回退逻辑：向上扫描最多 150 行重建标题层级
        const minLine = Math.max(0, cursorLine - 150);
        for (let l = minLine; l <= cursorLine; l++) {
            const line = editor.getLine(l).trim();
            const match = line.match(/^(#{1,6})\s+(.+)$/);
            if (match && match[1] && match[2]) {
                const level = match[1].length;
                const heading = match[2].trim();
                while (stack.length > 0 && stack[stack.length - 1]!.level >= level) {
                    stack.pop();
                }
                stack.push({ level, heading });
            }
        }
        return stack.length > 0 ? stack.map(item => item.heading).join(' > ') : null;
    }
}
