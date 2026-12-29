// Last release with a user-facing engine change. Plugin-only releases keep this value.
export const RECOMMENDED_ENGINE_VERSION = '0.19.1';

export function isEngineOutdated(current: string): boolean {
    // Only compare the numeric x.y.z format used by Semantix releases.
    if (!/^\d+\.\d+\.\d+$/.test(current)) return false;
    return current.localeCompare(RECOMMENDED_ENGINE_VERSION, 'en', { numeric: true }) < 0;
}
