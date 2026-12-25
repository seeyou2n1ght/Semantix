import logging
import math
import os
import re
import threading
import time
from collections import Counter
from typing import List, Dict, Any, Set, Optional, Tuple
from utils.chunker import split_into_chunks, _sliding_window_split
from storage.lancedb_storage import LanceDBStorage
from services.embedding_service import EmbeddingService, embedding_service
from services.lexical import BASE_STOPWORDS, query_terms, register_domain_terms

logger = logging.getLogger("semantix")


class IndexService:
    """
    负责文档预处理、分块、向量化编排、Vault 词法统计（连续 IDF + 结构词典）以及批量写入存储。
    """

    def __init__(self, storage: LanceDBStorage, embedding_svc: Optional[EmbeddingService] = None):
        self.storage = storage
        self.embedding_svc = embedding_svc or embedding_service
        self._idf_lock = threading.Lock()
        self._dirty_idf_vaults: Set[str] = set()
        self._idf_refresh_in_progress = False
        self._last_idf_refresh_at = 0.0
        self._idf_timer: Optional[threading.Timer] = None
        self._closed = False

    def close(self) -> None:
        """Cancel any pending background lexical stats refresh timer on shutdown."""
        with self._idf_lock:
            self._closed = True
            if self._idf_timer is not None:
                self._idf_timer.cancel()
                self._idf_timer = None

    def _schedule_deferred_idf_refresh_locked(self, delay_seconds: float, min_interval_seconds: float) -> None:
        if self._closed or self._idf_timer is not None:
            return
        timer = threading.Timer(
            max(0.05, delay_seconds),
            self._run_deferred_idf_refresh,
            args=(min_interval_seconds,),
        )
        timer.daemon = True
        self._idf_timer = timer
        timer.start()

    def _run_deferred_idf_refresh(self, min_interval_seconds: float) -> None:
        with self._idf_lock:
            self._idf_timer = None
            if self._closed:
                return
        self.maybe_refresh_vault_lexical_stats(min_interval_seconds=min_interval_seconds)

    def mark_vault_lexical_dirty(self, vault_id: str) -> None:
        if not vault_id:
            return
        with self._idf_lock:
            self._dirty_idf_vaults.add(vault_id)

    def maybe_refresh_vault_lexical_stats(self, min_interval_seconds: float = 45.0) -> None:
        """Throttled background refresh with trailing debounce so dirty vaults are never dropped."""
        with self._idf_lock:
            if self._closed or not self._dirty_idf_vaults:
                return
            if self._idf_refresh_in_progress:
                self._schedule_deferred_idf_refresh_locked(min_interval_seconds, min_interval_seconds)
                return
            elapsed = time.time() - self._last_idf_refresh_at
            if elapsed < min_interval_seconds:
                self._schedule_deferred_idf_refresh_locked(min_interval_seconds - elapsed, min_interval_seconds)
                return
            if self._idf_timer is not None:
                self._idf_timer.cancel()
                self._idf_timer = None
            vaults = sorted(self._dirty_idf_vaults)
            self._dirty_idf_vaults.clear()
            self._idf_refresh_in_progress = True
        failed_vaults: List[str] = []
        try:
            for vid in vaults:
                if self._closed:
                    break
                try:
                    self.compute_vault_lexical_stats(vid)
                except Exception as e:
                    logger.warning("Background IDF refresh failed for vault %s: %s", vid, e)
                    failed_vaults.append(vid)
        finally:
            with self._idf_lock:
                self._dirty_idf_vaults.update(failed_vaults)
                if not failed_vaults:
                    self._last_idf_refresh_at = time.time()
                self._idf_refresh_in_progress = False
                if self._dirty_idf_vaults and not self._closed:
                    self._schedule_deferred_idf_refresh_locked(min_interval_seconds, min_interval_seconds)

    def refresh_all_vault_lexical_stats(self) -> int:
        """Recompute continuous IDF and domain terms for every vault currently in storage."""
        vault_ids = self.storage.get_all_vault_ids() if hasattr(self.storage, "get_all_vault_ids") else []
        refreshed = 0
        for vid in vault_ids:
            try:
                self.compute_vault_lexical_stats(vid)
                refreshed += 1
            except Exception as e:
                logger.warning("Failed to refresh lexical stats for vault %s: %s", vid, e)
        with self._idf_lock:
            self._dirty_idf_vaults.difference_update(vault_ids)
            self._last_idf_refresh_at = time.time()
        return refreshed

    def upsert_documents(self, data: List[Dict[str, Any]]) -> Dict[str, Any]:
        """
        批量解析、分块、向量化并存入 LanceDB。
        采用原子隔离策略：仅当文档各分块成功向量化后，才将对应路径纳入待删除集合，
        避免单篇编码失败导致该文档旧索引被无辜删除。
        """
        if not data:
            return {"indexed_chunks": 0, "success_docs": 0, "failed_docs": []}

        all_chunk_data = []
        success_paths_by_vault: Dict[str, Set[str]] = {}
        failed_docs: List[str] = []

        # 预先把本批笔记的标题与双链目标词注入 jieba 领域词典，提升分词完整度
        batch_domain_terms: List[str] = []
        for item in data:
            path = item.get("path") or ""
            if path:
                base = os.path.splitext(os.path.basename(path))[0].strip()
                if base:
                    batch_domain_terms.append(base)
            for link in item.get("links") or []:
                link_base = os.path.splitext(os.path.basename(str(link)))[0].strip()
                if link_base:
                    batch_domain_terms.append(link_base)
        if batch_domain_terms:
            register_domain_terms(batch_domain_terms)

        # 第一阶段：解析全批文档并收集所有待向量化文本块，优先跨文档合并单次 GPU/CPU 批推理
        prepared_docs: List[Tuple[str, str, str, List[Any], List[Any], List[Tuple[str, str, int, str]], List[str]]] = []
        flat_texts: List[str] = []

        for item in data:
            vault_id = item.get("vault_id")
            path = item.get("path")
            text = item.get("text", "")
            tags = item.get("tags", [])
            links = item.get("links", [])

            if not vault_id or not path:
                logger.warning("Missing vault_id or path in upsert item")
                failed_docs.append(path or "unknown")
                continue

            if not text or not text.strip():
                success_paths_by_vault.setdefault(vault_id, set()).add(path)
                continue

            chunks_with_idx = split_into_chunks(text)
            is_heading_only_fallback = not chunks_with_idx
            if is_heading_only_fallback:
                chunks_with_idx = [
                    (part, part, index, "")
                    for index, part in enumerate(_sliding_window_split(text, 400, 50))
                    if part
                ]

            file_basename = os.path.basename(path)
            if file_basename.lower().endswith(".md"):
                file_basename = file_basename[:-3]

            # Contextual chunking: extract a concise document lead summary so later chunks in long notes
            # preserve core topic context without altering stored display text or index schema.
            doc_lead = ""
            if not is_heading_only_fallback and len(chunks_with_idx) > 1:
                first_chunk_text = (chunks_with_idx[0][1] or "").strip().replace("\n", " ")
                if len(first_chunk_text) >= 12:
                    doc_lead = first_chunk_text[:90].strip()

            chunks_for_encoding = []
            for chunk_pos, (_, child_text, _, h_str) in enumerate(chunks_with_idx):
                header_part = f" [{h_str}]" if h_str else ""
                context_part = (
                    f" ({doc_lead})"
                    if (chunk_pos > 0 and doc_lead and doc_lead[:24] not in child_text)
                    else ""
                )
                enriched_text = f"[{file_basename}]{header_part}{context_part}\n{child_text}"
                chunks_for_encoding.append(enriched_text)

            prepared_docs.append((vault_id, path, file_basename, tags, links, chunks_with_idx, chunks_for_encoding))
            flat_texts.extend(chunks_for_encoding)

        # 第二阶段：全批合并向量化；若任一异常或长度不匹配，自动退回单篇隔离向量化以保护健康文档
        doc_embeddings: Dict[int, List[List[float]]] = {}
        if flat_texts:
            try:
                batch_vectors = self.embedding_svc.encode(flat_texts)
                if len(batch_vectors) != len(flat_texts):
                    raise ValueError("Batch embedding count does not match prepared chunks")
                cursor = 0
                for idx, doc_entry in enumerate(prepared_docs):
                    count = len(doc_entry[6])
                    doc_embeddings[idx] = batch_vectors[cursor : cursor + count]
                    cursor += count
            except Exception as batch_err:
                logger.warning("Cross-document batch encode failed (%s); isolating per document.", batch_err)
                for idx, doc_entry in enumerate(prepared_docs):
                    path = doc_entry[1]
                    chunks_for_encoding = doc_entry[6]
                    try:
                        embeddings = self.embedding_svc.encode(chunks_for_encoding)
                        if len(embeddings) != len(chunks_for_encoding):
                            raise ValueError("Embedding count does not match document chunks")
                        doc_embeddings[idx] = embeddings
                    except Exception as e:
                        logger.error("Failed to encode chunks for %s: %s", path, e)
                        failed_docs.append(path)

        for idx, (vault_id, path, file_basename, tags, links, chunks_with_idx, _) in enumerate(prepared_docs):
            embeddings = doc_embeddings.get(idx)
            if embeddings is None:
                continue
            dir_name = os.path.dirname(path).replace("\\", "/").strip("/")
            for i, (parent_text, child_text, _, h_str) in enumerate(chunks_with_idx):
                full_semantic_path = f"{dir_name} > {file_basename}" if dir_name else file_basename
                if h_str:
                    full_semantic_path += f" > {h_str}"

                all_chunk_data.append(
                    {
                        "vault_id": vault_id,
                        "path": path,
                        "chunk_index": i,
                        "vector": embeddings[i],
                        "text": child_text,
                        "parent_text": parent_text,
                        "full_path": full_semantic_path,
                        "tags": tags,
                        "links": links,
                        "fts_tokens": self.storage.tokenize_for_fts(
                            f"{file_basename} {h_str} {child_text}"
                        ),
                    }
                )

            success_paths_by_vault.setdefault(vault_id, set()).add(path)

        if success_paths_by_vault:
            self.storage.replace_documents(all_chunk_data, success_paths_by_vault)
            logger.info("Indexed %d chunks from %d documents.", len(all_chunk_data), len(data))

        total_success_docs = sum(len(paths) for paths in success_paths_by_vault.values())
        return {
            "indexed_chunks": len(all_chunk_data),
            "success_docs": total_success_docs,
            "failed_docs": failed_docs,
        }

    def _extract_tokens(self, text: str) -> List[str]:
        return [
            term for term in query_terms(text)
            if len(term) >= 2 or re.fullmatch(r"[a-z]", term)
        ]

    @staticmethod
    def _extract_tokens_from_fts(fts_tokens: str, target_set: Set[str]) -> None:
        """Fast-path token extraction from pre-tokenized fts_tokens without invoking jieba."""
        for raw in fts_tokens.split():
            tok = raw.lower()
            if tok in BASE_STOPWORDS or tok in target_set:
                continue
            tok_len = len(tok)
            if tok_len == 1:
                if not ("a" <= tok <= "z"):
                    continue
            elif tok_len == 0:
                continue
            if not any(ch.isalpha() for ch in tok):
                continue
            if not all(ch.isalnum() or ch == "_" for ch in tok):
                continue
            target_set.add(tok)

    _STRUCTURAL_SPLIT_RE = re.compile(r"[\s_\-/\\.,:;!?()\[\]{}<>|·•、，。：；（）【】《》\"'#@+]+")

    @classmethod
    def _extract_structural_tokens(cls, text: str, vault_vocab: Set[str]) -> Set[str]:
        """Extract structural concept tokens without invoking jieba on the fts_tokens fast path."""
        tokens: Set[str] = set()
        if not text:
            return tokens
        for raw_piece in cls._STRUCTURAL_SPLIT_RE.split(text):
            piece = raw_piece.strip().lower()
            if len(piece) < 2 or piece.isdigit() or piece in BASE_STOPWORDS:
                continue
            if len(piece) <= 16:
                tokens.add(piece)
            if len(piece) > 2 and any("\u4e00" <= ch <= "\u9fff" for ch in piece):
                max_span = min(8, len(piece))
                for start in range(len(piece)):
                    for end in range(start + 2, min(len(piece), start + max_span) + 1):
                        sub = piece[start:end]
                        if sub in vault_vocab and sub not in BASE_STOPWORDS:
                            tokens.add(sub)
        return tokens

    def compute_vault_lexical_stats(self, vault_id: str) -> Dict[str, Any]:
        """计算 Vault 级连续 IDF 权重表与 Obsidian 结构短语词典（标题、层级、双链）。"""
        if self.storage.table is None or self.storage.table.count_rows() == 0:
            self.storage.set_vault_lexical_stats(vault_id, {}, [], 0)
            return {"total_docs": 0, "idf_terms": 0, "domain_terms": 0}
        try:
            where_clause = f"vault_id = '{self.storage._escape_sql_string(vault_id)}'"
            schema = getattr(self.storage.table, "schema", None)
            has_fts_col = False
            has_tags_col = False
            if schema is not None:
                try:
                    field_names = {getattr(f, "name", "") for f in schema}
                    has_fts_col = "fts_tokens" in field_names
                    has_tags_col = "tags" in field_names
                except TypeError:
                    has_fts_col = False
                    has_tags_col = False
            select_cols = ["fts_tokens", "path", "full_path", "links"] if has_fts_col else ["text", "path", "full_path", "links"]
            if has_tags_col:
                select_cols.append("tags")
            rows = (
                self.storage.table.search()
                .where(where_clause)
                .limit(None)
                .select(select_cols)
                .to_list()
            )

            doc_words: Dict[str, Set[str]] = {}
            doc_heading_segments: Dict[str, Set[str]] = {}
            fallback_doc_texts: Dict[str, List[str]] = {}
            domain_terms_set: Set[str] = set()
            structural_raw_texts: List[str] = []
            for row in rows:
                path = row.get("path")
                if not path:
                    continue
                fts_tok = row.get("fts_tokens")
                if fts_tok:
                    word_set = doc_words.setdefault(path, set())
                    self._extract_tokens_from_fts(fts_tok, word_set)
                else:
                    text = row.get("text")
                    if text:
                        fallback_doc_texts.setdefault(path, []).append(text)
                base = os.path.splitext(os.path.basename(path))[0].strip()
                if 2 <= len(base) <= 16:
                    domain_terms_set.add(base)
                if base:
                    structural_raw_texts.append(base)
                full_path = row.get("full_path") or ""
                dir_name = os.path.dirname(path).replace("\\", "/").strip("/")
                heading_start = 2 if dir_name else 1
                segments = [seg.strip() for seg in full_path.split(" > ") if seg.strip()]
                for idx, seg in enumerate(segments):
                    if idx >= heading_start:
                        doc_heading_segments.setdefault(path, set()).add(seg)
                    if 2 <= len(seg) <= 16:
                        domain_terms_set.add(seg)
                for link in row.get("links") or []:
                    link_base = os.path.splitext(os.path.basename(str(link)))[0].strip()
                    if 2 <= len(link_base) <= 16:
                        domain_terms_set.add(link_base)
                    if link_base:
                        structural_raw_texts.append(link_base)
                for tag in row.get("tags") or []:
                    tag_clean = str(tag).lstrip("#").strip()
                    if tag_clean:
                        structural_raw_texts.append(tag_clean.replace("/", " "))

            for path, chunks in fallback_doc_texts.items():
                combined = " ".join(chunks)
                doc_words.setdefault(path, set()).update(self._extract_tokens(combined))

            total_docs = len(doc_words)
            if total_docs == 0:
                domain_terms = sorted(domain_terms_set)
                register_domain_terms(domain_terms)
                self.storage.set_vault_lexical_stats(
                    vault_id, {}, domain_terms, 0, boilerplate_headings=[], structural_terms=[]
                )
                return {"total_docs": 0, "idf_terms": 0, "domain_terms": len(domain_terms)}

            df_counter = Counter()
            for words in doc_words.values():
                df_counter.update(words)
            vault_vocab = set(df_counter.keys())

            # 自动识别高频重复模板章节标题（如 DailyNote 的 Note / Event / Todo / 日志）
            heading_seg_df: Counter = Counter()
            for segs in doc_heading_segments.values():
                heading_seg_df.update(s.lower() for s in segs)

            boilerplate_segments: Set[str] = set()
            boilerplate_terms: Set[str] = set()
            for seg_lower, seg_df in heading_seg_df.items():
                if seg_df >= 4 and ((seg_df / total_docs) >= 0.12 or seg_df >= 8):
                    boilerplate_segments.add(seg_lower)
                    boilerplate_terms.add(seg_lower)
                    boilerplate_terms.update(self._extract_structural_tokens(seg_lower, vault_vocab))

            domain_terms = sorted(t for t in domain_terms_set if t.lower() not in boilerplate_segments)
            register_domain_terms(domain_terms)

            # 提取 Vault 结构位概念词（非模板标题、文件名、双链、标签中的词）用于 Focus 概念先验加权
            structural_terms_set: Set[str] = set()
            for segs in doc_heading_segments.values():
                for seg in segs:
                    if seg.lower() not in boilerplate_segments:
                        structural_raw_texts.append(seg)
            for raw_struct in structural_raw_texts:
                for tok in self._extract_structural_tokens(raw_struct, vault_vocab):
                    if tok not in boilerplate_terms:
                        structural_terms_set.add(tok)

            # 平滑连续 IDF：出现在大量笔记里的泛化词权重自然衰减，稀有专词权重高
            idf_map: Dict[str, float] = {}
            for term, df in df_counter.items():
                ratio = df / total_docs
                raw_idf = math.log((total_docs + 1.0) / (df + 1.0)) + 1.0
                # 对出现在 >= 45% 文档中的高频泛化词做平滑压制，无需硬切停用词
                if total_docs >= 5 and ratio >= 0.45:
                    raw_idf *= 0.35
                idf_map[term] = round(raw_idf, 4)

            boilerplate_list = sorted(boilerplate_terms)
            structural_list = sorted(structural_terms_set)
            self.storage.set_vault_lexical_stats(
                vault_id,
                idf_map,
                domain_terms,
                total_docs,
                boilerplate_headings=boilerplate_list,
                structural_terms=structural_list,
            )
            logger.info(
                "Computed lexical stats for vault %s (total_docs=%d, idf_terms=%d, domain_terms=%d, boilerplate_headings=%d, structural_terms=%d)",
                vault_id, total_docs, len(idf_map), len(domain_terms), len(boilerplate_list), len(structural_list),
            )
            return {
                "total_docs": total_docs,
                "idf_terms": len(idf_map),
                "domain_terms": len(domain_terms),
                "boilerplate_headings": len(boilerplate_list),
                "structural_terms": len(structural_list),
            }
        except Exception as e:
            logger.error("Error computing vault lexical stats: %s", e)
            raise

    def compute_vault_stopword_details(self, vault_id: str, threshold: float = 0.3) -> Dict[str, Any]:
        """兼容入口：更新连续 IDF 与领域词典，同时返回统计概要。"""
        stats = self.compute_vault_lexical_stats(vault_id)
        return {
            "words": [],
            "total_docs": stats["total_docs"],
            "min_doc_freq": 0,
            "threshold": threshold,
            "idf_terms": stats["idf_terms"],
            "domain_terms": stats["domain_terms"],
        }
