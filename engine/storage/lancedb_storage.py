import logging
import os
import json
import threading
import time
import tempfile
from typing import List, Dict, Any, Set, Optional
import pyarrow as pa
import lancedb

logger = logging.getLogger("semantix")

COLLECTION_NAME = "semantix_notes"
INDEX_SCHEMA_VERSION = 2
VECTOR_INDEX_MIN_ROWS = 15000


class LanceDBStorage:
    """
    LanceDB 底层存储引擎：负责数据表初始化、Arrow Schema 与向量维度校验、
    FTS 索引维护、Vault 词法统计持久化、增删改查以及物理压缩优化。
    """

    @staticmethod
    def tokenize_for_fts(text: str) -> str:
        """带技术符号词保护与 Vault 领域词典的 FTS 搜索分词"""
        from services.lexical import tokenize_for_fts as lexical_tokenize_for_fts
        return lexical_tokenize_for_fts(text)

    def __init__(self, db_path: str = "./semantix_lance", dim: int = 512, allow_dim_mismatch: bool = False):
        logger.info("Initializing LanceDBStorage at %s (dim=%d, schema_version=%d)...", db_path, dim, INDEX_SCHEMA_VERSION)
        self.db_path = db_path
        self.dim = dim
        self.allow_dim_mismatch = allow_dim_mismatch
        self.schema_incompatible_reason: Optional[str] = None
        self.db = lancedb.connect(db_path)
        self._fts_rebuild_lock = threading.Lock()
        self._fts_rebuild_in_progress = False
        self._fts_dirty = False
        self._last_fts_rebuild_at = 0.0
        self._fts_timer: Optional[threading.Timer] = None
        self._closed = False
        self.stopword_file = os.path.join(db_path, "custom_stopwords.json")
        self.lexical_stats_file = os.path.join(db_path, "vault_lexical_stats.json")
        self.maintenance_meta_file = os.path.join(db_path, "maintenance_meta.json")
        self._stopword_lock = threading.Lock()
        self.vault_stopwords: Dict[str, Set[str]] = self._load_custom_stopwords()
        self.vault_lexical_stats: Dict[str, Dict[str, Any]] = self._load_lexical_stats()
        self._lexical_snapshot_cache: Dict[str, Dict[str, Any]] = {}
        self._rebuild_lexical_snapshot_cache()
        for entry in self.vault_lexical_stats.values():
            if isinstance(entry, dict) and entry.get("domain_terms"):
                from services.lexical import register_domain_terms
                register_domain_terms(entry["domain_terms"], defer=True)
        self.table = None
        self._init_collection()

    def close(self):
        """关闭数据库连接与清理"""
        try:
            with self._fts_rebuild_lock:
                self._closed = True
                if self._fts_timer is not None:
                    self._fts_timer.cancel()
                    self._fts_timer = None
            if hasattr(self, "db") and self.db is not None:
                logger.info("LanceDBStorage connection closing...")
                self.db = None
                self.table = None
        except Exception as e:
            logger.error("Error during LanceDBStorage shutdown: %s", e)

    def _init_collection(self):
        schema = pa.schema(
            [
                pa.field("vault_id", pa.string()),
                pa.field("path", pa.string()),
                pa.field("chunk_index", pa.int32()),
                pa.field("vector", pa.list_(pa.float32(), self.dim)),
                pa.field("text", pa.string()),
                pa.field("parent_text", pa.string()),
                pa.field("full_path", pa.string()),
                pa.field("tags", pa.list_(pa.string())),
                pa.field("links", pa.list_(pa.string())),
                pa.field("fts_tokens", pa.string()),
            ]
        )
        existing_tables = self.db.list_tables().tables

        if COLLECTION_NAME in existing_tables:
            self.table = self.db.open_table(COLLECTION_NAME)
            existing_fields = {field.name for field in self.table.schema}
            if any(f not in existing_fields for f in ["parent_text", "full_path", "tags", "links"]):
                raise RuntimeError("Incompatible index schema; back up and explicitly rebuild the index")
            if "fts_tokens" not in existing_fields and hasattr(self.table, "add_columns"):
                try:
                    self.table.add_columns({"fts_tokens": "text"})
                except Exception as e:
                    logger.warning("Could not add fts_tokens column to existing table: %s", e)
            vector_field = self.table.schema.field("vector") if "vector" in existing_fields else None
            existing_dim = getattr(vector_field.type, "list_size", None) if vector_field is not None else None
            if existing_dim is not None and existing_dim != self.dim:
                reason = (
                    f"Incompatible vector dimension: existing index uses {existing_dim}d, "
                    f"active model profile requires {self.dim}d. Please rebuild the index."
                )
                if not self.allow_dim_mismatch:
                    raise RuntimeError(reason)
                self.schema_incompatible_reason = reason
                logger.warning("%s", reason)
            else:
                self.schema_incompatible_reason = None
            logger.info("Table %s opened with verified schema.", COLLECTION_NAME)
        else:
            logger.info("Creating table %s with dim %d...", COLLECTION_NAME, self.dim)
            self.table = self.db.create_table(COLLECTION_NAME, schema=schema)
            self.schema_incompatible_reason = None
            logger.info("Table %s created successfully.", COLLECTION_NAME)

    def recreate_table_for_dim(self, new_dim: int):
        """Explicitly recreate table after user-confirmed clear when switching embedding dimensions."""
        if self.db is None:
            raise RuntimeError("Database connection is closed")
        self.dim = new_dim
        if COLLECTION_NAME in self.db.list_tables().tables:
            self.db.drop_table(COLLECTION_NAME)
        with self._stopword_lock:
            self._save_lexical_stats({})
            self.vault_lexical_stats = {}
            self._lexical_snapshot_cache.clear()
        self._invalidate_graph_cache(None)
        with self._fts_rebuild_lock:
            self._fts_dirty = False
            self._last_fts_rebuild_at = 0.0
        self.schema_incompatible_reason = None
        self._init_collection()

    def _escape_sql_string(self, s: str) -> str:
        s = s.replace("\x00", "")
        s = s.replace("\\", "\\\\")
        s = s.replace("'", "''")
        return s

    def _validate_identifier(self, value: str, name: str = "value") -> str:
        if not value or not isinstance(value, str):
            raise ValueError(f"Invalid {name}: must be a non-empty string")
        if any(ch in value for ch in [";", "--", "/*", "*/"]):
            raise ValueError(f"Invalid {name}: contains disallowed characters")
        return value

    def _load_json_file(self, path: str, label: str) -> Any:
        if os.path.exists(path):
            try:
                with open(path, "r", encoding="utf-8") as f:
                    return json.load(f)
            except Exception as e:
                logger.error("Failed to load %s: %s", label, e)
        return None

    def _save_json_atomic(self, path: str, payload: Any, prefix: str, label: str, indent: Optional[int] = None) -> None:
        temporary_path = None
        try:
            os.makedirs(self.db_path, exist_ok=True)
            with tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", dir=self.db_path, prefix=prefix, suffix=".tmp", delete=False
            ) as f:
                temporary_path = f.name
                json.dump(payload, f, ensure_ascii=False, indent=indent)
                f.flush()
                os.fsync(f.fileno())
            os.replace(temporary_path, path)
        except Exception as e:
            logger.error("Failed to save %s: %s", label, e)
            raise
        finally:
            if temporary_path is not None and os.path.exists(temporary_path):
                os.unlink(temporary_path)

    def get_last_maintenance_timestamp(self) -> float:
        """Return persisted epoch timestamp of the last completed DB maintenance (0.0 if never)."""
        data = self._load_json_file(self.maintenance_meta_file, "maintenance metadata")
        if isinstance(data, dict):
            try:
                return float(data.get("last_maintenance_ts", 0.0) or 0.0)
            except (TypeError, ValueError):
                return 0.0
        return 0.0

    def record_maintenance_timestamp(self, ts: Optional[float] = None) -> None:
        """Atomically persist the latest maintenance timestamp so short sessions still schedule maintenance."""
        now_ts = int(ts if ts is not None else time.time())
        try:
            self._save_json_atomic(
                self.maintenance_meta_file,
                {"last_maintenance_ts": now_ts},
                "maintenance-meta-",
                "maintenance metadata",
            )
        except Exception as e:
            logger.warning("Could not persist maintenance timestamp: %s", e)

    def _load_lexical_stats(self) -> Dict[str, Dict[str, Any]]:
        data = self._load_json_file(self.lexical_stats_file, "vault lexical stats")
        return data if isinstance(data, dict) else {}

    def _save_lexical_stats(self, stats_by_vault: Dict[str, Dict[str, Any]]):
        self._save_json_atomic(self.lexical_stats_file, stats_by_vault, "lexical-stats-", "vault lexical stats")

    @staticmethod
    def _build_lexical_snapshot(entry: Dict[str, Any]) -> Dict[str, Any]:
        raw_idf = entry.get("idf", {})
        idf: Dict[str, float] = raw_idf if isinstance(raw_idf, dict) else {}
        if idf:
            sorted_idfs = sorted(float(v) for v in idf.values())
            median_idf = sorted_idfs[len(sorted_idfs) // 2]
            max_idf = sorted_idfs[-1]
        else:
            median_idf = 2.0
            max_idf = 2.0
        raw_bh = entry.get("boilerplate_headings", [])
        boilerplate = (
            frozenset(str(t).strip().lower() for t in raw_bh if t)
            if isinstance(raw_bh, list)
            else frozenset()
        )
        raw_st = entry.get("structural_terms", [])
        structural = (
            frozenset(str(t).strip().lower() for t in raw_st if t)
            if isinstance(raw_st, list)
            else frozenset()
        )
        return {
            "idf": idf,
            "median_idf": median_idf,
            "max_idf": max_idf,
            "boilerplate_headings": boilerplate,
            "structural_terms": structural,
        }

    def _rebuild_lexical_snapshot_cache(self) -> None:
        self._lexical_snapshot_cache = {
            vid: self._build_lexical_snapshot(entry)
            for vid, entry in self.vault_lexical_stats.items()
            if isinstance(entry, dict)
        }

    def get_vault_lexical_snapshot(self, vault_id: str) -> Dict[str, Any]:
        """Return a zero-copy read-only snapshot of precomputed vault lexical stats for hot query paths."""
        with self._stopword_lock:
            snap = self._lexical_snapshot_cache.get(vault_id)
            if snap is not None:
                return snap
            entry = self.vault_lexical_stats.get(vault_id, {})
            if isinstance(entry, dict) and entry:
                snap = self._build_lexical_snapshot(entry)
                self._lexical_snapshot_cache[vault_id] = snap
                return snap
            return {
                "idf": {},
                "median_idf": 2.0,
                "max_idf": 2.0,
                "boilerplate_headings": frozenset(),
                "structural_terms": frozenset(),
            }

    def get_vault_idf(self, vault_id: str) -> Dict[str, float]:
        with self._stopword_lock:
            entry = self.vault_lexical_stats.get(vault_id, {})
            idf = entry.get("idf", {})
            return dict(idf) if isinstance(idf, dict) else {}

    def get_vault_boilerplate_headings(self, vault_id: str) -> Set[str]:
        with self._stopword_lock:
            snap = self._lexical_snapshot_cache.get(vault_id)
            if snap is not None:
                return set(snap["boilerplate_headings"])
            entry = self.vault_lexical_stats.get(vault_id, {})
            raw = entry.get("boilerplate_headings", [])
            return {str(t).strip().lower() for t in raw if t} if isinstance(raw, list) else set()

    def get_vault_structural_terms(self, vault_id: str) -> Set[str]:
        with self._stopword_lock:
            snap = self._lexical_snapshot_cache.get(vault_id)
            if snap is not None:
                return set(snap["structural_terms"])
            entry = self.vault_lexical_stats.get(vault_id, {})
            raw = entry.get("structural_terms", [])
            return {str(t).strip().lower() for t in raw if t} if isinstance(raw, list) else set()

    def set_vault_lexical_stats(
        self,
        vault_id: str,
        idf: Dict[str, float],
        domain_terms: List[str],
        total_docs: int,
        boilerplate_headings: Optional[List[str]] = None,
        structural_terms: Optional[List[str]] = None,
    ):
        with self._stopword_lock:
            entry = {
                "total_docs": total_docs,
                "idf": idf,
                "domain_terms": domain_terms,
                "boilerplate_headings": list(boilerplate_headings or []),
                "structural_terms": list(structural_terms or []),
            }
            updated = {
                **self.vault_lexical_stats,
                vault_id: entry,
            }
            self._save_lexical_stats(updated)
            self.vault_lexical_stats = updated
            self._lexical_snapshot_cache[vault_id] = self._build_lexical_snapshot(entry)

    def _load_custom_stopwords(self) -> Dict[str, Set[str]]:
        data = self._load_json_file(self.stopword_file, "custom stopwords")
        if isinstance(data, dict):
            return {vid: set(words) for vid, words in data.items()}
        if isinstance(data, list):
            return {"__default__": set(data)}
        return {}

    def _save_custom_stopwords(self, words_by_vault: Dict[str, Set[str]]):
        dump_data = {vid: sorted(words) for vid, words in words_by_vault.items()}
        self._save_json_atomic(self.stopword_file, dump_data, "stopwords-", "custom stopwords", indent=2)

    def get_vault_stopwords(self, vault_id: str) -> Set[str]:
        with self._stopword_lock:
            return set(self.vault_stopwords.get(vault_id, set()))

    def set_vault_stopwords(self, vault_id: str, words: List[str]):
        with self._stopword_lock:
            updated = {**self.vault_stopwords, vault_id: set(words)}
            self._save_custom_stopwords(updated)
            self.vault_stopwords = updated

    def count_notes(self, vault_id: Optional[str] = None) -> int:
        try:
            if self.table is None or self.table.count_rows() == 0:
                logger.info("count_notes: table empty or None (vault_id=%s)", vault_id)
                return 0
            import pyarrow.compute as pc

            if not vault_id:
                arrow_tbl = self.table.search().select(["vault_id", "path"]).limit(None).to_arrow()
                return len(set(zip(arrow_tbl.column("vault_id").to_pylist(), arrow_tbl.column("path").to_pylist())))

            escaped_vid = self._escape_sql_string(vault_id)
            arrow_tbl = self.table.search().where(f"vault_id = '{escaped_vid}'").select(["path"]).limit(None).to_arrow()
            cnt = len(pc.unique(arrow_tbl.column("path")))
            logger.info("count_notes: unique notes=%d for vault_id=%s", cnt, vault_id)
            return cnt
        except Exception as e:
            logger.error("Error counting notes: %s", e)
            raise

    def get_indexed_paths(self, vault_id: str) -> List[str]:
        self._validate_identifier(vault_id, "vault_id")
        if self.table is None:
            raise RuntimeError("Search index is unavailable")
        try:
            import pyarrow.compute as pc

            escaped_vid = self._escape_sql_string(vault_id)
            arrow_tbl = self.table.search().where(f"vault_id = '{escaped_vid}'").select(["path"]).limit(None).to_arrow()
            if arrow_tbl.num_rows == 0:
                return []
            return [p for p in pc.unique(arrow_tbl.column("path")).to_pylist() if p]
        except Exception as e:
            logger.error("Error getting indexed paths: %s", e)
            raise

    @staticmethod
    def _invalidate_graph_cache(vault_id: Optional[str]) -> None:
        try:
            from services.graph_service import vault_graph_service
            vault_graph_service.invalidate(vault_id)
        except Exception:
            pass

    def delete_by_paths(self, vault_id: str, paths: List[str]):
        if not paths or self.table is None:
            return
        self._validate_identifier(vault_id, "vault_id")
        try:
            formatted_paths = ", ".join([f"'{self._escape_sql_string(p)}'" for p in paths])
            where_clause = f"vault_id = '{self._escape_sql_string(vault_id)}' AND path IN ({formatted_paths})"
            self.table.delete(where_clause)
            self._invalidate_graph_cache(vault_id)
            logger.info("Deleted %d paths for vault_id=%s", len(paths), vault_id)
        except Exception as e:
            logger.error("Error deleting paths: %s", e)
            raise

    def clear_vault(self, vault_id: str):
        if self.table is None:
            return
        self._validate_identifier(vault_id, "vault_id")
        try:
            self.table.delete(f"vault_id = '{self._escape_sql_string(vault_id)}'")
            self._invalidate_graph_cache(vault_id)
            self.set_vault_stopwords(vault_id, [])
            self.set_vault_lexical_stats(vault_id, {}, [], 0)
            # If the table is now completely empty and was dimension-mismatched, migrate schema safely
            if self.schema_incompatible_reason and self.table.count_rows() == 0:
                self.recreate_table_for_dim(self.dim)
            logger.info("Cleared all notes for vault_id=%s", vault_id)
        except Exception as e:
            logger.error("Error clearing vault: %s", e)
            raise

    def replace_documents(self, rows: List[Dict[str, Any]], paths_by_vault: Dict[str, Set[str]]):
        if self.table is None:
            raise RuntimeError("Index table is unavailable")
        if self.schema_incompatible_reason:
            raise RuntimeError(self.schema_incompatible_reason)
        scopes = []
        for vault_id, paths in paths_by_vault.items():
            formatted = ", ".join(f"'{self._escape_sql_string(p)}'" for p in sorted(paths))
            scopes.append(f"(vault_id = '{self._escape_sql_string(vault_id)}' AND path IN ({formatted}))")
        if not scopes:
            return
        for r in rows:
            if "fts_tokens" not in r:
                r["fts_tokens"] = self.tokenize_for_fts(r.get("text", ""))
        data = pa.Table.from_pylist(rows, schema=self.table.schema)
        (self.table.merge_insert(["vault_id", "path", "chunk_index"])
         .when_matched_update_all()
         .when_not_matched_insert_all()
         .when_not_matched_by_source_delete(" OR ".join(scopes))
         .execute(data))
        for vid in paths_by_vault:
            self._invalidate_graph_cache(vid)

    def get_all_vault_ids(self) -> List[str]:
        if self.table is None or self.table.count_rows() == 0:
            return []
        import pyarrow.compute as pc

        arrow_tbl = self.table.search().select(["vault_id"]).limit(None).to_arrow()
        if arrow_tbl.num_rows == 0:
            return []
        return [vid for vid in pc.unique(arrow_tbl.column("vault_id")).to_pylist() if vid]

    def ensure_query_indices(self) -> None:
        """Drop stale legacy text_idx FTS index and build ANN vector index for large vaults (>=15k chunks)."""
        if self.table is None:
            return
        total_rows = self.table.count_rows()
        if total_rows == 0:
            return
        try:
            indices = self.table.list_indices() if hasattr(self.table, "list_indices") else []
            names = {getattr(idx, "name", "") for idx in indices}
            if "fts_tokens_idx" in names and "text_idx" in names and hasattr(self.table, "drop_index"):
                self.table.drop_index("text_idx")
                logger.info("Dropped stale legacy FTS index 'text_idx'.")

            has_vector_idx = any(
                "vector" in str(getattr(idx, "name", "")).lower()
                or "vector" in str(getattr(idx, "columns", "")).lower()
                for idx in indices
            )
            if total_rows >= VECTOR_INDEX_MIN_ROWS and not has_vector_idx and hasattr(self.table, "create_index"):
                try:
                    self.table.create_index(
                        metric="cosine",
                        vector_column_name="vector",
                        index_type="IVF_HNSW_SQ",
                        replace=False,
                    )
                    logger.info("Created IVF_HNSW_SQ vector index for large table (%d rows).", total_rows)
                except Exception as ann_err:
                    logger.debug("IVF_HNSW_SQ creation skipped (%s); falling back to exact vector scan.", ann_err)
        except Exception as e:
            logger.warning("Optional query index maintenance skipped: %s", e)

    def rebuild_fts_index(self):
        try:
            if self.table is not None:
                field_name = "fts_tokens" if "fts_tokens" in {f.name for f in self.table.schema} else "text"
                self.table.create_fts_index(field_name, replace=True)
                logger.info("FTS index on '%s' rebuilt successfully.", field_name)
                self.ensure_query_indices()
        except Exception as e:
            logger.error("Failed to rebuild FTS index: %s", e)
            raise

    def mark_fts_dirty(self):
        with self._fts_rebuild_lock:
            self._fts_dirty = True

    def _schedule_deferred_fts_rebuild_locked(self, delay_seconds: float, min_interval_seconds: float) -> None:
        if self._closed or self._fts_timer is not None:
            return
        timer = threading.Timer(
            max(0.05, delay_seconds),
            self._run_deferred_fts_rebuild,
            args=(min_interval_seconds,),
        )
        timer.daemon = True
        self._fts_timer = timer
        timer.start()

    def _run_deferred_fts_rebuild(self, min_interval_seconds: float) -> None:
        with self._fts_rebuild_lock:
            self._fts_timer = None
            if self._closed:
                return
        try:
            self.maybe_rebuild_fts_index(min_interval_seconds=min_interval_seconds)
        except Exception as e:
            logger.warning("Deferred FTS rebuild failed: %s", e)

    def maybe_rebuild_fts_index(self, min_interval_seconds: float = 30.0):
        with self._fts_rebuild_lock:
            if self._closed or not self._fts_dirty:
                return
            if self._fts_rebuild_in_progress:
                self._schedule_deferred_fts_rebuild_locked(min_interval_seconds, min_interval_seconds)
                return
            elapsed = time.time() - self._last_fts_rebuild_at
            if elapsed < min_interval_seconds:
                self._schedule_deferred_fts_rebuild_locked(min_interval_seconds - elapsed, min_interval_seconds)
                return

            if self._fts_timer is not None:
                self._fts_timer.cancel()
                self._fts_timer = None
            self._fts_rebuild_in_progress = True
            self._fts_dirty = False

        try:
            self.rebuild_fts_index()
            with self._fts_rebuild_lock:
                self._last_fts_rebuild_at = time.time()
        except Exception:
            with self._fts_rebuild_lock:
                self._fts_dirty = True
            raise
        finally:
            with self._fts_rebuild_lock:
                self._fts_rebuild_in_progress = False
                if self._fts_dirty and not self._closed:
                    self._schedule_deferred_fts_rebuild_locked(min_interval_seconds, min_interval_seconds)

    def optimize_database(self, retention_days: int = 7, grace_seconds: Optional[int] = None) -> Dict[str, Any]:
        from datetime import datetime, timedelta, timezone
        try:
            if self.table is None:
                return {"bytes_before": 0, "bytes_after": 0, "versions_removed": 0, "compacted": False, "grace_seconds": grace_seconds}
            if retention_days < 1:
                raise ValueError("Database optimization requires at least one day of history retention")
            if grace_seconds is not None and grace_seconds < 60:
                raise ValueError("Manual storage reclaim requires at least a 60-second active-reader grace window")
            bytes_before = self.get_storage_metrics()
            logger.info(
                "Starting database optimization (retention: %d days, grace_seconds: %s)...",
                retention_days,
                grace_seconds,
            )
            retention_delta = (
                timedelta(seconds=grace_seconds)
                if grace_seconds is not None
                else timedelta(days=retention_days)
            )

            ds = None
            if hasattr(self.table, "to_lance"):
                try:
                    candidate_ds = self.table.to_lance()
                    if isinstance(getattr(candidate_ds, "version", None), int) and hasattr(candidate_ds, "cleanup_old_versions"):
                        ds = candidate_ds
                except Exception:
                    ds = None

            if ds is None:
                # Fallback for test mocks or custom table wrappers.
                self.table.optimize(
                    cleanup_older_than=retention_delta,
                    delete_unverified=False,
                )
                bytes_after = self.get_storage_metrics()
                logger.info("Database optimization completed.")
                return {
                    "bytes_before": bytes_before,
                    "bytes_after": bytes_after,
                    "versions_removed": 0,
                    "compacted": True,
                    "grace_seconds": grace_seconds,
                }

            def _prune_expired(current_ds):
                stats_obj = current_ds.cleanup_old_versions(
                    older_than=retention_delta,
                    delete_unverified=False,
                )
                removed = int(getattr(stats_obj, "old_versions", 0) or 0)
                if hasattr(self.table, "checkout_latest"):
                    self.table.checkout_latest()
                    current_ds = self.table.to_lance()
                return current_ds, removed

            # 1. Prune expired versions first without fabricating a duplicate FTS index.
            ds, versions_removed = _prune_expired(ds)

            # 2. Inspect real fragment & index state to avoid pointless disk bloat.
            fragments = ds.get_fragments() if hasattr(ds, "get_fragments") else []
            num_fragments = len(fragments)
            total_deletions = sum(int(getattr(f, "num_deletions", 0) or 0) for f in fragments)
            total_rows = int(ds.count_rows()) if hasattr(ds, "count_rows") else 0
            severe_tombstones = total_deletions >= max(200, int(total_rows * 0.2)) if total_rows > 0 else False
            needs_compact = num_fragments >= 16 or severe_tombstones

            needs_index_opt = False
            try:
                indices = self.table.list_indices() if hasattr(self.table, "list_indices") else []
                for idx in indices:
                    idx_name = getattr(idx, "name", "")
                    if not idx_name or not hasattr(self.table, "index_stats"):
                        continue
                    stats = self.table.index_stats(idx_name)
                    if stats is None:
                        continue
                    unindexed = int(getattr(stats, "num_unindexed_rows", 0) or 0)
                    num_idx = int(getattr(stats, "num_indices", 1) or 1)
                    if unindexed > 0 or num_idx > 1:
                        needs_index_opt = True
                        break
            except Exception as idx_err:
                logger.warning("Could not inspect index stats during optimization: %s", idx_err)

            # Avoid compacting brand-new fragments whose superseded copies cannot be freed
            # during the retention/grace window (which would temporarily double disk usage).
            has_expired_history = versions_removed > 0
            if not has_expired_history and hasattr(self.table, "list_versions"):
                try:
                    versions = self.table.list_versions()
                    if versions:
                        oldest_ts = versions[0].get("timestamp")
                        if isinstance(oldest_ts, datetime):
                            now = datetime.now(oldest_ts.tzinfo) if oldest_ts.tzinfo else datetime.now(timezone.utc).replace(tzinfo=None)
                            has_expired_history = (now - oldest_ts) >= retention_delta
                except Exception:
                    pass

            compacted = False
            if needs_compact and (has_expired_history or num_fragments >= 64 or severe_tombstones):
                if hasattr(ds, "optimize") and hasattr(ds.optimize, "compact_files"):
                    ds.optimize.compact_files()
                    compacted = True
                    if hasattr(self.table, "checkout_latest"):
                        self.table.checkout_latest()
                        ds = self.table.to_lance()
                    if grace_seconds is not None:
                        ds, post_removed = _prune_expired(ds)
                        versions_removed += post_removed

            if needs_index_opt:
                if hasattr(ds, "optimize") and hasattr(ds.optimize, "optimize_indices"):
                    ds.optimize.optimize_indices()
                    if hasattr(self.table, "checkout_latest"):
                        self.table.checkout_latest()
                        ds = self.table.to_lance()
                    if grace_seconds is not None:
                        ds, post_removed = _prune_expired(ds)
                        versions_removed += post_removed
                else:
                    self.table.optimize(
                        cleanup_older_than=retention_delta,
                        delete_unverified=False,
                    )

            bytes_after = self.get_storage_metrics()
            self.record_maintenance_timestamp()
            logger.info(
                "Database optimization completed (before=%dB, after=%dB, versions_removed=%d, compacted=%s, index_opt=%s, grace_seconds=%s).",
                bytes_before,
                bytes_after,
                versions_removed,
                compacted,
                needs_index_opt,
                grace_seconds,
            )
            return {
                "bytes_before": bytes_before,
                "bytes_after": bytes_after,
                "versions_removed": versions_removed,
                "compacted": compacted,
                "grace_seconds": grace_seconds,
            }
        except Exception as e:
            logger.error("Failed to optimize database: %s", e)
            raise

    def get_storage_metrics(self) -> int:
        total_size = 0
        try:
            if not os.path.exists(self.db_path):
                return 0
            for dirpath, _, filenames in os.walk(self.db_path):
                for f in filenames:
                    fp = os.path.join(dirpath, f)
                    if os.path.exists(fp):
                        total_size += os.path.getsize(fp)
            return total_size
        except Exception as e:
            logger.error("Error calculating storage metrics: %s", e)
            return 0
