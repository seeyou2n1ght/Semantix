"""Lexical tokenization, technical symbol protection, Vault-IDF query reduction, and snippet highlights."""
import math
import re
import threading
from collections import Counter
from functools import lru_cache
from typing import Dict, Iterable, List, Optional, Set, Tuple

import jieba
import jieba.posseg as pseg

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

_JIEBA_INIT_LOCK = threading.Lock()
_JIEBA_READY = False
_PENDING_DOMAIN_TERMS: Dict[str, str] = {}
_REGISTERED_DOMAIN_TERMS: Set[str] = set()


def _ensure_jieba_ready() -> None:
    """Lazily initialize jieba dictionary and flush any deferred protected/domain terms."""
    global _JIEBA_READY
    if _JIEBA_READY:
        return
    with _JIEBA_INIT_LOCK:
        if _JIEBA_READY:
            return
        for protected_tok in _TOKEN_TO_DISPLAY:
            jieba.add_word(protected_tok, freq=100000)
        if _PENDING_DOMAIN_TERMS:
            for key, term in list(_PENDING_DOMAIN_TERMS.items()):
                if key not in _REGISTERED_DOMAIN_TERMS:
                    jieba.add_word(term)
                    _REGISTERED_DOMAIN_TERMS.add(key)
            _PENDING_DOMAIN_TERMS.clear()
        _JIEBA_READY = True


def warmup_lexical() -> None:
    """Background warmup hook called after server startup to preload jieba off the import path."""
    _ensure_jieba_ready()

_MARKDOWN_EMPHASIS_RE = re.compile(r"\*\*([^*]{2,40})\*\*|`([^`]{2,40})`|\[\[([^\]|]{2,40})(?:\|[^\]]+)?\]\]")

# Common template section headings (e.g. DailyNote templates) that should not get heading boost
# or occupy Context Chips in focus mode, while remaining searchable when explicitly queried.
TEMPLATE_HEADING_TERMS = frozenset({
    "note", "notes", "event", "events", "todo", "todos", "task", "tasks",
    "daily", "dailynote", "log", "logs", "journal", "diary", "inbox",
    "memo", "summary", "review", "scratchpad", "plan", "plans", "thoughts",
    "日志", "记录", "随笔", "待办", "事件", "笔记", "每日", "日程", "清单",
    "备忘", "小结", "复盘", "总结", "计划", "想法", "今日", "当日",
})

# Low-signal conversational/pronoun/filler terms filtered from focus Context Chips (not hard FTS bans).
LOW_SIGNAL_DISPLAY_TERMS = frozenset({
    "所有人", "大家", "别人", "他人", "本身", "各自", "互相", "彼此",
    "依旧", "依然", "仍然", "今天", "昨天", "明天", "现在", "目前", "最近", "刚才",
    "时候", "地方", "东西", "事情", "情况", "方面", "一下", "一种", "一个",
    "开始", "继续", "进行", "出现", "发生", "变成", "成为", "得到", "受到",
    "带来", "造成", "导致", "产生", "存在", "具有", "拥有", "包括", "属于",
    "通过", "利用", "使用", "采用", "感觉", "发现", "看到", "听到", "知道",
    "了解", "希望", "想要", "打算", "准备", "决定", "表示", "说明", "证明",
    "以为", "似乎", "好像", "左右", "大约", "十分", "特别", "尤其", "许多",
    "大量", "不少", "基本", "应该", "需要", "可以", "能够", "无法", "没有",
    "不是", "不会", "不能", "不要", "一定", "必须", "当然", "确实", "本来",
    "原本", "一直", "其实", "就是", "还是", "或者", "因为", "所以", "但是",
    "叫做", "这是", "那是", "意思", "明白", "谢谢", "什么", "怎么", "为什么", "这样", "那样",
    "高度", "程度", "概念", "人士", "部分", "主要", "相关", "一般", "通常", "比较", "非常", "具体", "方式", "过程",
    "people", "everyone", "someone", "anyone", "something", "anything", "nothing",
    "today", "yesterday", "tomorrow", "still", "just", "really", "actually",
    "maybe", "probably", "always", "never", "often", "sometimes", "thing", "things",
    "all", "any", "each", "more", "most", "other", "some", "such", "than", "too",
    "only", "same", "own", "new", "old", "good", "bad", "big", "small", "high", "low",
    "long", "short", "first", "last", "next", "back", "well", "way", "use", "used", "using",
    "make", "made", "get", "got", "set", "see", "need", "want", "like", "know", "think",
    "look", "come", "take", "give", "find", "work", "time", "year", "day", "part", "case",
    "point", "fact", "hand", "place", "larger", "smaller", "better", "worse", "different",
    "important", "possible", "available", "common", "simple", "basic", "general", "specific",
    "certain", "various", "class", "header", "footer", "value", "type", "name", "item",
    "data", "list", "info", "test", "file", "line", "code", "text", "null", "true", "false",
    "return", "import", "const", "function", "var", "let", "reference", "example", "default",
    "option", "result", "error", "status", "check", "update", "create", "delete", "read",
    "write", "start", "stop", "open", "close",
    "can", "could", "will", "would", "shall", "should", "may", "might", "must",
    "what", "which", "who", "whom", "whose", "when", "where", "why", "how",
})

_TECH_SHORT_ASCII_ALLOWLIST = frozenset({
    "ai", "ml", "dl", "cv", "rl", "ui", "ux", "db", "os", "io", "ip", "js", "ts", "go",
    "ci", "cd", "qa", "vr", "ar", "xr", "3d", "2d", "5g", "4k", "8k", "pr", "mr", "bi",
    "hr", "pm", "op", "ec", "pc", "tv", "bt", "rf", "ir", "ac", "dc",
})

_CJK_ONLY_RE = re.compile(r"^[\u4e00-\u9fff]+$")
_CJK_LOW_VALUE_SUFFIXES = ("会", "了", "着", "过", "到", "成", "得", "的", "地", "吗", "呢", "吧", "呀")
_CJK_LOW_VALUE_LONG_SUFFIXES = ("出来", "回来", "下去", "起来", "进去", "过去", "不到", "不了")
_CJK_LOW_VALUE_PREFIXES = ("依旧", "依然", "仍然", "可能", "应该", "不会", "不能", "没有", "有点", "有些", "一直", "总是")

# POS tags representing grammatical function words / non-concept fillers in jieba.posseg.
_POS_DROP_FLAGS = frozenset({"r", "d", "c", "p", "u", "y", "e", "o", "f", "m", "q", "t", "b"})
_POS_CONTENT_FLAGS = frozenset({"n", "nr", "ns", "nt", "nz", "ng", "vn", "eng"})
_POS_WEAK_FLAGS = frozenset({"v", "a", "ad", "an"})


def _is_cjk_only(term: str) -> bool:
    return bool(_CJK_ONLY_RE.fullmatch(term))


def _is_low_signal_display_term(
    term: str,
    *,
    in_vault: bool,
    is_emphasized: bool,
    is_structural: bool,
    pos_flag: Optional[str],
    boilerplate: Set[str],
    suppressed: Set[str],
) -> bool:
    if term in suppressed or term in boilerplate or term in LOW_SIGNAL_DISPLAY_TERMS:
        return True
    if is_emphasized or is_structural or term in _TOKEN_TO_DISPLAY:
        return False
    if _is_cjk_only(term):
        if pos_flag in _POS_DROP_FLAGS:
            return True
        # HMM-glued unknown/colloquial CJK fragments (e.g. 升级成 / 依旧会 / 很久没 / 无所谓) receive flag "l"
        if pos_flag == "l":
            return True
        if term.endswith(_CJK_LOW_VALUE_LONG_SUFFIXES):
            return True
        if len(term) >= 2 and term.endswith("们"):
            return True
        if len(term) <= 3:
            if term.endswith(_CJK_LOW_VALUE_SUFFIXES) and not in_vault:
                return True
            if term.startswith(_CJK_LOW_VALUE_PREFIXES):
                return True
            # Common verb-complement fragments like 降到 / 看到 / 升级成 even if seen in vault,
            # without suppressing real nouns like 集成 / 生成 / 社会 / 发布会.
            if term.endswith(("着", "了", "得", "到")) and len(term) >= 2:
                return True
            if len(term) == 3 and term.endswith("成"):
                return True
    elif term.isascii() and len(term) == 2 and term not in _TECH_SHORT_ASCII_ALLOWLIST:
        return True
    return False


def normalize_tech_symbols(text: str) -> str:
    """Replace protected technical symbols with analyzer-safe tokens symmetrically."""
    if not text:
        return ""
    # Every protected technical symbol contains '+', '#', or '.'; skip 7 regex scans otherwise.
    if "+" not in text and "#" not in text and "." not in text:
        return text
    result = text
    for pattern, token, _ in _TECH_SYMBOL_REPLACEMENTS:
        result = pattern.sub(token, result)
    return result


def display_token(term: str) -> str:
    """Convert an internal protected token back to its readable form for UI display."""
    return _TOKEN_TO_DISPLAY.get(term.lower(), term)


def register_domain_terms(terms: Iterable[str], *, defer: bool = False) -> int:
    """Inject Vault-derived CJK/mixed titles/headings/wikilinks into jieba without corrupting ASCII words."""
    added = 0
    if defer and not _JIEBA_READY:
        with _JIEBA_INIT_LOCK:
            if not _JIEBA_READY:
                for raw in terms:
                    term = (raw or "").strip()
                    if not term or len(term) < 2 or len(term) > 16 or term.isascii():
                        continue
                    key = term.lower()
                    if key in _REGISTERED_DOMAIN_TERMS or key in _PENDING_DOMAIN_TERMS or key in BASE_STOPWORDS:
                        continue
                    if not any(ch.isalpha() for ch in term):
                        continue
                    _PENDING_DOMAIN_TERMS[key] = term
                    added += 1
                return added

    _ensure_jieba_ready()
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
    _ensure_jieba_ready()
    protected = normalize_tech_symbols(text)
    return " ".join(part.strip() for part in jieba.cut_for_search(protected) if part.strip())


def query_terms(text: str, stopwords: Iterable[str] = ()) -> List[str]:
    """Extract deduplicated, stopword-filtered query tokens preserving technical symbols."""
    _ensure_jieba_ready()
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
    boilerplate: Optional[Set[str]] = None,
) -> Tuple[Set[str], Set[str]]:
    """Return (structural_boost_terms, inline_emphasis_terms)."""
    ignored_heading_terms = boilerplate or set()
    boosted: Set[str] = set()
    emphasized: Set[str] = set()
    if title:
        boosted.update(t for t in query_terms(title) if t not in ignored_heading_terms)
    if heading:
        boosted.update(t for t in query_terms(heading) if t not in ignored_heading_terms)
    for match in _MARKDOWN_EMPHASIS_RE.finditer(raw_text or ""):
        span = match.group(1) or match.group(2) or match.group(3) or ""
        if span:
            span_terms = query_terms(span)
            boosted.update(span_terms)
            emphasized.update(span_terms)
    return boosted, emphasized


def select_weighted_query_terms(
    text: str,
    vault_idf: Optional[Dict[str, float]] = None,
    stopwords: Iterable[str] = (),
    title: Optional[str] = None,
    heading: Optional[str] = None,
    max_terms: int = ranking_config.QUERY_REDUCTION_MAX_TERMS,
    trigger_terms: int = ranking_config.QUERY_REDUCTION_TRIGGER_TERMS,
    boilerplate_headings: Optional[Iterable[str]] = None,
    query_mode: str = "focus",
    max_display_terms: int = 4,
    vault_structural_terms: Optional[Iterable[str]] = None,
    suppressed_display_terms: Optional[Iterable[str]] = None,
    idf_stats: Optional[Tuple[float, float]] = None,
) -> Tuple[List[str], List[str]]:
    """
    Select FTS query terms and top display terms using Markdown structure prior * Vault IDF * POS prior.

    Returns:
        (fts_terms, top_display_terms)
    """
    stops = BASE_STOPWORDS | {word.strip().lower() for word in stopwords if word and word.strip()}
    protected = normalize_tech_symbols(text or "")
    is_focus_mode = query_mode != "search"
    raw_tokens: List[str] = []
    token_pos_flags: Dict[str, str] = {}

    _ensure_jieba_ready()
    if is_focus_mode:
        for pair in pseg.cut(protected):
            token = pair.word.strip().lower()
            if not token or token in stops:
                continue
            if not any(char.isalpha() for char in token):
                continue
            if not all(char.isalnum() or char == "_" for char in token):
                continue
            raw_tokens.append(token)
            if token not in token_pos_flags:
                token_pos_flags[token] = pair.flag
    else:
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
    if idf_stats is not None:
        median_idf, max_idf = float(idf_stats[0]), float(idf_stats[1])
    elif idf_map:
        sorted_idfs = sorted(float(v) for v in idf_map.values())
        median_idf = sorted_idfs[len(sorted_idfs) // 2]
        max_idf = sorted_idfs[-1]
    else:
        median_idf = 2.0
        max_idf = 2.0

    boilerplate: Set[str] = set()
    vault_struct: Set[str] = set()
    suppressed: Set[str] = set()
    if is_focus_mode:
        if isinstance(boilerplate_headings, frozenset):
            boilerplate = set(TEMPLATE_HEADING_TERMS) | boilerplate_headings
        else:
            boilerplate = set(TEMPLATE_HEADING_TERMS) | {
                str(h).strip().lower() for h in (boilerplate_headings or ()) if h and str(h).strip()
            }
        if isinstance(vault_structural_terms, frozenset):
            vault_struct = vault_structural_terms  # type: ignore[assignment]
        else:
            vault_struct = {
                str(t).strip().lower() for t in (vault_structural_terms or ()) if t and str(t).strip()
            }
        suppressed = {
            str(t).strip().lower() for t in (suppressed_display_terms or ()) if t and str(t).strip()
        }

    structural_boost, inline_emphasis = _extract_structural_boost_terms(
        text or "", title=title, heading=heading, boilerplate=boilerplate
    )

    def _base_idf_for(term: str) -> float:
        if term in idf_map:
            return float(idf_map[term])
        # OOV terms must not outrank real in-vault concepts by receiving max(idf).
        # Technical ASCII/mixed identifiers (e.g. lgpiod, 15k) keep modest priority,
        # while unseen conversational CJK fragments (e.g. 升级成, 依旧会) are conservatively damped.
        if term in _TOKEN_TO_DISPLAY or not _is_cjk_only(term):
            return min(max_idf, median_idf * 1.15)
        if term in inline_emphasis or term in vault_struct:
            return median_idf
        return median_idf * 0.55

    def _pos_weight_for(term: str) -> float:
        if not is_focus_mode:
            return 1.0
        if term in _TOKEN_TO_DISPLAY or not _is_cjk_only(term):
            return 1.15
        flag = token_pos_flags.get(term)
        if not flag:
            return 1.0
        if flag in _POS_CONTENT_FLAGS:
            return 1.15
        if flag in _POS_DROP_FLAGS:
            return 0.45
        if flag in _POS_WEAK_FLAGS and term not in vault_struct and term not in inline_emphasis:
            return 0.85
        return 1.0

    def term_weight(term: str) -> float:
        base_idf = _base_idf_for(term)
        struct_mult = 1.6 if term in structural_boost else 1.0
        vault_struct_mult = 1.25 if term in vault_struct else 1.0
        pos_mult = _pos_weight_for(term)
        boilerplate_mult = 0.45 if term in boilerplate else 1.0
        suppressed_mult = 0.35 if term in suppressed else 1.0
        len_mult = 1.15 if len(display_token(term)) >= 2 else 0.7
        tf_mult = 1.0 + 0.25 * math.log1p(tf[term])
        return (
            base_idf
            * struct_mult
            * vault_struct_mult
            * pos_mult
            * boilerplate_mult
            * suppressed_mult
            * len_mult
            * tf_mult
        )

    term_pos = {t: i for i, t in enumerate(unique_terms)}
    scored = sorted(unique_terms, key=lambda t: (-term_weight(t), term_pos[t]))
    fts_terms = scored[:max_terms] if len(unique_terms) > trigger_terms else unique_terms

    display_candidates = [
        t for t in scored
        if (len(display_token(t)) >= 2 or t in _TOKEN_TO_DISPLAY)
        and (
            not is_focus_mode
            or not _is_low_signal_display_term(
                t,
                in_vault=(t in idf_map),
                is_emphasized=(t in inline_emphasis),
                is_structural=(t in vault_struct),
                pos_flag=token_pos_flags.get(t),
                boilerplate=boilerplate,
                suppressed=suppressed,
            )
        )
    ]
    # In focus mode when vault stats exist, prefer cross-note linkable terms (df >= 2) or
    # explicit structural/emphasized concepts over df == 1 singletons that only exist in the current note.
    if is_focus_mode and (idf_map or vault_struct):
        has_large_vault_idf = len(idf_map) >= 50 and max_idf >= 4.0

        def _display_tier(t: str) -> int:
            if t in vault_struct or t in inline_emphasis:
                return 0
            if t in idf_map:
                if has_large_vault_idf and float(idf_map[t]) >= max_idf - 1e-4:
                    return 1
                return 0
            if not _is_cjk_only(t):
                return 1
            return 2

        display_candidates.sort(
            key=lambda t: (
                _display_tier(t),
                -term_weight(t),
                term_pos[t],
            )
        )
    display_terms = [display_token(t) for t in display_candidates[:max_display_terms]]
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


def _needs_regex_boundary(term: str) -> bool:
    if len(term) == 1:
        return True
    return bool(_WORD_CHAR_RE.match(term[0]) or _WORD_CHAR_RE.match(term[-1]))


def matching_terms(snippet: str, terms: Iterable[str], *, include_single_ascii: bool = False) -> List[str]:
    """Find query terms present in snippet or pretokenized FTS text with safe ASCII boundaries."""
    filtered = _eligible_match_terms(terms, include_single_ascii)
    if not filtered or not snippet:
        return []
    normalized_snippet = normalize_tech_symbols(snippet)
    lowered = normalized_snippet.lower()
    matched: List[str] = []
    for term in filtered:
        t_low = term.lower()
        if t_low not in lowered:
            continue
        if not _needs_regex_boundary(term) or _compiled_term_pattern(term).search(normalized_snippet):
            matched.append(term)
    return matched


def precompute_idf_coverage_spec(
    terms: Iterable[str],
    vault_idf: Optional[Dict[str, float]] = None,
    *,
    max_idf: Optional[float] = None,
) -> Optional[Tuple[List[Tuple[str, str, bool, float]], float]]:
    """Precompute per-query term weights and boundary flags once across all candidates."""
    term_list = _eligible_match_terms(dict.fromkeys(terms), include_single_ascii=True)
    if not term_list:
        return None
    idf_map = vault_idf or {}
    if max_idf is not None:
        default_idf = float(max_idf)
    else:
        default_idf = max(idf_map.values()) if idf_map else 2.0

    weighted: List[Tuple[str, str, bool, float]] = []
    total_idf = 0.0
    for t in term_list:
        w = max(0.15, float(idf_map.get(t, default_idf)))
        total_idf += w
        weighted.append((t, t.lower(), _needs_regex_boundary(t), w))
    if total_idf <= 0:
        return None
    return weighted, total_idf


def lexical_idf_coverage(
    text: str,
    terms: Iterable[str],
    vault_idf: Optional[Dict[str, float]] = None,
    *,
    precomputed: Optional[Tuple[List[Tuple[str, str, bool, float]], float]] = None,
    is_pretokenized: bool = False,
) -> float:
    """
    Compute continuous IDF-weighted lexical coverage in [0, 1].
    Prevents a single ubiquitous/generic word from claiming full lexical credit.
    Uses identical term eligibility for numerator and denominator so single CJK chars
    cannot inflate the denominator with unmatched max-IDF weight.
    """
    if not text:
        return 0.0
    spec = precomputed if precomputed is not None else precompute_idf_coverage_spec(terms, vault_idf)
    if spec is None:
        return 0.0
    weighted, total_idf = spec
    normalized = text if is_pretokenized else normalize_tech_symbols(text)
    lowered = normalized.lower()
    token_set: Optional[Set[str]] = None

    matched_idf = 0.0
    for term, t_low, needs_boundary, weight in weighted:
        if t_low not in lowered:
            continue
        if not needs_boundary:
            matched_idf += weight
            continue
        if is_pretokenized:
            if token_set is None:
                token_set = set(lowered.split())
            if t_low in token_set:
                matched_idf += weight
                continue
        if _compiled_term_pattern(term).search(normalized):
            matched_idf += weight

    if matched_idf <= 0.0:
        return 0.0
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
