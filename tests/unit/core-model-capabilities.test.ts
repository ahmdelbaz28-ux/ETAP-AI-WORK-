/**
 * AI-layer remediation (review base 152625d) — root runtime copy of the capability layer (C3/C4/C7).
 * Mirrors ui/src/lib/__tests__/ai-layer-trust.test.ts for src/core/model-capabilities.ts, the module
 * used by the Mastra runtime (src/core/providers.ts).
 */
import { describe, expect, it } from "vitest";
import {
  anthropicMessageParams,
  geminiGenerationConfig,
  isRetiredModel,
  modelCapabilities,
  openAiChatParams,
} from "../../src/core/model-capabilities";

describe("src/core/model-capabilities (C3/C4/C7)", () => {
  it("uses max_completion_tokens and omits temperature for GPT-5 reasoning models", () => {
    expect(openAiChatParams("gpt-5.5", 2048)).toEqual({ max_completion_tokens: 2048 });
    expect(modelCapabilities("openai/gpt-5.4-mini", "openai").supportsTemperature).toBe(false);
  });

  it("keeps max_tokens and the engineering temperature for chat models", () => {
    expect(openAiChatParams("nvidia/nemotron-3.5-lightning-30b-a3b", 256)).toEqual({ max_tokens: 256, temperature: 0.2 });
  });

  it("never sends sampling parameters to Anthropic", () => {
    const params = anthropicMessageParams("claude-sonnet-5-5", 512);
    expect(params).toEqual({ max_tokens: 512 });
    expect("temperature" in params).toBe(false);
  });

  it("omits temperature for unverified Gemini families and keeps it for verified Flash", () => {
    expect(geminiGenerationConfig("gemini-3.8-flash", 10)).toEqual({ maxOutputTokens: 10 });
    expect(geminiGenerationConfig("gemini-3-flash", 10)).toEqual({ maxOutputTokens: 10, temperature: 0.2 });
  });

  it("flags retired models with or without a provider prefix (C7)", () => {
    expect(isRetiredModel("gpt-4o")).toBe(true);
    expect(isRetiredModel("openai/gpt-4o-mini")).toBe(true);
    expect(isRetiredModel("deepseek-chat")).toBe(true);
    expect(isRetiredModel("gpt-5.5")).toBe(false);
  });
});
