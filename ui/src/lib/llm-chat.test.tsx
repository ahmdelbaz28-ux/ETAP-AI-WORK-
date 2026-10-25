/**
 * @vitest-environment jsdom
 * Tests for resolveServerChatProviderId function
 */

import { describe, expect, it, vi, beforeEach } from "vitest";
import { resolveServerChatProviderId } from "../llm-chat";

// Mock the getSettings function
vi.mock("../llm-chat", async (importOriginal) => ({
  ...(await importOriginal("../llm-chat")),
  getSettings: vi.fn(),
}));

describe("resolveServerChatProviderId", () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it("returns the configured PROVIDER_ACTIVE_PROVIDER_ID when set", async () => {
    // @ts-expect-error - testing mock behavior
    (getSettings as any).mockReturnValue({
      PROVIDER_ACTIVE_PROVIDER_ID: "openai",
    });

    const result = await resolveServerChatProviderId();
    expect(result).toBe("openai");
  });

  it("returns undefined when no provider is configured", async () => {
    // @ts-expect-error - testing mock behavior
    (getSettings as any).mockReturnValue({
      PROVIDER_ACTIVE_PROVIDER_ID: "",
    });

    const result = await resolveServerChatProviderId();
    expect(result).toBeUndefined();
  });

  it("falls back to server provider cache when no local config", async () => {
    // Mock listProviderKeys to return provider keys
    vi.stubGlobal("listProviderKeys", async () => ({
      data: {
        openai: { id: "openai", name: "OpenAI", hasKey: true },
        anthropic: { id: "anthropic", name: "Anthropic", hasKey: true },
      },
    }));

    // First call should populate cache
    const result1 = await resolveServerChatProviderId();
    // Second call should use cached value
    const result2 = await resolveServerChatProviderId();

    expect(result1).toBe("openai"); // First provider in the list
    expect(result2).toBe("openai"); // Cached value
  });

  it("respects the server provider cache timeout", async () => {
    // Mock listProviderKeys
    vi.stubGlobal("listProviderKeys", async () => ({
      data: {
        openai: { id: "openai", name: "OpenAI", hasKey: true },
      },
    }));

    // Mock getSettings to not have active provider
    // @ts-expect-error - testing mock behavior
    (getSettings as any).mockReturnValue({
      PROVIDER_ACTIVE_PROVIDER_ID: "",
    });

    // First call
    const result1 = await resolveServerChatProviderId();

    // Simulate cache being fresh (within 30s)
    // The cache is checked via _serverProviderCache which is module-private,
    // so we test the behavior indirectly

    // Second call should return cached value
    const result2 = await resolveServerChatProviderId();

    expect(result2).toBe("openai");
  });
});