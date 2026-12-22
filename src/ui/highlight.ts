export function renderHighlightedText(container: HTMLElement, text: string, keywords: string[]): void {
    if (!keywords || keywords.length === 0) {
        container.setText(text);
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
        container.setText(text);
        return;
    }

    if (typeof container.empty === 'function') {
        container.empty();
    }
    const regex = new RegExp(`(${escaped.join('|')})`, 'gi');
    const parts = text.split(regex);

    for (const [index, part] of parts.entries()) {
        if (!part) continue;
        if (index % 2 === 1) {
            container.createEl("mark", { cls: "semantix-highlight", text: part });
        } else {
            container.appendText(part);
        }
    }
}
