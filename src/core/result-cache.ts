import { RadarSearchResponse } from '../api/types';

interface CacheEntry {
    response: RadarSearchResponse;
    cachedAt: number;
}

/**
 * In-memory L1 session cache for instant (0ms) card restoration when switching
 * back to recently viewed notes/paragraphs or exiting Active Search.
 * Automatically invalidated when index state or retrieval settings change.
 */
export class RadarResultCache {
    private entries = new Map<string, CacheEntry>();
    private revision = 0;
    private readonly maxEntries: number;
    private readonly ttlMs: number;

    constructor(maxEntries = 128, ttlMs = 5 * 60 * 1000) {
        this.maxEntries = maxEntries;
        this.ttlMs = ttlMs;
    }

    public getRevision(): number {
        return this.revision;
    }

    public invalidate(): void {
        this.revision++;
        this.entries.clear();
    }

    public get(key: string): RadarSearchResponse | null {
        const entry = this.entries.get(key);
        if (!entry) return null;
        if (Date.now() - entry.cachedAt > this.ttlMs) {
            this.entries.delete(key);
            return null;
        }
        // Refresh LRU recency
        this.entries.delete(key);
        this.entries.set(key, entry);
        return entry.response;
    }

    public set(key: string, response: RadarSearchResponse): void {
        if (this.entries.has(key)) {
            this.entries.delete(key);
        }
        this.entries.set(key, { response, cachedAt: Date.now() });
        while (this.entries.size > this.maxEntries) {
            const oldest = this.entries.keys().next();
            if (oldest.done) break;
            this.entries.delete(oldest.value);
        }
    }
}
