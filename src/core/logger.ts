export type LogLevel = 'debug' | 'info' | 'warn' | 'error';

export interface LogEntry {
    ts: string;
    level: LogLevel;
    scope: string;
    message: string;
}

export interface DiagnosticSnapshot {
    pluginVersion?: string;
    vaultId?: string;
    backendMode?: string;
    backendUrl?: string;
    enginePhase?: string;
    lastServiceStatus?: string;
    debugLogging?: boolean;
    health?: Record<string, unknown> | null;
    apiToken?: string;
}

/**
 * 混合日志系统：
 * - 常驻轻量内存环形缓冲（INFO/WARN/ERROR + 引擎 stdout/stderr 尾部），默认零磁盘写入；
 * - 开启 debugLogging（本机设置）后放开 DEBUG 级追踪并同步输出到 DevTools Console。
 */
export class PluginLogger {
    private entries: LogEntry[] = [];
    private engineLines: string[] = [];
    private debugEnabled: boolean = false;
    private readonly maxEntries: number;
    private readonly maxEngineLines: number;

    constructor(options: { maxEntries?: number; maxEngineLines?: number; debugEnabled?: boolean } = {}) {
        this.maxEntries = options.maxEntries ?? 300;
        this.maxEngineLines = options.maxEngineLines ?? 200;
        this.debugEnabled = Boolean(options.debugEnabled);
    }

    public setDebugEnabled(enabled: boolean): void {
        this.debugEnabled = Boolean(enabled);
    }

    public isDebugEnabled(): boolean {
        return this.debugEnabled;
    }

    public debug(scope: string, message: string, detail?: unknown): void {
        if (!this.debugEnabled) return;
        const formatted = this.formatDetail(message, detail);
        this.pushEntry('debug', scope, formatted);
        console.debug(`[Semantix:${scope}] ${formatted}`);
    }

    public info(scope: string, message: string, detail?: unknown): void {
        const formatted = this.formatDetail(message, detail);
        this.pushEntry('info', scope, formatted);
        if (this.debugEnabled) {
            console.debug(`[Semantix:${scope}] ${formatted}`);
        }
    }

    public warn(scope: string, message: string, detail?: unknown): void {
        const formatted = this.formatDetail(message, detail);
        this.pushEntry('warn', scope, formatted);
        console.warn(`[Semantix:${scope}] ${formatted}`);
    }

    public error(scope: string, message: string, detail?: unknown): void {
        const formatted = this.formatDetail(message, detail);
        this.pushEntry('error', scope, formatted);
        console.error(`[Semantix:${scope}] ${formatted}`);
    }

    public recordEngineOutput(stream: 'stdout' | 'stderr', chunk: string): void {
        const lines = chunk.split(/\r?\n/);
        const ts = new Date().toISOString().slice(11, 23);
        for (const raw of lines) {
            const trimmed = raw.trimEnd();
            if (!trimmed) continue;
            const line = `${ts} [${stream}] ${trimmed}`;
            this.engineLines.push(line);
            if (this.engineLines.length > this.maxEngineLines) {
                this.engineLines.splice(0, this.engineLines.length - this.maxEngineLines);
            }
            if (this.debugEnabled) {
                console.debug(`[Semantix:engine:${stream}] ${trimmed}`);
            }
        }
    }

    public getEntries(): readonly LogEntry[] {
        return this.entries;
    }

    public getEngineLines(): readonly string[] {
        return this.engineLines;
    }

    public clear(): void {
        this.entries = [];
        this.engineLines = [];
    }

    public static sanitize(text: string, secret?: string): string {
        let out = text;
        if (secret && secret.trim().length > 0) {
            out = out.split(secret.trim()).join('[REDACTED]');
        }
        out = out.replace(/(X-Semantix-Token["']?\s*[:=]\s*["']?)([^\s"',}]+)/gi, '$1[REDACTED]');
        out = out.replace(/(SEMANTIX_API_TOKEN\s*=\s*)([^\s]+)/gi, '$1[REDACTED]');
        return out;
    }

    public buildDiagnosticReport(snapshot: DiagnosticSnapshot): string {
        const secret = snapshot.apiToken;
        const health = snapshot.health ?? null;
        const summaryLines: string[] = [
            `# Semantix Diagnostic Report`,
            `Generated: ${new Date().toISOString()}`,
            `Plugin: v${snapshot.pluginVersion || 'unknown'}`,
            `Vault ID: ${snapshot.vaultId || 'N/A'}`,
            `Mode: ${snapshot.backendMode || 'unknown'} (${snapshot.backendUrl || 'N/A'})`,
            `Engine Phase: ${snapshot.enginePhase || 'unknown'}`,
            `Debug Logging: ${snapshot.debugLogging ? 'enabled' : 'disabled'}`,
        ];
        if (snapshot.lastServiceStatus) {
            summaryLines.push(`Last Service Status: ${snapshot.lastServiceStatus}`);
        }
        if (health) {
            const asText = (v: unknown, fallback = '?'): string =>
                typeof v === 'string' || typeof v === 'number' || typeof v === 'boolean' ? String(v) : fallback;
            summaryLines.push(
                `Engine: v${asText(health.engine_version)} | API: v${asText(health.api_version)} | Status: ${asText(health.status)}`,
                `Profile: ${asText(health.model_profile)} | Embedding: ${asText(health.embedding_model)} (${asText(health.embedding_dim)}d ${asText(health.embedding_precision, '')})`.trim(),
                `Reranker: ${asText(health.reranker_model)} (${asText(health.reranker_status)} / ${asText(health.reranker_precision, '')})`.trim(),
            );
            if (health.requires_rebuild) {
                summaryLines.push(`Requires Rebuild: true (${asText(health.schema_error, '')})`);
            }
            if (health.message) {
                summaryLines.push(`Health Message: ${asText(health.message, '')}`);
            }
        }

        const recentPluginLogs = this.entries.slice(-80).map(
            e => `${e.ts} [${e.level.toUpperCase()}] [${e.scope}] ${e.message}`
        );
        const recentEngineLogs = this.engineLines.slice(-80);

        const sections = [
            summaryLines.join('\n'),
            `\n## Recent Plugin Logs (${recentPluginLogs.length}/${this.entries.length})`,
            recentPluginLogs.length > 0 ? recentPluginLogs.join('\n') : '(none)',
            `\n## Recent Engine Output (${recentEngineLogs.length}/${this.engineLines.length})`,
            recentEngineLogs.length > 0 ? recentEngineLogs.join('\n') : '(none)',
        ];

        return PluginLogger.sanitize(sections.join('\n'), secret);
    }

    private pushEntry(level: LogLevel, scope: string, message: string): void {
        const ts = new Date().toISOString().slice(11, 23);
        this.entries.push({ ts, level, scope, message });
        if (this.entries.length > this.maxEntries) {
            this.entries.splice(0, this.entries.length - this.maxEntries);
        }
    }

    private formatDetail(message: string, detail?: unknown): string {
        if (detail === undefined) return message;
        if (detail instanceof Error) {
            return `${message} (${detail.message})`;
        }
        if (typeof detail === 'string') {
            return `${message} (${detail})`;
        }
        try {
            return `${message} (${JSON.stringify(detail)})`;
        } catch {
            return message;
        }
    }
}
