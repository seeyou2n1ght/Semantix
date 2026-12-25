export interface IndexDocument {
    sourceSignature?: { mtime: number; size: number };
    vault_id: string;
    path: string;
    text: string;
    tags?: string[];
    links?: string[];
}

export interface BatchIndexRequest {
    documents: IndexDocument[];
}

export interface BatchIndexResponse {
    status: string;
    indexed: number;
    indexed_chunks?: number;
    failed_paths?: string[];
}

export interface DeleteIndexRequest {
    vault_id: string;
    paths: string[];
}

export interface DeleteIndexResponse {
    status: string;
    deleted?: number;
}

export interface IndexStatusResponse {
    total_notes: number;
    last_updated?: string;
    vault_id?: string;
}

export interface IndexPathsResponse {
    vault_id: string;
    paths: string[];
}

export interface ClearIndexRequestResponse {
    status: string;
    message: string;
    confirmation_token: string;
    scope: string;
}

export interface RecreateSchemaRequestResponse {
    status: string;
    message: string;
    confirmation_token: string;
    target_dim: number;
    affected_vaults: string[];
    reason: string;
}

export interface MaintenanceResponse {
    status: string;
    message?: string;
    bytes_before?: number;
    bytes_after?: number;
    versions_removed?: number;
    compacted?: boolean;
    grace_seconds?: number | null;
}

// --- Radar Dual Stream Types ---

export interface RadarContext {
    path?: string;
    title?: string;
    heading?: string;
    text: string;
    tags?: string[];
    links?: string[];
    scope?: 'focus' | 'note';
}

export interface RadarSearchRequest {
    vault_id: string;
    context_id: string;
    context: RadarContext;
    query_mode?: 'focus' | 'search';
    top_k_related?: number;
    top_k_discover?: number;
    ranking_mode?: 'fast' | 'balanced' | 'high_quality';
    exclude_paths?: string[];
    mmr_lambda?: number;
    custom_stopwords?: string[];
    suppressed_display_terms?: string[];
}

export interface NoteScanRequest {
    vault_id: string;
    context_id: string;
    path?: string;
    title?: string;
    parts: string[];
    tags?: string[];
    links?: string[];
    top_k_related?: number;
    top_k_discover?: number;
    ranking_mode?: 'fast' | 'balanced' | 'high_quality';
    exclude_paths?: string[];
    custom_stopwords?: string[];
    suppressed_display_terms?: string[];
    mmr_lambda?: number;
}

export interface RadarCardItem {
    id: string;
    path: string;
    title: string;
    snippet: string;
    source_text?: string;
    focus_text?: string;
    score: number;
    labels: string[];
    matched_chunk_index?: number;
    matched_terms?: string[];
}

export interface RadarSearchResponse {
    context_id: string;
    related: RadarCardItem[];
    discover: RadarCardItem[];
    warnings?: string[];
    query_terms?: string[];
    query_mode?: 'focus' | 'search';
}

export interface RadarStreamEvent extends RadarSearchResponse {
    stage: 'recall' | 'final' | 'error';
    error?: string;
}

export interface HealthResponse {
    status: 'ok' | 'loading' | 'error';
    message: string;
    engine_version?: string;
    api_version?: string;
    capabilities?: string[];
    model_profile?: string;
    embedding_model?: string;
    embedding_dim?: number;
    embedding_precision?: string;
    reranker_model?: string;
    reranker_revision?: string | null;
    reranker_status?: 'not_loaded' | 'loading' | 'ready' | 'error';
    reranker_device?: string | null;
    reranker_precision?: string | null;
    index_version?: string;
    requires_rebuild?: boolean;
    schema_error?: string | null;
    hardware?: {
        device?: string;
        device_name?: string;
        acceleration?: 'gpu' | 'mps' | 'none';
        cuda_available?: boolean;
        vram_total_mb?: number | null;
        vram_used_mb?: number | null;
        is_degraded?: boolean;
        fallback_reason?: string | null;
    };
}

