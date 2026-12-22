import { cleanMarkdown } from './markdown';

export interface LineRange {
    start: number;
    end: number;
}

export interface FocusedPreviewResult {
    heading: string;
    focusRange: LineRange;
    focusText: string;
    beforeContext: string;
    afterContext: string;
}

const HEADING_RE = /^#{1,6}\s+(.+)$/;
const LIST_ITEM_RE = /^\s*(?:[-*+]|\d+\.)\s+/;

/** Locate a unique full match in the current source, preserving original lines.
 * No guessed position is returned for edited text or duplicate passages.
 */
export function findSourceLines(
    rawText: string,
    sourceText: string,
    range?: LineRange
): LineRange | null {
    const normalize = (text: string) => cleanMarkdown(text).replace(/\s+/g, ' ').trim();
    const needle = normalize(sourceText);
    if (!needle) return null;
    const lines = rawText.replace(/\r\n?/g, '\n').split('\n');
    let firstLine = 0;
    if (lines[0] === '---') {
        const end = lines.indexOf('---', 1);
        if (end >= 0) firstLine = end + 1;
    }
    const minLine = range ? Math.max(firstLine, range.start) : firstLine;
    const maxLine = range ? Math.min(lines.length - 1, range.end) : lines.length - 1;
    if (minLine > maxLine) return null;

    let haystack = '';
    const offsets: { offset: number; line: number }[] = [];
    for (let line = minLine; line <= maxLine; line++) {
        const text = normalize(lines[line] || '');
        if (!text) continue;
        if (haystack) haystack += ' ';
        offsets.push({ offset: haystack.length, line });
        haystack += text;
    }
    const start = haystack.indexOf(needle);
    // In full-document mode require a unique match; within an already-unique chunk range take the first match.
    if (start < 0 || (!range && haystack.indexOf(needle, start + 1) >= 0)) return null;
    const lineAt = (position: number) => {
        let found = minLine;
        for (const entry of offsets) {
            if (entry.offset > position) break;
            found = entry.line;
        }
        return found;
    };
    return { start: lineAt(start), end: lineAt(start + needle.length - 1) };
}

/**
 * Two-stage locator:
 * 1. Anchor uniquely on `sourceText` (chunk-level anchor).
 * 2. Narrow to `focusText` within that chunk window when provided.
 */
export function findFocusedSourceLines(
    rawText: string,
    sourceText: string,
    focusText?: string
): LineRange | null {
    const chunkRange = findSourceLines(rawText, sourceText);
    if (!chunkRange) {
        return focusText ? findSourceLines(rawText, focusText) : null;
    }
    if (focusText && focusText.trim() && focusText.trim() !== sourceText.trim()) {
        const narrowed = findSourceLines(rawText, focusText, chunkRange);
        if (narrowed) return narrowed;
    }
    return chunkRange;
}

function extractNeighborBlock(lines: string[], fromLine: number, direction: -1 | 1, maxLines: number = 4): string {
    const result: string[] = [];
    let idx = fromLine;
    while (idx >= 0 && idx < lines.length && !lines[idx]?.trim()) {
        idx += direction;
    }
    if (idx < 0 || idx >= lines.length) return '';
    if (HEADING_RE.test(lines[idx] || '')) return '';

    while (idx >= 0 && idx < lines.length && result.length < maxLines) {
        const ln = lines[idx] || '';
        if (!ln.trim() || HEADING_RE.test(ln)) break;
        if (result.length > 0 && LIST_ITEM_RE.test(ln)) break;
        if (direction === -1) result.unshift(ln);
        else result.push(ln);
        idx += direction;
    }
    return result.join('\n').trim();
}

/**
 * Resolve bounded single-paragraph focus preview plus optional adjacent context blocks.
 * Guards against unbounded expansion across compact lists or headings.
 */
export function resolveFocusedPreview(
    rawText: string,
    sourceText: string,
    focusText?: string,
    maxExpandPerSide: number = 3
): FocusedPreviewResult | null {
    const location = findFocusedSourceLines(rawText, sourceText, focusText);
    if (!location) return null;

    const lines = rawText.replace(/\r\n?/g, '\n').split('\n');
    let heading = '';
    for (let i = 0; i <= location.start; i++) {
        const match = lines[i]?.match(HEADING_RE);
        if (match?.[1]) heading = match[1].trim();
    }

    let start = location.start;
    let end = location.end;

    // Expand upward within the same paragraph only (stop at blank, heading, list boundary, or max lines)
    let upSteps = 0;
    while (start > 0 && upSteps < maxExpandPerSide) {
        const currLine = lines[start] || '';
        const prevLine = lines[start - 1] || '';
        if (!prevLine.trim() || HEADING_RE.test(prevLine)) break;
        if (LIST_ITEM_RE.test(currLine) || LIST_ITEM_RE.test(prevLine)) break;
        start--;
        upSteps++;
    }

    // Expand downward within the same paragraph only
    let downSteps = 0;
    while (end + 1 < lines.length && downSteps < maxExpandPerSide) {
        const nextLine = lines[end + 1] || '';
        if (!nextLine.trim() || HEADING_RE.test(nextLine)) break;
        if (LIST_ITEM_RE.test(nextLine)) break;
        end++;
        downSteps++;
    }

    const focused = lines.slice(start, end + 1).join('\n').trim();
    const beforeContext = extractNeighborBlock(lines, start - 1, -1);
    const afterContext = extractNeighborBlock(lines, end + 1, 1);

    return {
        heading,
        focusRange: { start, end },
        focusText: focused,
        beforeContext,
        afterContext,
    };
}
