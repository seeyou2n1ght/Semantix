from pydantic import BaseModel, Field
from typing import List, Optional, Literal

# --- Indexing Models ---


class IndexDocument(BaseModel):
    vault_id: str = Field(..., description="Obsidian vault id")
    path: str = Field(..., description="Obsidian vault relative path of the note")
    text: str = Field(..., description="Cleaned text content of the note")
    tags: Optional[List[str]] = []
    links: Optional[List[str]] = []


class BatchIndexRequest(BaseModel):
    documents: List[IndexDocument]


class DeleteIndexRequest(BaseModel):
    vault_id: str = Field(..., description="Obsidian vault id")
    paths: List[str]


class MaintenanceRequest(BaseModel):
    retention_days: int = Field(7, ge=1, description="Number of days to keep old versions for scheduled background maintenance")
    vault_id: Optional[str] = Field(None, description="Optional vault id for scoped operations")
    reclaim_now: bool = Field(
        False,
        description="Manual user-triggered cleanup: prune versions older than a safe 60s reader grace window while preserving delete_unverified=False.",
    )


# --- Dual Stream Radar Models ---


class RadarContext(BaseModel):
    path: Optional[str] = Field(None, description="Current note path in vault")
    title: Optional[str] = Field(None, description="Current note title")
    heading: Optional[str] = Field(None, description="Current heading hierarchy under cursor")
    text: str = Field(..., description="Query focus text or note content")
    tags: Optional[List[str]] = Field(default_factory=list, description="Tags associated with current note")
    links: Optional[List[str]] = Field(default_factory=list, description="Outgoing links from current note")
    scope: Optional[str] = Field("focus", description="Context scope: focus, note, or search")


class RadarSearchRequest(BaseModel):
    vault_id: str = Field(..., description="Obsidian vault id")
    context_id: str = Field(..., description="Frontend generated stable context id")
    context: RadarContext = Field(..., description="Structured context")
    query_mode: Literal["focus", "search"] = Field("focus", description="focus (adaptive dual-stream) or search (unified list)")
    top_k_related: Optional[int] = Field(4, description="Count of related items to return")
    top_k_discover: Optional[int] = Field(4, description="Count of discover items to return")
    ranking_mode: Optional[str] = Field("balanced", description="fast, balanced, or high_quality")
    exclude_paths: Optional[List[str]] = Field(default_factory=list, description="Paths to exclude")
    enable_adaptive_filtering: bool = True
    custom_stopwords: List[str] = Field(default_factory=list)
    suppressed_display_terms: List[str] = Field(default_factory=list)
    mmr_lambda: Optional[float] = Field(0.65, ge=0.1, le=0.9, description="MMR diversity trade-off (lower = more diverse)")


class NoteScanRequest(BaseModel):
    vault_id: str = Field(..., description="Obsidian vault id")
    context_id: str = Field(..., description="Frontend generated stable context id")
    path: Optional[str] = Field(None, description="Current note path")
    title: Optional[str] = Field(None, description="Current note title")
    parts: List[str] = Field(default_factory=list, max_length=20, description="Up to 20 note text segments per scan batch")
    tags: Optional[List[str]] = Field(default_factory=list)
    links: Optional[List[str]] = Field(default_factory=list)
    exclude_paths: Optional[List[str]] = Field(default_factory=list)
    top_k_related: Optional[int] = Field(4)
    top_k_discover: Optional[int] = Field(4)
    ranking_mode: Optional[str] = Field("balanced")
    custom_stopwords: List[str] = Field(default_factory=list)
    suppressed_display_terms: List[str] = Field(default_factory=list)
    mmr_lambda: Optional[float] = Field(0.65, ge=0.1, le=0.9)


class RadarCardItem(BaseModel):
    id: str = Field(..., description="Unique card/note identifier for UI tracking")
    path: str = Field(..., description="Vault relative path")
    title: str = Field(..., description="Note title")
    snippet: str = Field(..., description="Relevant context snippet")
    source_text: Optional[str] = Field(None, description="Exact indexed child text for locating the source")
    focus_text: Optional[str] = Field(None, description="Focused sub-paragraph within source_text for display and preview")
    score: float = Field(..., description="Normalized score [0, 1]")
    labels: List[str] = Field(default_factory=list, description="Machine label codes (e.g. MISSING_LINK, CONCEPT_BRIDGE)")
    matched_chunk_index: Optional[int] = None
    matched_terms: List[str] = Field(default_factory=list, description="Filtered query terms present in this snippet")


class RadarSearchResponse(BaseModel):
    context_id: str = Field(..., description="Echoed context id from frontend request")
    related: List[RadarCardItem] = Field(default_factory=list)
    discover: List[RadarCardItem] = Field(default_factory=list)
    query_terms: List[str] = Field(default_factory=list, description="Top weighted terms/phrases used for lexical retrieval")
    query_mode: str = Field("focus", description="Echoed query mode: focus or search")
    warnings: List[str] = Field(default_factory=list, description="Unavailable retrieval/reranking stages")


# --- Status Models ---


class IndexStatusResponse(BaseModel):
    total_notes: int
    last_updated: Optional[str]
    vault_id: Optional[str] = None
    vault_stopwords: List[str] = Field(default_factory=list)


class IndexPathsResponse(BaseModel):
    vault_id: str
    paths: List[str] = Field(default_factory=list)


class MetricsResponse(BaseModel):
    total_indexed_docs: int
    total_searches: int
    last_index_at: Optional[str]
    last_index_ms: Optional[float]
    last_search_at: Optional[str]
    last_search_ms: Optional[float]
    last_maintenance_at: Optional[str]
    db_size_bytes: int = 0
    current_retention_days: int = 7


class ClearIndexConfirmRequest(BaseModel):
    confirmation_token: str = Field(..., description="Token from /index/clear/request")
    vault_id: Optional[str] = Field(
        None, description="Optional vault id to clear specific vault"
    )


class RecreateSchemaConfirmRequest(BaseModel):
    confirmation_token: str = Field(..., description="Token from /index/recreate-schema/request")
