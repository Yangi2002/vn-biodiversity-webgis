/** Runtime dependencies are injected; only the module reads environment/network globals. */
export const STAC_ENV = Symbol('STAC_ENV');
export const STAC_FETCH = Symbol('STAC_FETCH');
export type StacEnv = (name: string) => string | undefined;
export type StacFetch = typeof globalThis.fetch;
