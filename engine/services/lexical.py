"""Lexical tokenization, technical symbol protection, Vault-IDF query reduction, and snippet highlights."""
import math
import re
from collections import Counter
from functools import lru_cache
from typing import Dict, Iterable, List, Optional, Set, Tuple

import jieba

from config import ranking_config


# Pure function words only: domain vocabulary is weighted continuously via Vault IDF.
BASE_STOPWORDS = frozenset("""
的 了 在 是 和 与 或 也 都 就 不 有 这 那 我 你 他 她 它 们 个 上 下 中 来 去 到 说 要 会 能 对 着 过 从 把 给 向 而 但 如 所 以
为 于 之 其 者 等 时 地 得 啊 吗 呢 吧 呀 哦 哈 嗯 哎 唉 且 并 若 况 非 莫 既 怎么 如何 什么 为什么 哪里 什么时候 这样 那样 哪个 哪些
觉得 认为 就是 其实 大概 可能 虽然 但是 如果 由于 因此 所以 因为 既然 以此 不仅 而且 此外 或者 否则 还是 甚至 以及 至于 关于 对于 所谓 比如
例如 总之 最后 首先 其次 已经 曾经 正在 即将 刚刚 一直 总是 经常 偶尔 非常 相当 及其 更加 比较 稍微 几乎 所有 整个 一切 各种 各个 部分 一些
一点 有点 有点儿 有些 好多 若干 很多 只有 只要 无论 不管 即使
之所以 于是 然而 不过 并且 而是 哪怕 尽管 不论 依然 仍然 只是 同样 另外 这里 那里 这个 那个 这些 那些 我们 你们 他们 她们 它们 自己 之一 其中 之后 之前 以后 以前
a an the and or but if then else as at by for from in into of on to with
is are was were be been being do does did have has had this that these those
it its i me my we our you your he she they them their not no so very also
""".split())

# Protected technical symbols mapped symmetrically between indexing and querying.
_TECH_SYMBOL_REPLACEMENTS: Tuple[Tuple[re.Pattern, str, str], ...] = (
    (re.compile(r"(?<![a-zA-Z0-9_])c\+\+(?![a-zA-Z0-9_])", re.IGNORECASE), " tokcpp ", "C++"),
    (re.compile(r"(?<![a-zA-Z0-9_])c#(?![a-zA-Z0-9_])", re.IGNORECASE), " tokcsharp ", "C#"),
    (re.compile(r"(?<![a-zA-Z0-9_])f#(?![a-zA-Z0-9_])", re.IGNORECASE), " tokfsharp ", "F#"),
    (re.compile(r"(?<![a-zA-Z0-9_])\.net(?![a-zA-Z0-9_])", re.IGNORECASE), " tokdotnet ", ".NET"),
    (re.compile(r"(?<![a-zA-Z0-9_])next\.js(?![a-zA-Z0-9_])", re.IGNORECASE), " toknextjs ", "Next.js"),
    (re.compile(r"(?<![a-zA-Z0-9_])node\.js(?![a-zA-Z0-9_])", re.IGNORECASE), " toknodejs ", "Node.js"),
    (re.compile(r"(?<![a-zA-Z0-9_])vue\.js(?![a-zA-Z0-9_])", re.IGNORECASE), " tokvuejs ", "Vue.js"),
)

_TOKEN_TO_DISPLAY: Dict[str, str] = {
    "tokcpp": "C++",
    "tokcsharp": "C#",
    "tokfsharp": "F#",
    "tokdotnet": ".NET",
    "toknextjs": "Next.js",
    "toknodejs": "Node.js",
    "tokvuejs": "Vue.js",
}
for _protected_tok in _TOKEN_TO_DISPLAY:
    jieba.add_word(_protected_tok, freq=100000)

_REGISTERED_DOMAIN_TERMS: Set[str] = set()

_MARKDOWN_EMPHASIS_RE = re.compile(r"\*\*([^*]{2,40})\*\*|`([^`]{2,40})`|\[\[([^\]|]{2,40})(?:\|[^\]]+)?\]\]")


def normalize_tech_symbols(text: str) -> str:
    """Replace protected technical symbols with analyzer-safe tokens symmetrically."""
    if not text:
        return ""
    result = text
    for pattern, token, _ in _TECH_SYMBOL_REPLACEMENTS:
        result = pattern.sub(token, result)
    return result


def display_token(term: str) -> str:
    """Convert an internal protected token back to its readable form for UI display."""
    return _TOKEN_TO_DISPLAY.get(term.lower(), term)


def register_domain_terms(terms: Iterable[str]) -> int:
    """Inject Vault-derived CJK/mixed titles/headings/wikilinks into jieba without corrupting ASCII words."""
    added = 0
    for raw in terms:
        term = (raw or "").strip()
        if not term or len(term) < 2 or len(term) > 16:
            continue
        # jieba already preserves contiguous ASCII identifiers; adding short ASCII titles
        # like "ok" or "go" causes cut_for_search to split longer English words (e.g. "tailtoken").
        if term.isascii():
            continue
        key = term.lower()
        if key in _REGISTERED_DOMAIN_TERMS or key in BASE_STOPWORDS:
            continue
        if not any(ch.isalpha() for ch in term):
            continue
        jieba.add_word(term)
        _REGISTERED_DOMAIN_TERMS.add(key)
        added += 1
    return added


def tokenize_for_fts(text: str) -> str:
    """Tokenize text for LanceDB FTS with technical symbol protection and jieba search mode."""
    if not text:
        return ""
    protected = normalize_tech_symbols(text)
    return " ".join(part.strip() for part in jieba.cut_for_search(protected) if part.strip())


def query_terms(text: str, stopwords: Iterable[str] = ()) -> List[str]:
    """Extract deduplicated, stopword-filtered query tokens preserving technical symbols."""
    stops = BASE_STOPWORDS | {word.strip().lower() for word in stopwords if word and word.strip()}
    protected = normalize_tech_symbols(text or "")
    terms: List[str] = []
    seen: Set[str] = set()
    for part in jieba.cut(protected):
        token = part.strip().lower()
        if not token or token in stops or token in seen:
            continue
        if not any(char.isalpha() for char in token):
            continue
        if not all(char.isalnum() or char == "_" for char in token):
            continue
        terms.append(token)
        seen.add(token)
    return terms


def _extract_structural_boost_terms(
    raw_text: str,
    title: Optional[str] = None,
    heading: Optional[str] = None,
) -> Set[str]:
    boosted: Set[str] = set()
    for source in (title or "", heading or ""):
        if source:
            boosted.update(query_terms(source))
    for match in _MARKDOWN_EMPHASIS_RE.finditer(raw_text or ""):
        span = match.group(1) or match.group(2) or match.group(3) or ""
        if span:
            boosted.update(query_terms(span))
    return boosted


def select_weighted_query_terms(
    text: str,
    vault_idf: Optional[Dict[str, float]] = None,
    stopwords: Iterable[str] = (),
    title: Optional[str] = None,
    heading: Optional[str] = None,
    max_terms: int = ranking_config.QUERY_REDUCTION_MAX_TERMS,
    trigger_terms: int = ranking_config.QUERY_REDUCTION_TRIGGER_TERMS,
) -> Tuple[List[str], List[str]]:
    """
    Select FTS query terms and top display terms using Markdown structure prior * Vault IDF.

    Returns:
        (fts_terms, top_display_terms)
    """
    stops = BASE_STOPWORDS | {word.strip().lower() for word in stopwords if word and word.strip()}
    protected = normalize_tech_symbols(text or "")
    raw_tokens: List[str] = []
    for part in jieba.cut(protected):
        token = part.strip().lower()
        if not token or token in stops:
            continue
        if not any(char.isalpha() for char in token):
            continue
        if not all(char.isalnum() or char == "_" for char in token):
            continue
        raw_tokens.append(token)

    if not raw_tokens:
        return [], []

    tf = Counter(raw_tokens)
    unique_terms = list(dict.fromkeys(raw_tokens))
    idf_map = vault_idf or {}
    default_idf = (max(idf_map.values()) if idf_map else 2.0)
    structural_boost = _extract_structural_boost_terms(text or "", title=title, heading=heading)

    def term_weight(term: str) -> float:
        base_idf = idf_map.get(term, default_idf)
        struct_mult = 1.6 if term in structural_boost else 1.0
        len_mult = 1.15 if len(display_token(term)) >= 2 else 0.7
        tf_mult = 1.0 + 0.25 * math.log1p(tf[term])
        return base_idf * struct_mult * len_mult * tf_mult

    term_pos = {t: i for i, t in enumerate(unique_terms)}
    scored = sorted(unique_terms, key=lambda t: (-term_weight(t), term_pos[t]))
    fts_terms = scored[:max_terms] if len(unique_terms) > trigger_terms else unique_terms
    display_terms = [
        display_token(t)
        for t in scored
        if len(display_token(t)) >= 2 or t in _TOKEN_TO_DISPLAY
    ][:5]
    return fts_terms, display_terms


_SINGLE_ASCII_RE = re.compile(r"[a-zA-Z]")
_WORD_CHAR_RE = re.compile(r"[a-zA-Z0-9_]")


@lru_cache(maxsize=2048)
def _compiled_term_pattern(term: str) -> re.Pattern:
    if len(term) == 1:
        return re.compile(r"(?<!\S)" + re.escape(term) + r"(?!\S)", re.IGNORECASE)
    left = r"(?<![a-zA-Z0-9_])" if _WORD_CHAR_RE.match(term[0]) else ""
    right = r"(?![a-zA-Z0-9_])" if _WORD_CHAR_RE.match(term[-1]) else ""
    return re.compile(left + re.escape(term) + right, re.IGNORECASE)


def _eligible_match_terms(terms: Iterable[str], include_single_ascii: bool) -> List[str]:
    return [
        term for term in terms
        if len(term) >= 2 or (include_single_ascii and bool(_SINGLE_ASCII_RE.fullmatch(term)))
    ]


def matching_terms(snippet: str, terms: Iterable[str], *, include_single_ascii: bool = False) -> List[str]:
    """Find query terms present in snippet or pretokenized FTS text with safe ASCII boundaries."""
    normalized_snippet = normalize_tech_symbols(snippet or "")
    filtered = _eligible_match_terms(terms, include_single_ascii)
    if not filtered:
        return []
    return [term for term in filtered if _compiled_term_pattern(term).search(normalized_snippet)]


def lexical_idf_coverage(
    text: str,
    terms: Iterable[str],
    vault_idf: Optional[Dict[str, float]] = None,
) -> float:
    """
    Compute continuous IDF-weighted lexical coverage in [0, 1].
    Prevents a single ubiquitous/generic word from claiming full lexical credit.
    Uses identical term eligibility for numerator and denominator so single CJK chars
    cannot inflate the denominator with unmatched max-IDF weight.
    """
    term_list = _eligible_match_terms(dict.fromkeys(terms), include_single_ascii=True)
    if not term_list or not text:
        return 0.0
    matches = matching_terms(text, term_list, include_single_ascii=True)
    if not matches:
        return 0.0
    idf_map = vault_idf or {}
    default_idf = (max(idf_map.values()) if idf_map else 2.0)

    def _idf(t: str) -> float:
        return max(0.15, float(idf_map.get(t, default_idf)))

    total_idf = sum(_idf(t) for t in term_list)
    if total_idf <= 0:
        return 0.0
    matched_idf = sum(_idf(t) for t in matches)
    # Smooth saturation: matching most informative terms reaches 1.0,
    # while a single weak/frequent term receives proportionate partial credit.
    ratio = matched_idf / total_idf
    return min(1.0, round(ratio * 1.35, 6))


def highlight_terms(query: str, snippet: str, terms: Iterable[str]) -> List[str]:
    """Select concise, truthful overlapping terms for card UI highlighting."""
    matches = matching_terms(snippet, terms, include_single_ascii=False)
    readable = list(dict.fromkeys(display_token(t) for t in matches))
    q_lower = (query or "").lower()
    return sorted(
        readable,
        key=lambda term: (-len(term), q_lower.find(term.lower()) if term.lower() in q_lower else 10**6),
    )[:6]
