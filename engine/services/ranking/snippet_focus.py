"""
Lightweight (<1ms, zero-model) focused sub-paragraph selector.
Decouples indexing chunk granularity (min_child_length=120 merged blocks) from
display & preview granularity without rewriting `source_text` anchor identity.
"""
import re
from typing import Dict, Iterable, List, Optional, Tuple

_FENCE_RE = re.compile(r"^(`{3,}|~{3,})")
_LIST_ITEM_RE = re.compile(r"^\s*(?:[-*+]|\d+\.)\s+")
_HEADING_ONLY_RE = re.compile(r"^#{1,6}\s+.+$")
_WORD_RE = re.compile(r"[a-zA-Z0-9_+#.-]{2,}|[\u4e00-\u9fff]{2,}")


def _is_special_block(block: str) -> bool:
    stripped = block.strip()
    if not stripped:
        return True
    if _FENCE_RE.match(stripped):
        return True
    lines = [ln.strip() for ln in stripped.splitlines() if ln.strip()]
    return bool(lines) and all(ln.startswith("|") for ln in lines)


def split_display_segments(text: str) -> List[str]:
    """
    Split a merged chunk into natural display paragraphs while preserving
    fenced code blocks and Markdown tables intact.
    If a single block is a long compact list (>220 chars, >=3 items), split by list items.
    """
    if not text or not text.strip():
        return []

    raw = text.replace("\r\n", "\n").strip()
    lines = raw.split("\n")
    blocks: List[str] = []
    buf: List[str] = []
    fence_char = ""
    fence_len = 0

    def flush():
        if not buf:
            return
        joined = "\n".join(buf).strip()
        buf.clear()
        if joined:
            blocks.append(joined)

    for line in lines:
        stripped = line.strip()
        fence_match = _FENCE_RE.match(stripped)
        if fence_match:
            marker = fence_match.group(1)
            if fence_char:
                buf.append(line)
                if marker[0] == fence_char and len(marker) >= fence_len and stripped == marker:
                    fence_char = ""
                    fence_len = 0
                    flush()
                continue
            flush()
            buf.append(line)
            fence_char = marker[0]
            fence_len = len(marker)
            continue

        if fence_char:
            buf.append(line)
            continue

        if not stripped:
            flush()
            continue

        buf.append(line)

    flush()

    # If a single non-special block is a compact Markdown list (>120 chars, >=3 items), split into individual items
    expanded: List[str] = []
    for block in blocks:
        if len(blocks) == 1 and len(block) > 120 and not _is_special_block(block):
            item_lines = block.split("\n")
            list_starts = [i for i, ln in enumerate(item_lines) if _LIST_ITEM_RE.match(ln)]
            if len(list_starts) >= 3:
                if list_starts[0] > 0:
                    prefix = "\n".join(item_lines[: list_starts[0]]).strip()
                    if prefix:
                        expanded.append(prefix)
                for idx, start_line in enumerate(list_starts):
                    end_line = list_starts[idx + 1] if idx + 1 < len(list_starts) else len(item_lines)
                    item = "\n".join(item_lines[start_line:end_line]).strip()
                    if item:
                        expanded.append(item)
                continue
        expanded.append(block)

    return expanded


def truncate_snippet(text: str, max_length: int = 200) -> str:
    cleaned = text.strip() if text else ""
    if len(cleaned) <= max_length:
        return cleaned
    # Prefer cutting near sentence punctuation or whitespace
    window_start = max(0, max_length - 50)
    cut = -1
    for punc in ("。", "！", "？", ".", "!", "?", "\n", " "):
        pos = cleaned.rfind(punc, window_start, max_length)
        if pos > cut:
            cut = pos
    if cut > window_start:
        return cleaned[: cut + (0 if cleaned[cut] in (" ", "\n") else 1)].strip() + "..."
    return cleaned[:max_length].strip() + "..."


def select_focused_segment(
    source_text: str,
    *,
    query_text: str = "",
    matched_terms: Optional[Iterable[str]] = None,
    query_terms: Optional[Iterable[str]] = None,
    idf_map: Optional[Dict[str, float]] = None,
    max_snippet_length: int = 200,
) -> Tuple[str, str]:
    """
    Pick the single most relevant sub-paragraph from `source_text` for display & preview.
    Returns `(focus_text, snippet)`. Always preserves original text untouched when single-segment.
    """
    if not source_text or not source_text.strip():
        return "", ""

    segments = split_display_segments(source_text)
    if len(segments) <= 1:
        focus = segments[0] if segments else source_text.strip()
        return focus, truncate_snippet(focus, max_snippet_length)

    # Build weighted term list (matched_terms carry highest priority, then query_terms)
    weighted_terms: Dict[str, float] = {}
    for term in matched_terms or ():
        t = str(term).strip().lower()
        if len(t) >= 2:
            idf = float(idf_map.get(t, 1.5)) if idf_map else 1.5
            weighted_terms[t] = max(weighted_terms.get(t, 0.0), 2.0 * max(0.5, idf))
    for term in query_terms or ():
        t = str(term).strip().lower()
        if len(t) >= 2:
            idf = float(idf_map.get(t, 1.0)) if idf_map else 1.0
            weighted_terms[t] = max(weighted_terms.get(t, 0.0), 1.0 * max(0.5, idf))

    # Fallback tokens extracted directly from query_text when term lists are empty
    query_tokens: List[str] = []
    if query_text:
        query_tokens = [m.group(0).lower() for m in _WORD_RE.finditer(query_text)]

    best_idx = 0
    best_score = -1.0

    for idx, seg in enumerate(segments):
        seg_lower = seg.lower()
        score = 0.0

        for term, weight in weighted_terms.items():
            if term in seg_lower:
                score += weight

        if score == 0.0 and query_tokens:
            seen_q: set[str] = set()
            for tok in query_tokens:
                if tok in seen_q:
                    continue
                seen_q.add(tok)
                if tok in seg_lower:
                    score += 0.6

        # Mild preference against bare heading-only lines or tiny fragments when a substantive peer exists
        if _HEADING_ONLY_RE.match(seg.strip()):
            score -= 0.5
        elif len(seg) < 15:
            score -= 0.2

        # Tiny deterministic tie-breaker favoring earlier substantive segment
        score -= idx * 1e-4

        if score > best_score:
            best_score = score
            best_idx = idx

    focus = segments[best_idx]
    return focus, truncate_snippet(focus, max_snippet_length)
