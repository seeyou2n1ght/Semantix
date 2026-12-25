import json
import os
import sys
import time
import logging
import secrets
import threading
import signal
import ctypes
from fastapi import FastAPI, HTTPException, Depends, Header, BackgroundTasks
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from datetime import datetime, timedelta
from typing import Dict, Optional
from contextlib import asynccontextmanager

# Local imports
from models import (
    BatchIndexRequest,
    DeleteIndexRequest,
    IndexStatusResponse,
    IndexPathsResponse,
    MetricsResponse,
    ClearIndexConfirmRequest,
    RecreateSchemaConfirmRequest,
    MaintenanceRequest,
    RadarSearchRequest,
    RadarSearchResponse,
    NoteScanRequest,
    RadarCardItem,
)
from services.embedding_service import embedding_service
from services.reranker_service import reranker_service, SearchPreemptedError
from services.device_service import device_manager
from services.database_service import storage, index_service, radar_pipeline
from services.lexical import warmup_lexical
from services.radar_service import shutdown_executors as shutdown_radar_executors
from services.retrieval_service import shutdown_executors as shutdown_retrieval_executors
from config.model_config import get_idle_unload_seconds

_search_gen_lock = threading.Lock()
_vault_search_gen: Dict[str, int] = {}


def _next_search_generation(vault_id: str) -> int:
    with _search_gen_lock:
        nxt = _vault_search_gen.get(vault_id, 0) + 1
        _vault_search_gen[vault_id] = nxt
        return nxt


def _is_search_preempted(vault_id: str, gen: int) -> bool:
    return _vault_search_gen.get(vault_id, 0) != gen

API_TOKEN = os.getenv("SEMANTIX_API_TOKEN", "").strip() or None
ALLOWED_ORIGINS = [
    origin.strip()
    for origin in os.getenv(
        "SEMANTIX_ALLOWED_ORIGINS", 
        "http://localhost,http://127.0.0.1,app://obsidian.md,capacitor://localhost"
    ).split(",")
    if origin.strip()
]
LOG_LEVEL = os.getenv("SEMANTIX_LOG_LEVEL", "INFO").upper()

logging.basicConfig(level=LOG_LEVEL, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("semantix")

METRICS = {
    "total_indexed_docs": 0,
    "total_searches": 0,
    "last_index_at": None,
    "last_index_ms": None,
    "last_search_at": None,
    "last_search_ms": 0.0,
    "last_maintenance_at": None,
    "db_size_bytes": 0,
    "current_retention_days": 7,
}

_pending_clear_requests: Dict[str, Dict] = {}
_pending_recreate_requests: Dict[str, Dict] = {}


def _prune_expired_tokens(store: Dict[str, Dict]) -> None:
    now = datetime.now()
    expired = [tok for tok, info in store.items() if now > info.get("expires_at", now)]
    for tok in expired:
        store.pop(tok, None)


# --- Watchdog & Graceful Shutdown Configuration ---
LAST_ACTIVITY = time.time()
PARENT_PID = int(os.getenv("SEMANTIX_PARENT_PID", "0"))
WATCHDOG_INTERVAL = 10  # Parent/heartbeat check interval in seconds
ACTIVITY_TIMEOUT = int(os.getenv("SEMANTIX_WATCHDOG_TIMEOUT", "600"))  # Idle shutdown timeout in seconds (<=0 disables)
_shutdown_event = threading.Event()


def _request_graceful_shutdown() -> None:
    """Trigger graceful server shutdown without bypassing FastAPI lifespan on Windows."""
    _shutdown_event.set()
    if os.name == "nt":
        # On Windows, os.kill(pid, SIGTERM) calls TerminateProcess and skips lifespan cleanup.
        try:
            signal.raise_signal(signal.SIGINT)
            return
        except Exception:
            pass
    os.kill(os.getpid(), signal.SIGTERM)

def is_process_running(pid: int) -> bool:
    """Cross-platform check for whether a parent PID is still alive."""
    if pid <= 0:
        return False

    if os.name == 'nt':
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        handle = ctypes.windll.kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return False
        try:
            # STILL_ACTIVE = 259 (0x103); handles can remain open briefly after process exit.
            exit_code = ctypes.c_ulong()
            if ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
                return exit_code.value == 259
            return False
        finally:
            ctypes.windll.kernel32.CloseHandle(handle)
    else:
        try:
            os.kill(pid, 0)
            return True
        except PermissionError:
            return True
        except OSError:
            return False

def watchdog():
    """Background monitor: shuts down sidecar when parent exits or heartbeat times out (sleep-resilient)."""
    global LAST_ACTIVITY
    logger.info("Watchdog monitoring started (Interval: %ds, Timeout: %ds, Parent PID: %d)", WATCHDOG_INTERVAL, ACTIVITY_TIMEOUT, PARENT_PID)

    last_mono = time.monotonic()
    while not _shutdown_event.wait(WATCHDOG_INTERVAL):
        curr_mono = time.monotonic()
        elapsed_mono = curr_mono - last_mono
        last_mono = curr_mono
        now = time.time()

        # Detect OS sleep/hibernation wakeups (monotonic jump >> interval) and grant a fresh grace window.
        if elapsed_mono > WATCHDOG_INTERVAL * 3:
            logger.info(
                "System sleep/suspend wakeup detected (gap=%.1fs); extending watchdog activity grace window.",
                elapsed_mono,
            )
            LAST_ACTIVITY = now
            continue

        if PARENT_PID > 0:
            if not is_process_running(PARENT_PID):
                logger.warning("Parent process (PID %d) terminated. Sidecar initiating graceful self-shutdown...", PARENT_PID)
                _request_graceful_shutdown()
                break

        if ACTIVITY_TIMEOUT > 0 and (now - LAST_ACTIVITY > ACTIVITY_TIMEOUT):
            logger.warning("Heartbeat timeout (%ds). Sidecar initiating graceful self-shutdown...", ACTIVITY_TIMEOUT)
            _request_graceful_shutdown()
            break

        idle_unload_seconds = get_idle_unload_seconds()
        if idle_unload_seconds > 0:
            try:
                reranker_service.unload_if_idle(idle_unload_seconds)
            except Exception as e:
                logger.debug("Idle reranker unload check failed: %s", e)

def verify_token(x_semantix_token: str | None = Header(default=None)):
    if API_TOKEN and x_semantix_token != API_TOKEN:
        raise HTTPException(status_code=401, detail="Unauthorized")


ENGINE_VERSION = "0.18.0"
API_VERSION = "1"
INDEX_VERSION = "1"

def maintenance_worker() -> None:
    """Periodic 24h storage optimization worker using persisted timestamps so short sessions still maintain DB."""
    logger.info("Maintenance worker started.")
    # Defer initial check by 5 minutes to avoid cold-start I/O contention.
    if _shutdown_event.wait(300):
        return
    while True:
        try:
            now = time.time()
            last_run = storage.get_last_maintenance_timestamp()
            has_rows = storage.table is not None and storage.table.count_rows() > 0
            if has_rows and (now - last_run > 86400):
                retention = int(METRICS.get("current_retention_days", 7))
                storage.optimize_database(retention_days=retention)
                storage.ensure_query_indices()
                METRICS["last_maintenance_at"] = datetime.now().isoformat()
                METRICS["db_size_bytes"] = storage.get_storage_metrics()
        except Exception as e:
            logger.error("Error in maintenance worker: %s", e)
        if _shutdown_event.wait(1800):
            break


@asynccontextmanager
async def lifespan(app_instance: FastAPI):
    """应用全局生命周期管理器 (替代已废弃的 on_event)"""
    is_testing = os.getenv("SEMANTIX_TESTING", "").lower() in ("1", "true") or "pytest" in sys.modules
    if not is_testing:
        _shutdown_event.clear()
        thread = threading.Thread(target=watchdog, daemon=True)
        thread.start()
        mt_thread = threading.Thread(target=maintenance_worker, daemon=True)
        mt_thread.start()
        threading.Thread(target=warmup_lexical, daemon=True).start()
        reranker_service.start_loading_if_cached()
        logger.info("Semantix backend service started. Parent PID: %d", PARENT_PID)
    yield
    if not is_testing:
        logger.info("Semantix backend service is shutting down...")
        _shutdown_event.set()
        index_service.close()
        shutdown_radar_executors()
        shutdown_retrieval_executors()
        storage.close()


# Initialize FastAPI app
app = FastAPI(
    title="Semantix Engine",
    version=ENGINE_VERSION,
    dependencies=[Depends(verify_token)],
    lifespan=lifespan,
)

# Add CORS middleware (Obsidian uses file:// or similar, but we should allow all for local MVP)
app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def log_requests(request, call_next):
    global LAST_ACTIVITY
    LAST_ACTIVITY = time.time()
    start = time.perf_counter()
    response = await call_next(request)
    duration_ms = (time.perf_counter() - start) * 1000
    logger.info(
        "%s %s %s %.2fms",
        request.method,
        request.url.path,
        response.status_code,
        duration_ms,
    )
    return response


# --- Routes ---


@app.get("/health", tags=["System"])
def health_check():
    """Health check and capability negotiation endpoint."""
    active_dev = getattr(reranker_service, "active_device", None) or getattr(embedding_service, "active_device", None)
    hardware_info = device_manager.get_device_info(active_device=active_dev)
    reranker_info = {
        "reranker_model": reranker_service.model_name,
        "reranker_revision": reranker_service.model_revision,
        "reranker_status": reranker_service.status,
        "reranker_device": reranker_service.active_device,
        "reranker_precision": getattr(reranker_service, "precision", "fp32"),
    }
    profile_info = {
        "model_profile": getattr(embedding_service, "profile_name", "unknown"),
        "embedding_dim": getattr(embedding_service, "configured_dim", 512),
        "embedding_precision": getattr(embedding_service, "precision", "fp32"),
        "requires_rebuild": bool(getattr(storage, "schema_incompatible_reason", None)),
        "schema_error": getattr(storage, "schema_incompatible_reason", None),
    }
    capabilities = [
        "vault_indexed_paths",
        "continuous_idf",
        "query_mode",
        "note_scan_batch",
        "schema_recreate",
        "radar_stream",
    ]

    base_payload = {
        **reranker_info,
        **profile_info,
        "capabilities": capabilities,
        "engine_version": ENGINE_VERSION,
        "api_version": API_VERSION,
        "embedding_model": embedding_service.model_name,
        "index_version": INDEX_VERSION,
        "hardware": hardware_info,
    }

    if embedding_service.load_error is not None:
        return {
            **base_payload,
            "status": "error",
            "message": "Embedding model failed to load. Check the engine logs and restart after correcting the cause.",
        }
    if not embedding_service.is_ready:
        return {
            **base_payload,
            "status": "loading",
            "message": "Model is loading...",
        }
    return {
        **base_payload,
        "status": "ok",
        "message": (
            profile_info["schema_error"]
            if profile_info["requires_rebuild"]
            else (
                "Semantix backend is ready."
                if reranker_service.is_ready
                else f"Semantic retrieval is ready; reranker is {reranker_service.status}. Reranking requests use degraded semantic results until it is ready."
            )
        ),
    }


@app.get("/ping", tags=["System"])
def ping():
    """Heartbeat endpoint to keep the service alive."""
    global LAST_ACTIVITY
    LAST_ACTIVITY = time.time()
    return {"status": "alive", "timestamp": LAST_ACTIVITY}


@app.get("/ready", tags=["System"])
def readiness_check():
    """Alias for health_check, kept for compatibility."""
    return health_check()


@app.get("/index/status", response_model=IndexStatusResponse, tags=["Index"])
def get_index_status(vault_id: str = "default"):
    """Get statistics about the current index."""
    count = storage.count_notes(vault_id=vault_id)
    return IndexStatusResponse(
        total_notes=count, 
        last_updated=METRICS["last_index_at"], 
        vault_id=vault_id,
        vault_stopwords=list(storage.get_vault_stopwords(vault_id)),
    )


@app.get("/index/paths", response_model=IndexPathsResponse, tags=["Index"])
def get_indexed_paths(vault_id: str = "default"):
    """Get all indexed document paths for a specific vault."""
    paths = storage.get_indexed_paths(vault_id=vault_id)
    return IndexPathsResponse(vault_id=vault_id, paths=paths)


@app.get("/metrics", response_model=MetricsResponse, tags=["Status"])
def get_metrics(vault_id: Optional[str] = None):
    METRICS["db_size_bytes"] = storage.get_storage_metrics()
    return MetricsResponse(**{**METRICS, "total_indexed_docs": storage.count_notes(vault_id)})

@app.post("/maintenance/run", tags=["Maintenance"])
def run_maintenance(request: Optional[MaintenanceRequest] = None):
    """Run physical maintenance with the requested retention period, or safe 60s grace reclaim when reclaim_now=True."""
    try:
        retention_days = request.retention_days if request is not None else int(METRICS["current_retention_days"])
        reclaim_now = bool(request.reclaim_now) if request is not None else False
        if reclaim_now:
            stats = storage.optimize_database(retention_days=retention_days, grace_seconds=60) or {}
        else:
            stats = storage.optimize_database(retention_days=retention_days) or {}
        METRICS["current_retention_days"] = retention_days
        
        METRICS["last_maintenance_at"] = datetime.now().isoformat()
        METRICS["db_size_bytes"] = storage.get_storage_metrics()
        
        return {
            "status": "ok",
            "message": "Manual maintenance completed.",
            "bytes_before": stats.get("bytes_before", METRICS["db_size_bytes"]),
            "bytes_after": stats.get("bytes_after", METRICS["db_size_bytes"]),
            "versions_removed": stats.get("versions_removed", 0),
            "compacted": stats.get("compacted", False),
            "grace_seconds": stats.get("grace_seconds", 60 if reclaim_now else None),
        }
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/index/batch", tags=["Index"])
def batch_index(request: BatchIndexRequest, background_tasks: BackgroundTasks):
    """Batch embed and index documents."""
    if not request.documents:
        return {"status": "success", "indexed": 0}

    start = time.perf_counter()

    data_to_insert = [
        {
            "vault_id": doc.vault_id,
            "path": doc.path,
            "text": doc.text,
            "tags": doc.tags or [],
            "links": doc.links or [],
        }
        for doc in request.documents
    ]

    try:
        upsert_res = index_service.upsert_documents(data_to_insert)
        # 标记 FTS 与 Vault 连续 IDF 脏位，由节流后台任务异步刷新
        storage.mark_fts_dirty()
        background_tasks.add_task(storage.maybe_rebuild_fts_index)
        for vid in {doc.vault_id for doc in request.documents if doc.vault_id}:
            index_service.mark_vault_lexical_dirty(vid)
        background_tasks.add_task(index_service.maybe_refresh_vault_lexical_stats)
    except Exception as e:
        raise HTTPException(
            status_code=500, detail=f"Database insertion failed: {str(e)}"
        )

    success_docs = upsert_res["success_docs"]
    indexed_chunks = upsert_res["indexed_chunks"]
    failed_docs = upsert_res["failed_docs"]

    duration_ms = (time.perf_counter() - start) * 1000
    METRICS["total_indexed_docs"] += success_docs
    METRICS["last_index_at"] = datetime.now().isoformat()
    METRICS["last_index_ms"] = duration_ms
    logger.info("Indexed %d chunks (%d documents, %d failed) in %.2fms", indexed_chunks, success_docs, len(failed_docs), duration_ms)

    return {
        "status": "success",
        "indexed": success_docs,
        "indexed_chunks": indexed_chunks,
        "failed_paths": failed_docs,
    }


@app.post("/index/delete", tags=["Index"])
def delete_index(request: DeleteIndexRequest, background_tasks: BackgroundTasks):
    """Delete specific paths from the index."""
    if not request.paths:
        return {"status": "success"}

    try:
        storage.delete_by_paths(request.vault_id, request.paths)
        storage.mark_fts_dirty()
        background_tasks.add_task(storage.maybe_rebuild_fts_index)
        index_service.mark_vault_lexical_dirty(request.vault_id)
        background_tasks.add_task(index_service.maybe_refresh_vault_lexical_stats)
        return {"status": "success", "deleted": len(request.paths)}
    except Exception as e:
        raise HTTPException(
            status_code=500, detail=f"Database deletion failed: {str(e)}"
        )


@app.post("/index/clear/request", tags=["Index"])
def request_clear_index(vault_id: Optional[str] = None):
    """
    第一步：请求清空指定 vault 索引，返回确认 token。
    客户端需要在 5 分钟内调用 /index/clear/confirm
    """
    if not vault_id or not vault_id.strip():
        raise HTTPException(
            status_code=400,
            detail="vault_id is required. Unscoped clear operation is disabled for safety."
        )

    clean_vault_id = vault_id.strip()
    _prune_expired_tokens(_pending_clear_requests)
    token = secrets.token_urlsafe(16)
    _pending_clear_requests[token] = {
        "vault_id": clean_vault_id,
        "created_at": datetime.now(),
        "expires_at": datetime.now() + timedelta(minutes=5),
    }

    scope = f"vault '{clean_vault_id}'"
    logger.warning("Clear index requested for %s. Token: %s...", scope, token[:8])

    return {
        "status": "confirmation_required",
        "message": f"Use this token to confirm clearing {scope} within 5 minutes.",
        "confirmation_token": token,
        "scope": scope,
    }


@app.post("/index/clear/confirm", tags=["Index"])
def confirm_clear_index(request: ClearIndexConfirmRequest):
    """
    第二步：使用 token 确认清空指定 vault 索引
    """
    confirmation_token = request.confirmation_token
    vault_id = request.vault_id

    if not vault_id or not vault_id.strip():
        raise HTTPException(
            status_code=400,
            detail="vault_id is required. Unscoped clear operation is disabled for safety."
        )

    clean_vault_id = vault_id.strip()
    pending_request = _pending_clear_requests.pop(confirmation_token, None)

    if not pending_request:
        raise HTTPException(
            status_code=400, detail="Invalid or expired confirmation token"
        )

    token_scope_vault_id = pending_request.get("vault_id")
    if token_scope_vault_id != clean_vault_id:
        raise HTTPException(
            status_code=400,
            detail="Confirmation token scope mismatch",
        )

    if datetime.now() > pending_request["expires_at"]:
        raise HTTPException(status_code=400, detail="Confirmation token expired")

    storage.clear_vault(clean_vault_id)
    scope = f"vault '{clean_vault_id}'"

    logger.warning(
        "Index cleared: %s by token %s... at %s",
        scope,
        confirmation_token[:8],
        datetime.now(),
    )

    return {
        "status": "success",
        "message": f"Index cleared for {scope}.",
        "cleared_at": datetime.now().isoformat(),
    }


@app.post("/index/recreate-schema/request", tags=["Index"])
def request_recreate_schema():
    """
    Step 1: Request explicit schema recreation when vector dimensions are incompatible.
    Refuses with 409 if the active table schema is already compatible.
    """
    reason = getattr(storage, "schema_incompatible_reason", None)
    if not reason:
        raise HTTPException(
            status_code=409,
            detail="Index schema is already compatible; schema recreation is not permitted.",
        )

    _prune_expired_tokens(_pending_recreate_requests)
    token = secrets.token_urlsafe(16)
    affected_vaults = storage.get_all_vault_ids()
    _pending_recreate_requests[token] = {
        "target_dim": embedding_service.configured_dim,
        "created_at": datetime.now(),
        "expires_at": datetime.now() + timedelta(minutes=5),
    }
    logger.warning(
        "Schema recreation requested (target_dim=%d, affected_vaults=%d). Token: %s...",
        embedding_service.configured_dim,
        len(affected_vaults),
        token[:8],
    )
    return {
        "status": "confirmation_required",
        "message": "Recreating the vector table drops existing incompatible embeddings for all vaults sharing this database.",
        "confirmation_token": token,
        "target_dim": embedding_service.configured_dim,
        "affected_vaults": affected_vaults,
        "reason": reason,
    }


@app.post("/index/recreate-schema/confirm", tags=["Index"])
def confirm_recreate_schema(request: RecreateSchemaConfirmRequest):
    """
    Step 2: Confirm explicit schema recreation with the issued single-use token.
    """
    reason = getattr(storage, "schema_incompatible_reason", None)
    if not reason:
        raise HTTPException(
            status_code=409,
            detail="Index schema is already compatible; schema recreation is not permitted.",
        )

    pending = _pending_recreate_requests.pop(request.confirmation_token, None)
    if not pending:
        raise HTTPException(status_code=400, detail="Invalid or expired confirmation token")
    if datetime.now() > pending["expires_at"]:
        raise HTTPException(status_code=400, detail="Confirmation token expired")

    target_dim = int(pending["target_dim"])
    storage.recreate_table_for_dim(target_dim)
    METRICS["db_size_bytes"] = storage.get_storage_metrics()
    logger.warning(
        "Schema recreated for dim=%d by token %s... at %s",
        target_dim,
        request.confirmation_token[:8],
        datetime.now(),
    )
    return {
        "status": "success",
        "message": f"Index table recreated for {target_dim}d vectors.",
        "dim": storage.dim,
        "recreated_at": datetime.now().isoformat(),
    }


@app.post("/search/radar", response_model=RadarSearchResponse, tags=["Search"])
def radar_search(request: RadarSearchRequest):
    """Primary dual-stream Radar endpoint returning Related and Discover results."""
    start = time.perf_counter()
    ctx = request.context
    query_text = ctx.text.strip() if ctx.text else ""
    if not query_text:
        return RadarSearchResponse(
            context_id=request.context_id,
            related=[],
            discover=[]
        )

    my_gen = _next_search_generation(request.vault_id)
    cancel_check = lambda: _is_search_preempted(request.vault_id, my_gen)
    execute_kwargs = dict(
        vault_id=request.vault_id,
        query_text=query_text,
        enable_adaptive_filtering=request.enable_adaptive_filtering,
        custom_stopwords=request.custom_stopwords,
        suppressed_display_terms=request.suppressed_display_terms,
        current_path=ctx.path,
        title=ctx.title,
        heading=ctx.heading,
        current_tags=ctx.tags,
        current_links=ctx.links,
        exclude_paths=request.exclude_paths,
        top_k_related=request.top_k_related or 4,
        top_k_discover=request.top_k_discover or 4,
        ranking_mode=request.ranking_mode or "balanced",
        mmr_lambda=request.mmr_lambda if request.mmr_lambda is not None else 0.65,
        query_mode=request.query_mode,
    )

    try:
        try:
            radar_result = radar_pipeline.execute(**execute_kwargs, cancel_check=cancel_check)
        except TypeError:
            radar_result = radar_pipeline.execute(**execute_kwargs)
    except SearchPreemptedError:
        logger.debug("Radar search [%s] preempted by newer request.", request.context_id)
        return RadarSearchResponse(
            context_id=request.context_id,
            related=[],
            discover=[],
            query_mode=request.query_mode,
            warnings=["search_preempted"],
        )
    except Exception as e:
        logger.error("Radar search failed: %s", e)
        raise HTTPException(status_code=500, detail=f"Radar search failed: {str(e)}")

    duration_ms = (time.perf_counter() - start) * 1000
    METRICS["total_searches"] += 1
    METRICS["last_search_at"] = datetime.now().isoformat()
    METRICS["last_search_ms"] = duration_ms
    logger.info("Radar search [%s] completed in %.2fms", request.context_id, duration_ms)

    return RadarSearchResponse(
        context_id=request.context_id,
        related=[RadarCardItem(**item) for item in radar_result.get("related", [])],
        discover=[RadarCardItem(**item) for item in radar_result.get("discover", [])],
        query_terms=radar_result.get("query_terms", []),
        query_mode=radar_result.get("query_mode", request.query_mode),
        warnings=radar_result.get("warnings", []),
    )


@app.post("/search/radar/stream", tags=["Search"])
def radar_search_stream(request: RadarSearchRequest):
    """Progressive NDJSON stream: Stage 1 fast recall (~20ms) followed by Stage 2 reranked results."""
    ctx = request.context
    query_text = ctx.text.strip() if ctx.text else ""
    my_gen = _next_search_generation(request.vault_id)
    cancel_check = lambda: _is_search_preempted(request.vault_id, my_gen)

    def _event_gen():
        start = time.perf_counter()
        if not query_text:
            payload = {
                "stage": "final",
                "context_id": request.context_id,
                "related": [],
                "discover": [],
                "query_terms": [],
                "query_mode": request.query_mode,
                "warnings": [],
            }
            yield json.dumps(payload, ensure_ascii=False) + "\n"
            return
        try:
            for event in radar_pipeline.execute_stream(
                vault_id=request.vault_id,
                query_text=query_text,
                enable_adaptive_filtering=request.enable_adaptive_filtering,
                custom_stopwords=request.custom_stopwords,
                suppressed_display_terms=request.suppressed_display_terms,
                current_path=ctx.path,
                title=ctx.title,
                heading=ctx.heading,
                current_tags=ctx.tags,
                current_links=ctx.links,
                exclude_paths=request.exclude_paths,
                top_k_related=request.top_k_related or 4,
                top_k_discover=request.top_k_discover or 4,
                ranking_mode=request.ranking_mode or "balanced",
                mmr_lambda=request.mmr_lambda if request.mmr_lambda is not None else 0.65,
                query_mode=request.query_mode,
                cancel_check=cancel_check,
            ):
                payload = {"context_id": request.context_id, **event}
                yield json.dumps(payload, ensure_ascii=False) + "\n"
            duration_ms = (time.perf_counter() - start) * 1000
            METRICS["total_searches"] += 1
            METRICS["last_search_at"] = datetime.now().isoformat()
            METRICS["last_search_ms"] = duration_ms
        except SearchPreemptedError:
            return
        except Exception as e:
            logger.error("Radar stream search failed: %s", e)
            err_payload = {
                "stage": "error",
                "context_id": request.context_id,
                "error": str(e),
            }
            yield json.dumps(err_payload, ensure_ascii=False) + "\n"

    return StreamingResponse(_event_gen(), media_type="application/x-ndjson")


@app.post("/search/note-scan", response_model=RadarSearchResponse, tags=["Search"])
def note_scan_search(request: NoteScanRequest):
    """单次批量全篇扫描，聚合多段共识度并在 Discover 合并池上执行全局 MMR。"""
    start = time.perf_counter()
    if not request.parts:
        return RadarSearchResponse(
            context_id=request.context_id,
            related=[],
            discover=[],
            query_terms=[],
            query_mode="focus",
        )
    my_gen = _next_search_generation(request.vault_id)
    cancel_check = lambda: _is_search_preempted(request.vault_id, my_gen)
    scan_kwargs = dict(
        vault_id=request.vault_id,
        parts=request.parts,
        current_path=request.path,
        title=request.title,
        current_tags=request.tags,
        current_links=request.links,
        exclude_paths=request.exclude_paths,
        top_k_related=request.top_k_related or 4,
        top_k_discover=request.top_k_discover or 4,
        ranking_mode=request.ranking_mode or "balanced",
        mmr_lambda=request.mmr_lambda if request.mmr_lambda is not None else 0.65,
        custom_stopwords=request.custom_stopwords,
        suppressed_display_terms=request.suppressed_display_terms,
    )
    try:
        try:
            scan_result = radar_pipeline.execute_note_scan(**scan_kwargs, cancel_check=cancel_check)
        except TypeError:
            scan_result = radar_pipeline.execute_note_scan(**scan_kwargs)
    except SearchPreemptedError:
        logger.debug("Note scan [%s] preempted by newer request.", request.context_id)
        return RadarSearchResponse(
            context_id=request.context_id,
            related=[],
            discover=[],
            query_terms=[],
            query_mode="focus",
            warnings=["search_preempted"],
        )
    except Exception as e:
        logger.error("Note scan search failed: %s", e)
        raise HTTPException(status_code=500, detail=f"Note scan failed: {str(e)}")

    duration_ms = (time.perf_counter() - start) * 1000
    METRICS["total_searches"] += 1
    METRICS["last_search_at"] = datetime.now().isoformat()
    METRICS["last_search_ms"] = duration_ms
    logger.info("Note scan [%s] (%d parts) completed in %.2fms", request.context_id, len(request.parts), duration_ms)

    return RadarSearchResponse(
        context_id=request.context_id,
        related=[RadarCardItem(**item) for item in scan_result.get("related", [])],
        discover=[RadarCardItem(**item) for item in scan_result.get("discover", [])],
        query_terms=scan_result.get("query_terms", []),
        query_mode="focus",
        warnings=scan_result.get("warnings", []),
    )


@app.post("/index/compute-stopwords", tags=["Index"])
def compute_stopwords_api(request: MaintenanceRequest):
    if not request.vault_id:
        raise HTTPException(status_code=422, detail="vault_id is required")
    try:
        details = index_service.compute_vault_stopword_details(request.vault_id)
        return {"status": "success", "count": len(details["words"]), **details}
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/index/rebuild-fts", tags=["Index"])
def rebuild_fts_api():
    """全量重构完成后显式触发 FTS 倒排索引与 Vault 连续 IDF 词法统计构建"""
    try:
        storage.rebuild_fts_index()
        index_service.refresh_all_vault_lexical_stats()
        return {"status": "success", "message": "FTS inverted index rebuilt successfully."}
    except Exception as e:
        logger.error("Explicit rebuild FTS failed: %s", e)
        raise HTTPException(status_code=500, detail=str(e))


if __name__ == "__main__":
    import uvicorn

    host = os.getenv("SEMANTIX_HOST", "127.0.0.1")
    raw_port = os.getenv("SEMANTIX_PORT", "8000")
    try:
        port = int(raw_port)
    except ValueError:
        logger.warning("Invalid SEMANTIX_PORT '%s', falling back to 8000", raw_port)
        port = 8000

    log_level = os.getenv("SEMANTIX_LOG_LEVEL", "info").lower()
    logger.info("Starting Semantix Engine via CLI on %s:%d (log_level=%s)...", host, port, log_level)
    uvicorn.run("main:app", host=host, port=port, reload=False, log_level=log_level)

