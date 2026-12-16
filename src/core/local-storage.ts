import type { App } from 'obsidian';
import type { LocalSettings, SyncedSettings, SemantixSettings } from '../settings';
import { LOCAL_SETTING_KEYS, SYNCED_SETTING_KEYS } from '../settings';

export interface FileSignature {
    mtime: number;
    size: number;
}

export type SignatureSnapshots = Record<string, Record<string, FileSignature>>;

export interface SignatureStore {
    load(vaultId: string): Promise<SignatureSnapshots | null>;
    save(vaultId: string, snapshots: SignatureSnapshots): Promise<void>;
}

export const LOCAL_SETTINGS_STORAGE_KEY = 'semantix-local-settings';
export const CHIP_DISMISS_COUNTS_STORAGE_KEY = 'semantix-chip-dismiss-counts';
const MAX_CHIP_DISMISS_TRACKED = 200;
const SIGNATURE_DB_NAME = 'semantix-local-state';
const SIGNATURE_DB_VERSION = 1;
const SIGNATURE_STORE_NAME = 'index-signatures';

interface LocalStorageApp {
    loadLocalStorage?: (key: string) => unknown;
    saveLocalStorage?: (key: string, data: unknown) => void;
}

export function pickLocalSettings(source: Partial<SemantixSettings>): Partial<LocalSettings> {
    const picked: Partial<LocalSettings> = {};
    for (const key of LOCAL_SETTING_KEYS) {
        if (source[key] !== undefined) {
            Object.assign(picked, { [key]: source[key] });
        }
    }
    return picked;
}

export function pickSyncedSettings(source: Partial<SemantixSettings>): Partial<SyncedSettings> {
    const picked: Partial<SyncedSettings> = {};
    for (const key of SYNCED_SETTING_KEYS) {
        if (source[key] !== undefined) {
            Object.assign(picked, { [key]: source[key] });
        }
    }
    return picked;
}

export function hasAnyLocalSetting(source: Record<string, unknown> | null | undefined): boolean {
    if (!source || typeof source !== 'object' || Array.isArray(source)) return false;
    return LOCAL_SETTING_KEYS.some(key => source[key] !== undefined);
}

export function loadLocalDeviceSettings(app: App | undefined): Partial<LocalSettings> | null {
    const storageApp = app as LocalStorageApp | undefined;
    if (!storageApp || typeof storageApp.loadLocalStorage !== 'function') {
        return null;
    }
    try {
        const raw = storageApp.loadLocalStorage(LOCAL_SETTINGS_STORAGE_KEY);
        if (!raw || typeof raw !== 'object' || Array.isArray(raw)) {
            return null;
        }
        return pickLocalSettings(raw as Partial<SemantixSettings>);
    } catch (error) {
        console.warn('Semantix: Could not read device-local settings.', error);
        return null;
    }
}

export function saveLocalDeviceSettings(app: App | undefined, settings: LocalSettings): void {
    const storageApp = app as LocalStorageApp | undefined;
    if (!storageApp || typeof storageApp.saveLocalStorage !== 'function') {
        return;
    }
    const payload = pickLocalSettings(settings);
    storageApp.saveLocalStorage(LOCAL_SETTINGS_STORAGE_KEY, payload);
}

export function loadChipDismissCounts(app: App | undefined): Record<string, number> {
    const storageApp = app as LocalStorageApp | undefined;
    if (!storageApp || typeof storageApp.loadLocalStorage !== 'function') {
        return {};
    }
    try {
        const raw = storageApp.loadLocalStorage(CHIP_DISMISS_COUNTS_STORAGE_KEY);
        if (!raw || typeof raw !== 'object' || Array.isArray(raw)) {
            return {};
        }
        const cleaned: Record<string, number> = {};
        const entries = Object.entries(raw as Record<string, unknown>).slice(-MAX_CHIP_DISMISS_TRACKED);
        for (const [term, count] of entries) {
            const key = term.trim().toLowerCase();
            if (key && typeof count === 'number' && Number.isInteger(count) && count > 0) {
                cleaned[key] = count;
            }
        }
        return cleaned;
    } catch (error) {
        console.warn('Semantix: Could not read chip dismiss counts.', error);
        return {};
    }
}

export function saveChipDismissCounts(app: App | undefined, counts: Record<string, number>): void {
    const storageApp = app as LocalStorageApp | undefined;
    if (!storageApp || typeof storageApp.saveLocalStorage !== 'function') {
        return;
    }
    const validEntries: [string, number][] = [];
    for (const [term, count] of Object.entries(counts)) {
        const key = term.trim().toLowerCase();
        if (key && Number.isInteger(count) && count > 0) {
            validEntries.push([key, count]);
        }
    }
    const trimmed = validEntries.slice(-MAX_CHIP_DISMISS_TRACKED);
    const payload: Record<string, number> = {};
    for (const [key, count] of trimmed) {
        payload[key] = count;
    }
    try {
        storageApp.saveLocalStorage(CHIP_DISMISS_COUNTS_STORAGE_KEY, payload);
    } catch (error) {
        console.warn('Semantix: Could not persist chip dismiss counts.', error);
    }
}

export function sanitizeSignatureSnapshots(
    raw: unknown,
    filterVaultId?: string
): SignatureSnapshots | null {
    if (!raw || typeof raw !== 'object' || Array.isArray(raw)) {
        return null;
    }
    const suffix = filterVaultId ? `\0${filterVaultId}` : null;
    const snapshots: SignatureSnapshots = {};
    let hasEntry = false;
    for (const [key, value] of Object.entries(raw as Record<string, unknown>)) {
        if (suffix && !key.endsWith(suffix)) continue;
        if (!value || typeof value !== 'object' || Array.isArray(value)) continue;
        const valid: Record<string, FileSignature> = {};
        for (const [path, signature] of Object.entries(value as Record<string, unknown>)) {
            const sig = signature as FileSignature | null;
            if (sig && Number.isFinite(sig.mtime) && Number.isFinite(sig.size)) {
                valid[path] = { mtime: sig.mtime, size: sig.size };
            }
        }
        snapshots[key] = valid;
        hasEntry = true;
    }
    return hasEntry ? snapshots : null;
}

export class IndexedDbSignatureStore implements SignatureStore {
    private dbPromise: Promise<IDBDatabase> | null = null;
    private readonly dbName: string;
    private readonly factoryOverride?: IDBFactory | null;

    constructor(options?: { dbName?: string; indexedDB?: IDBFactory | null }) {
        this.dbName = options?.dbName || SIGNATURE_DB_NAME;
        this.factoryOverride = options?.indexedDB;
    }

    private getIndexedDb(): IDBFactory | null {
        if (this.factoryOverride !== undefined) return this.factoryOverride;
        if (typeof window !== 'undefined' && window.indexedDB) return window.indexedDB;
        return null;
    }

    private openDb(): Promise<IDBDatabase> {
        if (this.dbPromise) return this.dbPromise;
        const factory = this.getIndexedDb();
        if (!factory) {
            return Promise.reject(new Error('IndexedDB unavailable'));
        }
        const opening = new Promise<IDBDatabase>((resolve, reject) => {
            let request: IDBOpenDBRequest;
            try {
                request = factory.open(this.dbName, SIGNATURE_DB_VERSION);
            } catch (error) {
                reject(error instanceof Error ? error : new Error(String(error)));
                return;
            }
            request.onupgradeneeded = () => {
                const db = request.result;
                if (!db.objectStoreNames.contains(SIGNATURE_STORE_NAME)) {
                    db.createObjectStore(SIGNATURE_STORE_NAME);
                }
            };
            request.onsuccess = () => {
                const db = request.result;
                db.onversionchange = () => {
                    db.close();
                    if (this.dbPromise === opening) this.dbPromise = null;
                };
                db.onclose = () => {
                    if (this.dbPromise === opening) this.dbPromise = null;
                };
                resolve(db);
            };
            request.onerror = () => {
                reject(request.error || new Error('Failed to open IndexedDB'));
            };
            request.onblocked = () => {
                reject(new Error('IndexedDB open blocked'));
            };
        });
        this.dbPromise = opening.catch(error => {
            if (this.dbPromise === opening) this.dbPromise = null;
            throw error;
        });
        return this.dbPromise;
    }

    public async load(vaultId: string): Promise<SignatureSnapshots | null> {
        if (!this.getIndexedDb()) return null;
        try {
            const db = await this.openDb();
            return await new Promise<SignatureSnapshots | null>((resolve, reject) => {
                const tx = db.transaction(SIGNATURE_STORE_NAME, 'readonly');
                const store = tx.objectStore(SIGNATURE_STORE_NAME);
                const request = store.get(vaultId);
                request.onsuccess = () => {
                    resolve(sanitizeSignatureSnapshots(request.result));
                };
                request.onerror = () => {
                    reject(request.error || new Error('Failed to read index signatures from IndexedDB'));
                };
            });
        } catch (error) {
            console.warn('Semantix: IndexedDB unavailable when reading index signatures; falling back to memory.', error);
            return null;
        }
    }

    public async save(vaultId: string, snapshots: SignatureSnapshots): Promise<void> {
        if (!this.getIndexedDb()) return;
        const db = await this.openDb();
        const cloned = JSON.parse(JSON.stringify(snapshots)) as SignatureSnapshots;
        await new Promise<void>((resolve, reject) => {
            const tx = db.transaction(SIGNATURE_STORE_NAME, 'readwrite');
            const store = tx.objectStore(SIGNATURE_STORE_NAME);
            store.put(cloned, vaultId);
            tx.oncomplete = () => resolve();
            tx.onerror = () => reject(tx.error || new Error('Failed to persist index signatures to IndexedDB'));
            tx.onabort = () => reject(tx.error || new Error('IndexedDB transaction aborted'));
        });
    }
}
