import { requestUrl, RequestUrlParam, RequestUrlResponse } from 'obsidian';
import { SemantixSettings } from '../settings';
import {
    BatchIndexRequest,
    BatchIndexResponse,
    DeleteIndexRequest,
    DeleteIndexResponse,
    IndexStatusResponse,
    IndexPathsResponse,
    RadarSearchRequest,
    RadarSearchResponse,
    RadarStreamEvent,
    NoteScanRequest,
    HealthResponse,
    ClearIndexRequestResponse,
    RecreateSchemaRequestResponse,
    MaintenanceResponse,
} from './types';

export enum HealthStatus {
    ERROR = "ERROR",           // Semantix responded with a permanent initialization failure.
    READY = "READY",           // Backend is ready.
    LOADING = "LOADING",       // Backend is loading models.
    AUTH_ERROR = "AUTH_ERROR", // Backend rejected API token (401).
    CONFLICT = "CONFLICT",     // Port is occupied by a non-Semantix service.
    NONE = "NONE"              // Port is unreachable / idle.
}

export class ApiClient {
    private settings: SemantixSettings;
    private vaultId: string;
    public lastHealthResponse: HealthResponse | null = null;
    private connectionIdentity: string;
    private healthRequestId = 0;

    supportsIndexedPaths(): boolean {
        return this.lastHealthResponse?.capabilities?.includes('vault_indexed_paths') === true;
    }

    supportsNoteScanBatch(): boolean {
        return this.lastHealthResponse?.capabilities?.includes('note_scan_batch') === true;
    }

    supportsRadarStream(): boolean {
        return this.lastHealthResponse?.capabilities?.includes('radar_stream') === true
            && typeof window !== 'undefined'
            && typeof window.fetch === 'function';
    }

    supportsSchemaRecreate(): boolean {
        return this.lastHealthResponse?.capabilities?.includes('schema_recreate') === true;
    }

    constructor(settings: SemantixSettings, vaultId: string) {
        this.settings = settings;
        this.vaultId = vaultId;
        this.connectionIdentity = this.getConnectionIdentity();
    }

    public updateSettings(settings: SemantixSettings, vaultId?: string) {
        this.settings = settings;
        if (vaultId) this.vaultId = vaultId;
        const identity = this.getConnectionIdentity();
        if (identity !== this.connectionIdentity) {
            this.connectionIdentity = identity;
            this.healthRequestId++;
            this.lastHealthResponse = null;
        }
    }

    private getConnectionIdentity(): string {
        return [this.baseUrl, this.settings.apiToken, this.vaultId].join('\0');
    }

    private get baseUrl(): string {
        // Ensure no trailing slash
        return this.settings.backendUrl.replace(/\/$/, '');
    }

    private getAuthHeaders(): Record<string, string> {
        if (this.settings.apiToken && this.settings.apiToken.trim() !== '') {
            return { "X-Semantix-Token": this.settings.apiToken.trim() };
        }
        return {};
    }

    /**
     * Test connection to the backend (/health)
     * @returns true if connected, false otherwise
     */
    async checkHealth(): Promise<boolean> {
        const status = await this.checkFullHealth();
        return status === HealthStatus.READY;
    }

    /**
     * 深度探活：识别端口是 Semantix 就绪/加载中/报错、被其他服务占用还是空闲。
     * 引入 5 秒硬超时机制，防止 Obsidian requestUrl 挂起导致 UI 无响应。
     */
    async checkFullHealth(): Promise<HealthStatus> {
        const requestId = ++this.healthRequestId;
        const fetchStatus = async (): Promise<HealthStatus> => {
            const identity = this.connectionIdentity;
            try {
                const url = `${this.baseUrl}/health`;
                const req: RequestUrlParam = {
                    url,
                    method: 'GET',
                    contentType: 'application/json',
                    headers: this.getAuthHeaders(),
                    throw: false
                };
                
                const res: RequestUrlResponse = await requestUrl(req);
                if (identity !== this.connectionIdentity || requestId !== this.healthRequestId) return HealthStatus.NONE;
                
                if (res.status === 401) {
                    this.lastHealthResponse = null;
                    return HealthStatus.AUTH_ERROR;
                }
                if (res.status === 200 && res.json) {
                    const healthData = res.json as HealthResponse;
                    const isSemantix = typeof healthData.engine_version === 'string' && typeof healthData.api_version === 'string';
                    if (isSemantix && healthData.status === 'ok') {
                        this.lastHealthResponse = healthData;
                        return HealthStatus.READY;
                    }
                    if (isSemantix && healthData.status === 'loading') {
                        this.lastHealthResponse = healthData;
                        return HealthStatus.LOADING;
                    }
                    if (isSemantix && healthData.status === 'error') {
                        this.lastHealthResponse = healthData;
                        return HealthStatus.ERROR;
                    }
                }
                this.lastHealthResponse = null;
                return HealthStatus.CONFLICT;
            } catch {
                if (identity === this.connectionIdentity && requestId === this.healthRequestId) {
                    this.lastHealthResponse = null;
                }
                return HealthStatus.NONE;
            }
        };

        let timerId: number | null = null;
        try {
            const timeout = new Promise<HealthStatus>((resolve) => {
                timerId = window.setTimeout(() => resolve(HealthStatus.NONE), 5000);
            });
            return await Promise.race([fetchStatus(), timeout]);
        } finally {
            this.clearTimer(timerId);
        }
    }

    private clearTimer(timerId: number | null): void {
        if (timerId === null) return;
        if (typeof window !== 'undefined' && typeof window.clearTimeout === 'function') {
            window.clearTimeout(timerId);
        }
    }

    private async fetchWithTimeout(req: RequestUrlParam, timeoutMs: number): Promise<RequestUrlResponse> {
        let timerId: number | null = null;
        try {
            const timeoutPromise = new Promise<never>((_, reject) => {
                timerId = window.setTimeout(() => {
                    reject(new Error(`Request timed out after ${timeoutMs}ms (${req.url})`));
                }, timeoutMs);
            });
            return await Promise.race([requestUrl(req), timeoutPromise]);
        } finally {
            this.clearTimer(timerId);
        }
    }

    private async requestJson<T>(
        endpoint: string,
        method: 'GET' | 'POST',
        body?: unknown,
        options: { errorLabel?: string; ignoreAbort?: boolean; timeoutMs?: number } = {}
    ): Promise<T | null> {
        try {
            const req: RequestUrlParam = {
                url: `${this.baseUrl}${endpoint}`,
                method,
                contentType: 'application/json',
                headers: this.getAuthHeaders(),
            };
            if (body !== undefined) {
                req.body = JSON.stringify(body);
            }
            const res = await this.fetchWithTimeout(req, options.timeoutMs ?? 15000);
            if (res.status === 200 && res.json) {
                return res.json as T;
            }
            return null;
        } catch (error) {
            if (options.ignoreAbort && error instanceof Error && error.name === 'AbortError') return null;
            if (options.errorLabel) console.error(`Semantix: ${options.errorLabel}.`, error);
            return null;
        }
    }

    private async requestOk(
        endpoint: string,
        method: 'GET' | 'POST',
        body?: unknown,
        timeoutMs: number = 15000
    ): Promise<boolean> {
        try {
            const req: RequestUrlParam = {
                url: `${this.baseUrl}${endpoint}`,
                method,
                contentType: 'application/json',
                headers: this.getAuthHeaders(),
            };
            if (body !== undefined) {
                req.body = JSON.stringify(body);
            }
            const res = await this.fetchWithTimeout(req, timeoutMs);
            return res.status === 200;
        } catch {
            return false;
        }
    }

    /**
     * Batch index documents
     */
    async indexBatch(request: BatchIndexRequest): Promise<BatchIndexResponse | null> {
        if (request.documents.length === 0) return { status: 'success', indexed: 0 };
        const payload: BatchIndexRequest = {
            documents: request.documents.map(doc => ({
                path: doc.path, text: doc.text, tags: doc.tags, links: doc.links,
                vault_id: doc.vault_id || this.vaultId
            }))
        };
        return this.requestJson<BatchIndexResponse>('/index/batch', 'POST', payload, {
            errorLabel: 'Batch index failed',
            timeoutMs: 60000
        });
    }

    /**
     * Delete files from index
     */
    async indexDelete(request: DeleteIndexRequest): Promise<DeleteIndexResponse | null> {
        if (request.paths.length === 0) return { status: 'success', deleted: 0 };
        return this.requestJson<DeleteIndexResponse>('/index/delete', 'POST', { ...request, vault_id: this.vaultId }, { errorLabel: 'Delete index failed' });
    }

    /**
     * Dual Stream Radar Search (/search/radar)
     */
    async radarSearch(request: RadarSearchRequest): Promise<RadarSearchResponse | null> {
        if (!request.context.text || request.context.text.trim() === '') {
            return { context_id: request.context_id, related: [], discover: [] };
        }
        return this.requestJson<RadarSearchResponse>(
            '/search/radar',
            'POST',
            { ...request, vault_id: this.vaultId },
            { errorLabel: 'Radar search failed', ignoreAbort: true, timeoutMs: 15000 }
        );
    }

    async radarSearchStream(
        request: RadarSearchRequest,
        onRecall: (response: RadarSearchResponse) => void
    ): Promise<RadarSearchResponse | null> {
        if (!request.context.text || request.context.text.trim() === '') {
            return { context_id: request.context_id, related: [], discover: [] };
        }
        if (!this.supportsRadarStream()) return null;

        const controller = new AbortController();
        const timeoutId = window.setTimeout(() => controller.abort(), 30000);
        try {
            const response = await window.fetch(`${this.baseUrl}/search/radar/stream`, {
                method: 'POST',
                headers: { 'Content-Type': 'application/json', ...this.getAuthHeaders() },
                body: JSON.stringify({ ...request, vault_id: this.vaultId }),
                signal: controller.signal
            });
            if (!response.ok || !response.body) return null;

            const reader = response.body.getReader();
            const decoder = new TextDecoder();
            let buffer = '';
            let finalResult: RadarSearchResponse | null = null;
            const consumeLine = (line: string): boolean => {
                if (!line.trim()) return true;
                let event: RadarStreamEvent;
                try {
                    event = JSON.parse(line) as RadarStreamEvent;
                } catch {
                    return false;
                }
                if (event.context_id !== request.context_id) return true;
                if (event.stage === 'error') return false;
                if (event.stage === 'recall') {
                    onRecall(event);
                } else if (event.stage === 'final') {
                    finalResult = event;
                }
                return true;
            };

            while (true) {
                const { done, value } = await reader.read();
                buffer += decoder.decode(value, { stream: !done });
                const lines = buffer.split('\n');
                buffer = lines.pop() || '';
                for (const line of lines) {
                    if (!consumeLine(line)) return null;
                }
                if (done) break;
            }
            if (buffer && !consumeLine(buffer)) return null;
            return finalResult;
        } catch (error) {
            console.error('Semantix: Radar stream failed.', error);
            return null;
        } finally {
            window.clearTimeout(timeoutId);
        }
    }

    /**
     * Batch Whole-Note Scan (/search/note-scan)
     */
    async noteScan(request: NoteScanRequest): Promise<RadarSearchResponse | null> {
        if (!request.parts || request.parts.length === 0) {
            return { context_id: request.context_id, related: [], discover: [] };
        }
        return this.requestJson<RadarSearchResponse>(
            '/search/note-scan',
            'POST',
            { ...request, vault_id: this.vaultId },
            { errorLabel: 'Note scan failed', ignoreAbort: true, timeoutMs: 30000 }
        );
    }

    async getIndexStatus(): Promise<IndexStatusResponse | null> {
        return this.requestJson<IndexStatusResponse>(
            `/index/status?vault_id=${encodeURIComponent(this.vaultId)}`,
            'GET',
            undefined,
            { errorLabel: 'Index status failed' }
        );
    }

    /**
     * Get all indexed document paths for the vault
     */
    async getIndexedPaths(vaultId?: string): Promise<string[] | null> {
        const targetVault = vaultId || this.vaultId;
        const identity = this.connectionIdentity;
        const data = await this.requestJson<IndexPathsResponse>(
            `/index/paths?vault_id=${encodeURIComponent(targetVault)}`,
            'GET',
            undefined,
            { errorLabel: 'Get indexed paths failed' }
        );
        if (data && identity === this.connectionIdentity && data.vault_id === targetVault
            && Array.isArray(data.paths) && data.paths.every(path => typeof path === 'string' && path.length > 0)) {
            return [...new Set(data.paths)];
        }
        return null;
    }

    /**
     * 清空向量数据库索引（两步确认）
     */
    async clearIndex(vaultId?: string): Promise<boolean> {
        const targetVault = vaultId || this.vaultId;
        if (!targetVault) {
            console.error("Semantix: Clear index aborted because vaultId is empty.");
            return false;
        }
        const clearData = await this.requestJson<ClearIndexRequestResponse>(
            `/index/clear/request?vault_id=${encodeURIComponent(targetVault)}`,
            'POST',
            undefined,
            { errorLabel: 'Clear index failed' }
        );
        const token = clearData?.confirmation_token;
        if (!token) return false;
        return this.requestOk('/index/clear/confirm', 'POST', {
            confirmation_token: token,
            vault_id: targetVault
        });
    }

    /**
     * 显式重建不兼容向量维度的底层表结构（两步确认，仅在 requires_rebuild=true 时被服务端允许）
     */
    async recreateSchema(): Promise<boolean> {
        const reqData = await this.requestJson<RecreateSchemaRequestResponse>(
            '/index/recreate-schema/request',
            'POST',
            undefined,
            { errorLabel: 'Recreate schema request failed', timeoutMs: 15000 }
        );
        const token = reqData?.confirmation_token;
        if (!token) return false;
        return this.requestOk('/index/recreate-schema/confirm', 'POST', {
            confirmation_token: token
        }, 30000);
    }

    public getVaultId(): string {
        return this.vaultId;
    }

    /**
     * 发送心跳信号，通知后端主客户端仍在运行
     */
    async ping(): Promise<void> {
        try {
            await requestUrl({
                url: `${this.baseUrl}/ping`,
                method: 'GET',
                contentType: 'application/json',
                headers: this.getAuthHeaders(),
                throw: false
            });
        } catch {
            // Heartbeat losses are tolerated within backend watchdog window.
        }
    }

    /**
     * 获取系统运行指标
     */
    async getMetrics(): Promise<Record<string, unknown> | null> {
        return this.requestJson<Record<string, unknown>>(
            `/metrics?vault_id=${encodeURIComponent(this.vaultId)}`,
            'GET'
        );
    }

    /**
     * 手动触发磁盘维护
     */
    async runMaintenance(retentionDays: number): Promise<boolean> {
        const res = await this.runMaintenanceDetailed(retentionDays, { reclaimNow: true });
        return res !== null && res.status === 'ok';
    }

    async runMaintenanceDetailed(
        retentionDays: number,
        options?: { reclaimNow?: boolean }
    ): Promise<MaintenanceResponse | null> {
        return this.requestJson<MaintenanceResponse>(
            '/maintenance/run',
            'POST',
            {
                retention_days: retentionDays,
                reclaim_now: Boolean(options?.reclaimNow)
            },
            { errorLabel: 'Database maintenance failed', timeoutMs: 60000 }
        );
    }

    /**
     * 显式触发 FTS 倒排索引即时构建
     */
    async rebuildFtsIndex(): Promise<boolean> {
        return this.requestOk('/index/rebuild-fts', 'POST', undefined, 60000);
    }
}
