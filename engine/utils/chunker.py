import re
from typing import List, Tuple


def _is_table_block(block: str) -> bool:
    lines = [line.strip() for line in block.splitlines() if line.strip()]
    return bool(lines) and all(line.startswith("|") for line in lines)


_FENCE_RE = re.compile(r"^(`{3,}|~{3,})")


def _is_code_block(block: str) -> bool:
    return bool(_FENCE_RE.match(block.strip()))


def split_into_chunks(
    text: str, max_child_length: int = 400, overlap: int = 50, min_child_length: int = 120
) -> List[Tuple[str, str, int, str]]:
    """
    基于流式行级状态机切分 Markdown 文本，提取各级结构与正文段落。
    在同一标题作用域下贪心合并过短的相邻普通段落，降低碎片率并保留代码块与表格完整边界。

    Returns:
        List of (parent_text, child_text, parent_index, headers_str) tuples.
    """
    if not text:
        return []
    if max_child_length <= 0 or not 0 <= overlap < max_child_length:
        raise ValueError("Chunk length must be positive and overlap smaller than chunk length")

    lines = text.splitlines()
    raw_blocks: List[Tuple[str, str]] = []  # (block_text, header_str)
    header_stack: List[Tuple[int, str]] = []

    buffer: List[str] = []
    fence_char: str = ""
    fence_len: int = 0

    def flush_raw_block():
        if not buffer:
            return
        block_text = "\n".join(buffer).strip()
        buffer.clear()
        if not block_text:
            return
        header_str = " > ".join(title for _, title in header_stack)
        raw_blocks.append((block_text, header_str))

    heading_pattern = re.compile(r"^(#{1,6})\s+(.+)$")

    for line in lines:
        stripped = line.strip()

        # 代码块边界检测（支持 ``` 与 ~~~ 及 >=3 字符嵌套围栏）
        fence_match = _FENCE_RE.match(stripped)
        if fence_match:
            marker = fence_match.group(1)
            if fence_char:
                if marker[0] == fence_char and len(marker) >= fence_len and stripped == marker:
                    buffer.append(line)
                    fence_char = ""
                    fence_len = 0
                    flush_raw_block()
                    continue
            else:
                flush_raw_block()
                buffer.append(line)
                fence_char = marker[0]
                fence_len = len(marker)
                continue

        if fence_char:
            buffer.append(line)
            continue

        # 标题行匹配
        h_match = heading_pattern.match(stripped)
        if h_match:
            flush_raw_block()
            level = len(h_match.group(1))
            heading_title = h_match.group(2).strip()
            while header_stack and header_stack[-1][0] >= level:
                header_stack.pop()
            header_stack.append((level, heading_title))
            continue

        # 空行视为段落边界
        if not stripped:
            flush_raw_block()
            continue

        buffer.append(line)

    flush_raw_block()

    # 同标题下贪心合并过短的相邻普通段落，保护代码块与表格独立边界
    merged_blocks: List[Tuple[str, str]] = []
    target_merge_max = min(max_child_length, max(min_child_length * 2, 340))
    for block_text, header_str in raw_blocks:
        is_special = _is_code_block(block_text) or _is_table_block(block_text)
        if (
            merged_blocks
            and not is_special
            and min_child_length > 0
            and merged_blocks[-1][1] == header_str
            and not _is_code_block(merged_blocks[-1][0])
            and not _is_table_block(merged_blocks[-1][0])
            and (len(merged_blocks[-1][0]) < min_child_length or len(block_text) < min_child_length)
            and len(merged_blocks[-1][0]) + 2 + len(block_text) <= target_merge_max
        ):
            prev_text, prev_header = merged_blocks[-1]
            merged_blocks[-1] = (f"{prev_text}\n\n{block_text}", prev_header)
        else:
            merged_blocks.append((block_text, header_str))

    results: List[Tuple[str, str, int, str]] = []
    for parent_idx, (parent_text, header_str) in enumerate(merged_blocks):
        if len(parent_text) <= max_child_length:
            results.append((parent_text, parent_text, parent_idx, header_str))
        else:
            chunks = _sliding_window_split(parent_text, max_child_length, overlap)
            for child_text in chunks:
                if child_text:
                    results.append((parent_text, child_text, parent_idx, header_str))

    return results


def _sliding_window_split(text: str, max_len: int, overlap: int) -> List[str]:
    """带有重叠度的文本切分助手"""
    if not text:
        return []

    chunks = []
    start = 0
    text_len = len(text)

    while start < text_len:
        end = start + max_len
        chunk = text[start:end]

        if end < text_len:
            last_punc = -1
            for punc in ["。", "！", "？", ".", "!", "?", "\n"]:
                pos = chunk.rfind(punc)
                if pos > last_punc:
                    last_punc = pos

            if last_punc > (max_len * 0.8):
                end = start + last_punc + 1
                chunk = text[start:end]

        chunks.append(chunk.strip())
        if end >= text_len:
            break

        if overlap >= max_len:
            start = end
            continue

        prev_start = start
        raw_start = max(prev_start + 1, end - overlap)
        # Snap overlap start to a line or sentence boundary to avoid mid-word snippet heads
        snapped = raw_start
        back_floor = max(prev_start + 1, raw_start - 40)
        best_back = -1
        for sep in ("\n", "。", "！", "？", ".", "!", "?"):
            pos = text.rfind(sep, back_floor, raw_start)
            if pos > best_back:
                best_back = pos
        if best_back >= back_floor:
            snapped = best_back + 1
        else:
            fwd_ceil = min(end - 1, raw_start + max(16, overlap // 2))
            best_fwd = -1
            for sep in ("\n", "。", "！", "？", ".", "!", "?", " "):
                pos = text.find(sep, raw_start, fwd_ceil)
                if pos != -1 and (best_fwd == -1 or pos < best_fwd):
                    best_fwd = pos
            if best_fwd != -1 and best_fwd + 1 < end:
                snapped = best_fwd + 1

        while snapped < end and text[snapped] in " \t\r\n":
            snapped += 1
        start = snapped if prev_start < snapped < end else raw_start

    return chunks
