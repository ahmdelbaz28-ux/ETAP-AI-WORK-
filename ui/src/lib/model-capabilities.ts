/**
 * ui/src/lib/model-capabilities.ts — per-model request parameters (C3/C4).
 *
 * Mirrors `integrations/llm_request_params.py`: the rules come from
 * `config/llm-provider-policy.json` → `model_capabilities` (the single policy
 * point). A parameter the model rejects or ignores is never sent.
 */

import rawPolicy from "../../../config/llm-provider-policy.json";

interface CapabilityRule {
  id: string;
  api_type: string;
  match: string[];
  max_tokens_field: string;
  supports_temperature?: boolean;
  supports_top_p?: boolean;
}

interface CapabilityPolicy {
  model_capabilities?: { rules?: CapabilityRule[] };
}

const RULES: CapabilityRule[] = ((rawPolicy as CapabilityPolicy).model_capabilities?.rules ?? []) as CapabilityRule[];

export type WireType = "openai" | "anthropic" | "gemini";

export const ENGINEERING_TEMPERATURE = 0.2;

function stripPrefix(model: string): string {
  const name = (model ?? "").trim();
  return name.includes("/") ? (name.split("/").pop() as string) : name;
}

function globToRegExp(glob: string): RegExp {
  const escaped = glob.replace(/[.+^${}()|[\]\\]/g, "\\$&").replace(/\*/g, ".*").replace(/\?/g, ".");
  return new RegExp(`^${escaped}$`, "i");
}

export interface ModelCapabilities {
  id: string;
  maxTokensField: string;
  supportsTemperature: boolean;
  supportsTopP: boolean;
}

/** Capabilities of `model` on the `apiType` wire; unknown models omit optional sampling parameters. */
export function modelCapabilities(model: string, apiType: string): ModelCapabilities {
  const nativeField =
    apiType === "gemini" ? "generationConfig.maxOutputTokens" : "max_tokens";
  const conservative: ModelCapabilities = {
    id: "conservative-unverified",
    maxTokensField: nativeField,
    supportsTemperature: false,
    supportsTopP: false,
  };
  const name = stripPrefix(model).toLowerCase();
  const rule = RULES.find(
    (r) => r.api_type === apiType && r.match.some((g) => globToRegExp(g).test(name)),
  );
  if (!rule) return conservative;
  return {
    id: rule.id,
    maxTokensField: rule.max_tokens_field,
    supportsTemperature: rule.supports_temperature === true,
    supportsTopP: rule.supports_top_p === true,
  };
}

/** OpenAI-compatible chat-completions params: `{max_tokens | max_completion_tokens, temperature?}`. */
export function openAiChatParams(model: string, maxTokens: number): Record<string, number> {
  const caps = modelCapabilities(model, "openai");
  const params: Record<string, number> = { [caps.maxTokensField]: maxTokens };
  if (caps.supportsTemperature) params.temperature = ENGINEERING_TEMPERATURE;
  return params;
}

/** Anthropic `/messages` params. temperature/top_p/top_k are never sent (HTTP 400 on current models). */
export function anthropicMessageParams(model: string, maxTokens: number): Record<string, number> {
  const caps = modelCapabilities(model, "anthropic");
  return { [caps.maxTokensField]: maxTokens };
}

/** Gemini `generationConfig`. */
export function geminiGenerationConfig(model: string, maxTokens: number): Record<string, number> {
  const caps = modelCapabilities(model, "gemini");
  const config: Record<string, number> = {
    [caps.maxTokensField.replace("generationConfig.", "")]: maxTokens,
  };
  if (caps.supportsTemperature) config.temperature = ENGINEERING_TEMPERATURE;
  return config;
}

/** A retired model id is never offered to a provider (C7). */
export function isRetiredModel(model: string): boolean {
  const retired = ((rawPolicy as { retired_models?: { models?: { id: string }[] } }).retired_models?.models ?? []).map(
    (m) => m.id.toLowerCase(),
  );
  return retired.includes(stripPrefix(model).toLowerCase());
}
