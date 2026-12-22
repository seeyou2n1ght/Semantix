/**
 * Lightweight Markdown cleaning that preserves document structure for chunking.
 * The backend relies on headings and paragraph boundaries to build better chunks,
 * so this cleaner removes noise but does not collapse the whole note into one line.
 */
function cleanMarkdownSegment(segment: string): string {
    let cleaned = segment;

    // 1. Strip inline code backticks while keeping code text
    cleaned = cleaned.replace(/`([^`\n]+)`/g, "$1");

    // 2. Remove Obsidian comments (%% ... %%)
    cleaned = cleaned.replace(/%%[\s\S]*?%%/g, "");

    // 3. Remove image/embed syntax
    cleaned = cleaned.replace(/!\[\[.*?\]\]/g, "");
    cleaned = cleaned.replace(/!\[.*?\]\(.*?\)/g, "");

    // 4. Convert wikilinks and normal links to visible text
    cleaned = cleaned.replace(/\[\[(.*?)\]\]/g, (_match: string, target: string): string => {
        const parts = target.split("|");
        return (parts.length > 1 ? parts[1] : parts[0]) ?? "";
    });
    cleaned = cleaned.replace(/\[(.*?)\]\(.*?\)/g, "$1");

    // 5. Strip common formatting markers but keep heading markers for chunking
    cleaned = cleaned.replace(/(\*\*|__)(.*?)\1/g, "$2");
    cleaned = cleaned.replace(/(\*|_)(.*?)\1/g, "$2");
    cleaned = cleaned.replace(/~~(.*?)~~/g, "$1");

    // 6. Remove quote and list markers while keeping each item on its own line
    cleaned = cleaned.replace(/^[>\-+*]\s+/gm, "");

    // 7. Remove well-formed HTML tags only (never swallow unclosed `<` comparisons like `< 0.5`)
    cleaned = cleaned.replace(/<\/?[a-zA-Z][a-zA-Z0-9-]*(?:\s[^>\n]*)?\/?>/g, "");

    // 8. Normalize whitespace without destroying headings or paragraph breaks
    cleaned = cleaned
        .split("\n")
        .map((line) => line.replace(/[ \t]+$/g, "").trimStart())
        .join("\n");

    cleaned = cleaned.replace(/\n[ \t]+\n/g, "\n\n");
    cleaned = cleaned.replace(/\n{3,}/g, "\n\n");
    cleaned = cleaned.replace(/[ \t]{2,}/g, " ");

    return cleaned;
}

export function cleanMarkdown(text: string): string {
    if (!text) return "";

    let normalized = text.replace(/\r\n?/g, "\n");

    // Remove YAML frontmatter
    normalized = normalized.replace(/^---\n[\s\S]*?\n---\n?/g, "");

    // Split by fenced code blocks (``` or ~~~) so code blocks stay intact for backend chunker
    const lines = normalized.split("\n");
    const outputParts: string[] = [];
    const proseBuf: string[] = [];
    const codeBuf: string[] = [];
    let fenceChar = "";
    let fenceLen = 0;

    const flushProse = () => {
        if (proseBuf.length === 0) return;
        outputParts.push(cleanMarkdownSegment(proseBuf.join("\n")));
        proseBuf.length = 0;
    };

    const flushCode = () => {
        if (codeBuf.length === 0) return;
        outputParts.push(codeBuf.join("\n"));
        codeBuf.length = 0;
    };

    for (const line of lines) {
        const trimmed = line.trim();
        const fenceMatch = trimmed.match(/^(`{3,}|~{3,})/);
        if (fenceMatch && fenceMatch[1]) {
            const marker = fenceMatch[1];
            const firstChar = marker.charAt(0);
            if (fenceChar) {
                codeBuf.push(line);
                if (firstChar === fenceChar && marker.length >= fenceLen && trimmed === marker) {
                    fenceChar = "";
                    fenceLen = 0;
                    flushCode();
                }
                continue;
            }
            flushProse();
            fenceChar = firstChar;
            fenceLen = marker.length;
            codeBuf.push(line);
            continue;
        }
        if (fenceChar) {
            codeBuf.push(line);
        } else {
            proseBuf.push(line);
        }
    }

    flushProse();
    flushCode();

    return outputParts
        .join("\n")
        .replace(/\n{3,}/g, "\n\n")
        .trim();
}
