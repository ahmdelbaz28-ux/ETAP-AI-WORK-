/**
 * ui/src/lib/providers.ts — provider types + the runtime provider catalog.
 *
 * The provider list is NO LONGER hard-coded here. It is served by the
 * backend from `config/llm-provider-policy.json` (the single policy point)
 * and fetched through `GET /api/v1/providers/catalog`.
 *
 * `POPULAR_PROVIDERS` is kept as the module-level array every consumer
 * already imports; it is populated in place by `applyProviderCatalog()` so
 * existing references stay live. Call `loadProviderCatalog()` (see
 * `./provider-catalog`) once at startup, or use the `useProviderCatalog()`
 * hook inside a component.
 */

/** Wire protocol family of a provider. */
export type ProviderApiType = "openai" | "anthropic" | "gemini" | "cloudflare" | "cohere";

/** A model offered by a provider. */
export interface ProviderModel {
  id: string;
  name?: string;
  contextWindow?: number;
  /** True when the model is served on a free tier. */
  isFree?: boolean;
}

/** A provider as rendered by the UI. */
export interface PopularProvider {
  id: string;
  name: string;
  apiType: ProviderApiType;
  defaultBaseUrl: string;
  defaultModel: string;
  models: ProviderModel[];
  docsUrl?: string;
  /** Where the user obtains the API key (alias of docsUrl). */
  apiKeyUrl?: string;
  /** Accent colour for the provider dot (derived, not authoritative). */
  color?: string;
  /** True when the provider's default model is a free tier. */
  isFree?: boolean;
  /**
   * True when the endpoint (and model) is supplied by the user — the generic
   * "OpenAI Compatible" / "Anthropic Compatible" providers.
   */
  customEndpoint?: boolean;
  /** Configuration fields the user must supply (`base_url`, `model`, …). */
  userSupplied?: string[];
}

/** One provider entry as returned by `GET /api/v1/providers/catalog`. */
export interface ProviderCatalogEntry {
  id: string;
  name: string;
  api_type: string;
  base_url: string;
  default_model: string;
  models: string[];
  probe: {
    auth_scheme: "bearer" | "x_api_key" | "query_key";
    models_path: string;
    chat_probe?: { path: string; model: string; max_tokens?: number } | null;
    requires?: string[];
  } | null;
  docs_url: string;
  surfaces: string[];
  /** True when the endpoint (and model) is supplied by the user. */
  custom_endpoint?: boolean;
  /** Configuration fields the user must supply (`base_url`, `model`, …). */
  user_supplied?: string[];
}

/**
 * The live provider catalog.
 *
 * Populated from the backend; empty until the catalog has been fetched.
 */
export const POPULAR_PROVIDERS: PopularProvider[] = [];

const catalogListeners = new Set<() => void>();

/** Subscribe to catalog updates. Returns an unsubscribe function. */
export function subscribeProviderCatalog(listener: () => void): () => void {
  catalogListeners.add(listener);
  return () => {
    catalogListeners.delete(listener);
  };
}

/**
 * Replace the live catalog with `entries` (mutated in place so existing
 * imports keep working).
 */
export function applyProviderCatalog(entries: ProviderCatalogEntry[]): PopularProvider[] {
  const mapped = entries.map(mapCatalogEntry);
  POPULAR_PROVIDERS.splice(0, POPULAR_PROVIDERS.length, ...mapped);
  for (const listener of catalogListeners) {
    try {
      listener();
    } catch {
      // A misbehaving subscriber must not break the catalog update.
    }
  }
  return POPULAR_PROVIDERS;
}

/** Accent palette used for the provider dot (purely cosmetic). */
const PROVIDER_COLORS = [
  "#6366f1",
  "#8b5cf6",
  "#ec4899",
  "#f97316",
  "#eab308",
  "#22c55e",
  "#14b8a6",
  "#06b6d4",
  "#3b82f6",
];

/** Deterministic accent colour for a provider id. */
function colorForProvider(id: string): string {
  let hash = 0;
  for (let i = 0; i < id.length; i += 1) {
    hash = (hash * 31 + id.charCodeAt(i)) >>> 0;
  }
  return PROVIDER_COLORS[hash % PROVIDER_COLORS.length];
}

/** Map a backend catalog entry onto the UI provider shape. */
export function mapCatalogEntry(entry: ProviderCatalogEntry): PopularProvider {
  const defaultModel = entry.default_model || "";
  return {
    id: entry.id,
    name: entry.name || entry.id,
    apiType: (entry.api_type || "openai") as ProviderApiType,
    defaultBaseUrl: entry.base_url || "",
    defaultModel,
    models: (entry.models || []).map((id) => ({
      id,
      name: id,
      isFree: id.includes("free"),
    })),
    docsUrl: entry.docs_url || undefined,
    apiKeyUrl: entry.docs_url || undefined,
    color: colorForProvider(entry.id),
    isFree: defaultModel.includes("free"),
    customEndpoint: entry.custom_endpoint === true,
    userSupplied: entry.user_supplied || [],
  };
}

/** Look up a provider by id in the live catalog. */
export function findProvider(id: string): PopularProvider | undefined {
  return POPULAR_PROVIDERS.find((p) => p.id === id);
}
