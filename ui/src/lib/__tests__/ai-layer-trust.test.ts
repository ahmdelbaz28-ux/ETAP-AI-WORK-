/**
 * AI-layer remediation (review base 152625d) — UI contracts:
 * C3/C4 capability params, C5 numeric release, H4 newest-message pruning.
 */
import { describe, expect, it } from "vitest";
import {
  MAX_REQUEST_MESSAGES,
  WITHHELD_VALUE_TEXT,
  applyNumericRelease,
} from "../llm-chat";
import {
  anthropicMessageParams,
  geminiGenerationConfig,
  isRetiredModel,
  modelCapabilities,
  openAiChatParams,
} from "../model-capabilities";
import { pruneMessagesForBudget } from "../token-governance";

describe("model capabilities (C3/C4)", () => {
  it("uses max_completion_tokens and omits temperature for GPT-5 models", () => {
    expect(openAiChatParams("gpt-5.5", 4096)).toEqual({ max_completion_tokens: 4096 });
    expect(modelCapabilities("openai/gpt-5.4-mini", "openai").supportsTemperature).toBe(false);
  });

  it("keeps max_tokens and the engineering temperature for chat models", () => {
    expect(openAiChatParams("nvidia/nemotron-3.5-lightning-30b-a3b", 100)).toEqual({
      max_tokens: 100,
      temperature: 0.2,
    });
  });

  it("never sends sampling parameters to Anthropic", () => {
    const params = anthropicMessageParams("claude-sonnet-5-5", 512);
    expect(params).toEqual({ max_tokens: 512 });
    expect("temperature" in params).toBe(false);
    expect("top_p" in params).toBe(false);
  });

  it("omits temperature for unverified Gemini families and keeps it for verified Flash", () => {
    expect(geminiGenerationConfig("gemini-3.8-flash", 10)).toEqual({ maxOutputTokens: 10 });
    expect(geminiGenerationConfig("gemini-3-flash", 10)).toEqual({ maxOutputTokens: 10, temperature: 0.2 });
  });

  it("flags retired models (C7)", () => {
    // ids come from the policy's retired_models deny-list (no retired id is hard-coded here:
    // tests/test_provider_models_current.py keeps every retired id out of ui/src)
    expect(isRetiredModel("deepseek-chat")).toBe(true);
    expect(isRetiredModel("deepseek/deepseek-reasoner")).toBe(true);
    expect(isRetiredModel("gpt-5.5")).toBe(false);
  });
});

describe("numeric release (C5)", () => {
  it("replaces markers with verified text and withholds the rest", () => {
    const text = "Fault current ⟦n1⟧ and voltage ⟦n2⟧; unknown ⟦n3⟧.";
    const release = { "1": { text: "12.5 kA" }, "2": { text: "▒▒▒ kV", masked: true } };
    const out = applyNumericRelease(text, release);
    expect(out.withheld).toBe(2);
    expect(out.text).toBe(`Fault current 12.5 kA and voltage ▒▒▒ kV; unknown ${WITHHELD_VALUE_TEXT}.`);
  });

  it("withholds everything when the server sent no verdict (e.g. stream error)", () => {
    const out = applyNumericRelease("Value ⟦n1⟧", null);
    expect(out.text).toBe(`Value ${WITHHELD_VALUE_TEXT}`);
    expect(out.withheld).toBe(1);
  });

  it("leaves marker-free text untouched", () => {
    expect(applyNumericRelease("plain answer", undefined)).toEqual({ text: "plain answer", withheld: 0 });
  });

  it("exposes the request message cap that mirrors the server bound", () => {
    expect(MAX_REQUEST_MESSAGES).toBeLessThan(64);
  });
});

describe("history pruning (H4)", () => {
  it("never drops the newest message even when it alone exceeds the budget", () => {
    const messages = [
      { role: "user" as const, content: "x".repeat(4000) },
      { role: "assistant" as const, content: "y".repeat(4000) },
      { role: "user" as const, content: "the newest question" },
    ];
    const out = pruneMessagesForBudget(messages, 50, false);
    expect(out.at(-1)?.content).toBe("the newest question");
  });
});
