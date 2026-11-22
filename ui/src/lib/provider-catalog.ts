/**
 * ui/src/lib/provider-catalog.ts — fetch the provider catalog from the backend.
 *
 * The backend serves the catalog from `config/llm-provider-policy.json`, so
 * the UI can never offer a provider the backend does not support, and never
 * hide one it does. The catalog contains no secrets.
 */
import { useCallback, useEffect, useState } from "react";

import { request } from "./api";
import {
  applyProviderCatalog,
  type PopularProvider,
  type ProviderCatalogEntry,
  POPULAR_PROVIDERS,
} from "./providers";

export type { ProviderCatalogEntry } from "./providers";

const CATALOG_PATH = "/api/v1/providers/catalog";

interface CatalogResponse {
  success: boolean;
  data?: { providers?: ProviderCatalogEntry[] };
}

/** Fetch the provider catalog from the backend. */
export async function fetchProviderCatalog(): Promise<ProviderCatalogEntry[]> {
  const res = await request<CatalogResponse>(CATALOG_PATH);
  if (!res?.success) {
    throw new Error("The provider catalog could not be loaded from the server.");
  }
  const providers = res.data?.providers;
  if (!Array.isArray(providers)) {
    throw new Error("The provider catalog response was malformed.");
  }
  return providers;
}

/**
 * Fetch the catalog and publish it to the module-level `POPULAR_PROVIDERS`
 * array. Safe to call repeatedly — the array is replaced in place.
 */
export async function loadProviderCatalog(): Promise<PopularProvider[]> {
  const entries = await fetchProviderCatalog();
  return applyProviderCatalog(entries);
}

let catalogPromise: Promise<PopularProvider[]> | null = null;

/**
 * Ensure the catalog has been fetched at least once.
 *
 * Used by non-React code paths (the chat client) that need the provider
 * list without a component to trigger the fetch. A failed load is retried on
 * the next call.
 */
export function ensureProviderCatalog(): Promise<PopularProvider[]> {
  if (!catalogPromise) {
    catalogPromise = loadProviderCatalog().catch((err) => {
      catalogPromise = null;
      throw err;
    });
  }
  return catalogPromise;
}

export interface UseProviderCatalogResult {
  providers: PopularProvider[];
  loading: boolean;
  error: string | null;
  reload: () => Promise<void>;
}

/**
 * React hook: load the provider catalog and keep it in component state.
 */
export function useProviderCatalog(): UseProviderCatalogResult {
  const [providers, setProviders] = useState<PopularProvider[]>(() => [...POPULAR_PROVIDERS]);
  const [loading, setLoading] = useState<boolean>(POPULAR_PROVIDERS.length === 0);
  const [error, setError] = useState<string | null>(null);

  const reload = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const loaded = await loadProviderCatalog();
      setProviders([...loaded]);
    } catch (err) {
      setError(err instanceof Error ? err.message : "Failed to load the provider catalog.");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    if (providers.length === 0) {
      void reload();
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  return { providers, loading, error, reload };
}
