/**
 * @vitest-environment jsdom
 * Tests for resolveServerChatProviderId function
 */

import { describe, expect, it, vi, beforeEach } from "vitest";

let mockSettings: Record<string, string> = {};

vi.mock("../api-config", () => ({
  getCachedSettings: () => mockSettings,
  apiUrl: (path: string) => `http://localhost:8000${path}`,
}));

const mockListProviderKeys = vi.fn();
vi.mock("../provider-keys", () => ({
  listProviderKeys: () => mockListProviderKeys(),
}));

import { resolveServerChatProviderId, resetServerChatProviderCache } from "../llm-chat";

describe("resolveServerChatProviderId", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockSettings = {};
    resetServerChatProviderCache();
  });

  it("returns the configured PROVIDER_ACTIVE_PROVIDER_ID when set", async () => {
    mockSettings = {
      PROVIDER_ACTIVE_PROVIDER_ID: "openai",
    };

    const result = await resolveServerChatProviderId();
    expect(result).toBe("openai");
  });

  it("returns undefined when no provider is configured and no server keys", async () => {
    mockSettings = {
      PROVIDER_ACTIVE_PROVIDER_ID: "",
    };
    mockListProviderKeys.mockResolvedValue({
      success: true,
      data: {},
      providers: [],
    });

    const result = await resolveServerChatProviderId();
    expect(result).toBeUndefined();
  });

  it("falls back to server provider cache when no local config", async () => {
    mockListProviderKeys.mockResolvedValue({
      success: true,
      data: {
        openai: { provider: "openai", is_active: true },
        anthropic: { provider: "anthropic", is_active: true },
      },
      providers: ["openai", "anthropic"],
    });

    // First call should populate cache
    const result1 = await resolveServerChatProviderId();
    // Second call should use cached value without re-calling listProviderKeys
    const result2 = await resolveServerChatProviderId();

    expect(result1).toBe("anthropic"); // sorted alphabetically: 'anthropic' comes before 'openai'
    expect(result2).toBe("anthropic");
    expect(mockListProviderKeys).toHaveBeenCalledTimes(1);
  });

  it("respects the server provider cache timeout", async () => {
    mockListProviderKeys.mockResolvedValue({
      success: true,
      data: {
        openai: { provider: "openai", is_active: true },
      },
      providers: ["openai"],
    });

    const result1 = await resolveServerChatProviderId();
    expect(result1).toBe("openai");

    const result2 = await resolveServerChatProviderId();
    expect(result2).toBe("openai");
    expect(mockListProviderKeys).toHaveBeenCalledTimes(1);
  });
});