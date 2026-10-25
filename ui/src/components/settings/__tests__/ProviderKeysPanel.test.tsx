/**
 * @vitest-environment jsdom
 *
 * P7a — ProviderKeysPanel tests
 * Covers: masked-only display, secret never persisted in browser storage,
 * key travels in request body (not URL), cancel/save clears the typed secret,
 * test/activate/delete flows, and error paths.
 *
 * provider-subsystem repair: the provider list is served by the backend
 * catalog (GET /api/v1/providers/catalog) — the panel must render exactly
 * what the backend offers and must surface the UPSTREAM probe message.
 * The fake secret TEST_PROVIDER_SECRET_123 is used everywhere — never a real key.
 */
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ProviderKeysPanel } from "../ProviderKeysPanel";

// jsdom userEvent flows are slow in this repo's CI environment — give headroom.
vi.setConfig({ testTimeout: 15000 });

const FAKE_SECRET = "TEST_PROVIDER_SECRET_123";

vi.mock("../../../lib/provider-keys", () => ({
  listProviderKeys: vi.fn(),
  saveProviderKey: vi.fn(),
  deleteProviderKey: vi.fn(),
  testProviderKey: vi.fn(),
  activateProviderKey: vi.fn(),
}));

vi.mock("../../../lib/provider-catalog", () => ({
  useProviderCatalog: vi.fn(),
}));

import {
  activateProviderKey,
  deleteProviderKey,
  listProviderKeys,
  saveProviderKey,
  testProviderKey,
} from "../../../lib/provider-keys";
import { useProviderCatalog } from "../../../lib/provider-catalog";

const mockedList = vi.mocked(listProviderKeys);
const mockedSave = vi.mocked(saveProviderKey);
const mockedTest = vi.mocked(testProviderKey);
const mockedActivate = vi.mocked(activateProviderKey);
const mockedDelete = vi.mocked(deleteProviderKey);
const mockedCatalog = vi.mocked(useProviderCatalog);

/** A trimmed catalog as the backend would serve it. */
const CATALOG = [
  {
    id: "openai",
    name: "OpenAI",
    api_type: "openai",
    base_url: "https://api.openai.com/v1",
    default_model: "gpt-5.5",
    models: ["gpt-5.5", "gpt-5.4-mini"],
    probe: {
      auth_scheme: "bearer" as const,
      models_path: "/models",
      chat_probe: null,
      requires: [],
    },
    docs_url: "https://platform.openai.com/api-keys",
    surfaces: ["chat_stream", "edge_gateway", "mastra", "byok"],
  },
  {
    id: "anthropic",
    name: "Anthropic",
    api_type: "anthropic",
    base_url: "https://api.anthropic.com/v1",
    default_model: "claude-sonnet-5-5",
    models: ["claude-sonnet-5-5", "claude-haiku-5-5"],
    probe: {
      auth_scheme: "x_api_key" as const,
      models_path: "/models",
      chat_probe: null,
      requires: [],
    },
    docs_url: "https://console.anthropic.com/settings/keys",
    surfaces: ["chat_stream", "byok"],
  },
];

const EXISTING_KEY = {
  provider: "openai",
  api_key_masked: "sk-***abcd",
  api_key_set: true,
  base_url: "https://api.openai.com/v1",
  model_name: "gpt-5.5",
  is_active: true,
  created_at: "2026-01-01T00:00:00Z",
  updated_at: "2026-01-02T00:00:00Z",
};

/**
 * A generic provider whose endpoint + model are supplied by the user.
 * Shape: the MAPPED catalog entry (`PopularProvider`) the hook returns.
 */
const CUSTOM_CATALOG_ENTRY = {
  id: "openai-compatible",
  name: "OpenAI Compatible (custom endpoint)",
  apiType: "openai" as const,
  defaultBaseUrl: "",
  defaultModel: "",
  models: [],
  docsUrl: "https://platform.openai.com/docs/api-reference",
  apiKeyUrl: "https://platform.openai.com/docs/api-reference",
  customEndpoint: true,
  userSupplied: ["base_url", "model"],
};

function emptyList() {
  return { success: true, data: {}, providers: [] };
}

function renderPanel() {
  const notify = vi.fn();
  render(<ProviderKeysPanel notify={notify} />);
  return { notify };
}

beforeEach(() => {
  vi.clearAllMocks();
  localStorage.clear();
  sessionStorage.clear();
  mockedList.mockResolvedValue(emptyList());
  mockedCatalog.mockReturnValue({
    providers: CATALOG,
    loading: false,
    error: null,
    reload: vi.fn(),
  });
});

// ── Rendering ──────────────────────────────────────────────────────────────────

describe("ProviderKeysPanel — rendering", () => {
  it("renders provider cards with Add Key actions when no keys are configured", async () => {
    renderPanel();
    await waitFor(() => expect(mockedList).toHaveBeenCalled());
    expect(screen.getByTestId("provider-add-openai")).toBeTruthy();
    expect(screen.getByTestId("provider-add-anthropic")).toBeTruthy();
    expect(screen.getByText("Providers & API Keys")).toBeTruthy();
  });

  it("renders exactly the providers the backend catalog offers", async () => {
    renderPanel();
    await waitFor(() => expect(screen.getByTestId("provider-add-openai")).toBeTruthy());
    // The catalog is the only source of truth — no hard-coded extra cards.
    expect(screen.getByTestId("provider-add-anthropic")).toBeTruthy();
    expect(screen.queryByTestId("provider-add-gemini")).toBeNull();
    expect(screen.queryByTestId("provider-add-cohere")).toBeNull();
  });

  it("does not offer Save/Test for a provider the backend does not support", async () => {
    mockedCatalog.mockReturnValue({
      providers: [CATALOG[0]],
      loading: false,
      error: null,
      reload: vi.fn(),
    });
    renderPanel();
    await waitFor(() => expect(screen.getByTestId("provider-add-openai")).toBeTruthy());
    expect(screen.queryByTestId("provider-add-anthropic")).toBeNull();
  });

  it("surfaces a catalog load failure instead of rendering an empty list", async () => {
    mockedCatalog.mockReturnValue({
      providers: [],
      loading: false,
      error: "The provider catalog could not be loaded from the server.",
      reload: vi.fn(),
    });
    renderPanel();
    await waitFor(() =>
      expect(screen.getByText(/provider catalog could not be loaded/i)).toBeTruthy(),
    );
    expect(screen.queryByTestId("provider-add-openai")).toBeNull();
  });

  it("displays the masked key and never a plaintext secret", async () => {
    mockedList.mockResolvedValue({
      success: true,
      data: { openai: EXISTING_KEY },
      providers: ["openai"],
    });
    renderPanel();
    await waitFor(() =>
      expect(screen.getByTestId("provider-masked-key-openai")).toBeTruthy(),
    );
    expect(screen.getByTestId("provider-masked-key-openai").textContent).toBe("sk-***abcd");
    // No plaintext secret anywhere in the DOM
    expect(screen.queryByText(FAKE_SECRET)).toBeNull();
    expect(document.body.innerHTML).not.toContain(FAKE_SECRET);
  });
});

// ── Save / Cancel / Security ───────────────────────────────────────────────────

describe("ProviderKeysPanel — save & cancel", () => {
  it(
    "saves via the API client (key in body) and clears the typed secret",
    async () => {
      const user = userEvent.setup();
      mockedSave.mockResolvedValue({ success: true, data: null, message: "saved" });
      renderPanel();

      await user.click(await screen.findByTestId("provider-add-openai"));
      const input = screen.getByTestId("provider-key-input-openai") as HTMLInputElement;
      await user.type(input, FAKE_SECRET);
      expect(input.value).toBe(FAKE_SECRET);
      expect(input.getAttribute("type")).toBe("password");

      await user.click(screen.getByTestId("provider-save-openai"));

      await waitFor(() => expect(mockedSave).toHaveBeenCalled());
      // Key goes to the API client (body, not URL) — URL contains no secret
      const [provider, inputArg] = mockedSave.mock.calls[0];
      expect(provider).toBe("openai");
      expect((inputArg as { api_key: string }).api_key).toBe(FAKE_SECRET);

      // Input cleared after save in all paths; secret gone from the DOM
      await waitFor(() =>
        expect(screen.queryByTestId("provider-key-input-openai")).toBeNull(),
      );
      expect(document.body.innerHTML).not.toContain(FAKE_SECRET);
    },
    15000,
  );

  it("clears the typed secret on cancel", async () => {
    const user = userEvent.setup();
    renderPanel();

    await user.click(await screen.findByTestId("provider-add-openai"));
    const input = screen.getByTestId("provider-key-input-openai") as HTMLInputElement;
    await user.type(input, FAKE_SECRET);

    await user.click(screen.getByTestId("provider-cancel-openai"));
    expect(mockedSave).not.toHaveBeenCalled();
    expect(screen.queryByTestId("provider-key-input-openai")).toBeNull();
    expect(document.body.innerHTML).not.toContain(FAKE_SECRET);
  });

  it("never persists secrets to browser storage during the save flow", async () => {
    const user = userEvent.setup();
    mockedSave.mockResolvedValue({ success: true, data: null, message: "saved" });
    renderPanel();

    await user.click(await screen.findByTestId("provider-add-openai"));
    await user.type(screen.getByTestId("provider-key-input-openai"), FAKE_SECRET);
    await user.click(screen.getByTestId("provider-save-openai"));
    await waitFor(() => expect(mockedSave).toHaveBeenCalled());

    const lsDump = JSON.stringify(localStorage);
    const ssDump = JSON.stringify(sessionStorage);
    expect(lsDump).not.toContain(FAKE_SECRET);
    expect(ssDump).not.toContain(FAKE_SECRET);
  });

  it("shows an error notification when saving fails and still clears the secret", async () => {
    const user = userEvent.setup();
    mockedSave.mockRejectedValue(new Error("backend unavailable"));
    const { notify } = renderPanel();

    await user.click(await screen.findByTestId("provider-add-openai"));
    await user.type(screen.getByTestId("provider-key-input-openai"), FAKE_SECRET);
    await user.click(screen.getByTestId("provider-save-openai"));

    await waitFor(() => expect(notify).toHaveBeenCalled());
    const errorCall = notify.mock.calls.find(([type]) => type === "error");
    expect(errorCall).toBeTruthy();
    await waitFor(() =>
      expect(screen.queryByTestId("provider-key-input-openai")).toBeNull(),
    );
    expect(document.body.innerHTML).not.toContain(FAKE_SECRET);
  });
});

// ── Test connection / Activate / Delete ────────────────────────────────────────

function renderWithExistingKey() {
  mockedList.mockResolvedValue({
    success: true,
    data: { openai: EXISTING_KEY },
    providers: ["openai"],
  });
  return renderPanel();
}

describe("ProviderKeysPanel — test, activate, delete", () => {

  it("shows a success badge when the backend test passes", async () => {
    const user = userEvent.setup();
    mockedTest.mockResolvedValue({
      success: true,
      data: {
        success: true,
        message: "OpenAI API key is valid — 42 models listed",
        provider: "openai",
        latency_ms: 214,
        reason: "ok",
      },
    });
    renderWithExistingKey();

    await user.click(await screen.findByTestId("provider-test-openai"));
    await waitFor(() =>
      expect(screen.getByTestId("provider-test-result-openai").textContent).toContain(
        "OpenAI API key is valid",
      ),
    );
  });

  it("renders the upstream probe message when the key is rejected", async () => {
    const user = userEvent.setup();
    mockedTest.mockResolvedValue({
      success: true,
      data: {
        success: false,
        message: "Anthropic returned HTTP 401: invalid x-api-key",
        provider: "anthropic",
        latency_ms: 190,
        reason: "invalid_key",
        http_status: 401,
      },
    });
    renderWithExistingKey();

    await user.click(await screen.findByTestId("provider-test-openai"));
    await waitFor(() =>
      expect(screen.getByTestId("provider-test-result-openai").textContent).toContain(
        "Anthropic returned HTTP 401: invalid x-api-key",
      ),
    );
    // ...and NOT a generic error string
    expect(screen.getByTestId("provider-test-result-openai").textContent).not.toContain(
      "Unknown provider",
    );
  });

  it("renders the upstream probe message when the endpoint is unreachable", async () => {
    const user = userEvent.setup();
    mockedTest.mockResolvedValue({
      success: true,
      data: {
        success: false,
        message: "Could not reach OpenAI at https://api.openai.com/v1: connection refused",
        provider: "openai",
        latency_ms: 120,
        reason: "network",
        http_status: null,
      },
    });
    renderWithExistingKey();

    await user.click(await screen.findByTestId("provider-test-openai"));
    await waitFor(() =>
      expect(screen.getByTestId("provider-test-result-openai").textContent).toContain(
        "Could not reach OpenAI",
      ),
    );
  });

  it("shows an error badge and notification when the backend test fails", async () => {
    const user = userEvent.setup();
    mockedTest.mockRejectedValue(new Error("network down"));
    const { notify } = renderWithExistingKey();

    await user.click(await screen.findByTestId("provider-test-openai"));
    await waitFor(() =>
      expect(screen.getByTestId("provider-test-result-openai").textContent).toContain(
        "network down",
      ),
    );
    expect(notify.mock.calls.some(([type]) => type === "error")).toBe(true);
  });

  it("deactivates an active key via the activate endpoint", async () => {
    const user = userEvent.setup();
    mockedActivate.mockResolvedValue({ success: true, message: "deactivated" });
    renderWithExistingKey();

    await user.click(await screen.findByTestId("provider-activate-openai"));
    await waitFor(() => expect(mockedActivate).toHaveBeenCalledWith("openai", false));
  });

  it("deletes the key after user confirmation and refreshes the list", async () => {
    const user = userEvent.setup();
    vi.spyOn(window, "confirm").mockReturnValue(true);
    mockedDelete.mockResolvedValue({ success: true, message: "deleted" });
    renderWithExistingKey();

    await user.click(await screen.findByTestId("provider-delete-openai"));
    await waitFor(() => expect(mockedDelete).toHaveBeenCalledWith("openai"));
    expect(window.confirm).toHaveBeenCalled();
  });

  it("does not delete when the user dismisses the confirmation", async () => {
    const user = userEvent.setup();
    vi.spyOn(window, "confirm").mockReturnValue(false);
    renderWithExistingKey();

    await user.click(await screen.findByTestId("provider-delete-openai"));
    expect(mockedDelete).not.toHaveBeenCalled();
  });
});

// ── Load errors ────────────────────────────────────────────────────────────────
describe("ProviderKeysPanel — load errors", () => {
  it("surfaces a load failure via notify without crashing", async () => {
    mockedList.mockRejectedValue(new Error("backend unreachable"));
    const { notify } = renderPanel();
    await waitFor(() => expect(notify).toHaveBeenCalled());
    const errorCall = notify.mock.calls.find(([type]) => type === "error");
    expect(errorCall).toBeTruthy();
    expect(String(errorCall?.[1])).toContain("backend unreachable");
    // Panel still renders provider cards (Add Key available)
    expect(screen.getByTestId("provider-add-openai")).toBeTruthy();
  });
});

// ── Generic custom endpoints ──────────────────────────────────────────────────

describe("ProviderKeysPanel — generic custom endpoint provider", () => {
  function renderCustomCatalog() {
    mockedCatalog.mockReturnValue({
      providers: [CUSTOM_CATALOG_ENTRY],
      loading: false,
      error: null,
      reload: vi.fn(),
    });
    return renderPanel();
  }

  it("marks the base URL as required for a custom endpoint provider", async () => {
    renderCustomCatalog();
    await userEvent.setup().click(await screen.findByTestId("provider-add-openai-compatible"));
    expect(screen.getByTestId("provider-baseurl-hint-openai-compatible")).toBeTruthy();
  });

  it("refuses to save a custom endpoint without a base URL", async () => {
    const user = userEvent.setup();
    mockedSave.mockResolvedValue({ success: true, data: null, message: "saved" });
    const { notify } = renderCustomCatalog();

    await user.click(await screen.findByTestId("provider-add-openai-compatible"));
    await user.type(screen.getByTestId("provider-key-input-openai-compatible"), FAKE_SECRET);
    await user.click(screen.getByTestId("provider-save-openai-compatible"));

    await waitFor(() => expect(notify).toHaveBeenCalled());
    expect(mockedSave).not.toHaveBeenCalled();
    const errorCall = notify.mock.calls.find(([type]) => type === "error");
    expect(String(errorCall?.[1]).toLowerCase()).toContain("base url");
  });

  it("saves the custom base URL and model once they are entered", async () => {
    const user = userEvent.setup();
    mockedSave.mockResolvedValue({ success: true, data: null, message: "saved" });
    renderCustomCatalog();

    await user.click(await screen.findByTestId("provider-add-openai-compatible"));
    await user.type(screen.getByTestId("provider-key-input-openai-compatible"), FAKE_SECRET);
    await user.type(
      screen.getByTestId("provider-baseurl-input-openai-compatible"),
      "https://api.example.com/v1",
    );
    await user.type(screen.getByTestId("provider-model-input-openai-compatible"), "my-model-v1");
    await user.click(screen.getByTestId("provider-save-openai-compatible"));

    await waitFor(() => expect(mockedSave).toHaveBeenCalled());
    const [provider, input] = mockedSave.mock.calls[0];
    expect(provider).toBe("openai-compatible");
    expect((input as { api_key: string }).api_key).toBe(FAKE_SECRET);
    expect((input as { base_url: string }).base_url).toBe("https://api.example.com/v1");
    expect((input as { model_name: string }).model_name).toBe("my-model-v1");
  });

  it("tests an unsaved custom endpoint inline and offers the discovered models", async () => {
    const user = userEvent.setup();
    mockedTest.mockResolvedValue({
      success: true,
      data: {
        success: true,
        message: "OpenAI Compatible (custom endpoint) API key is valid — 2 models listed",
        provider: "openai-compatible",
        latency_ms: 120,
        reason: "ok",
        http_status: 200,
        sample_models: ["model-a", "model-b"],
      },
    });
    renderCustomCatalog();

    await user.click(await screen.findByTestId("provider-add-openai-compatible"));
    await user.type(screen.getByTestId("provider-key-input-openai-compatible"), FAKE_SECRET);
    await user.type(
      screen.getByTestId("provider-baseurl-input-openai-compatible"),
      "https://api.example.com/v1",
    );
    await user.click(screen.getByTestId("provider-test-inline-openai-compatible"));

    await waitFor(() => expect(mockedTest).toHaveBeenCalled());
    const [provider, inline] = mockedTest.mock.calls[0];
    expect(provider).toBe("openai-compatible");
    expect((inline as { api_key: string }).api_key).toBe(FAKE_SECRET);
    expect((inline as { base_url: string }).base_url).toBe("https://api.example.com/v1");

    // The discovered models are offered as suggestions for the model field.
    await waitFor(() =>
      expect(screen.getByTestId("provider-model-suggestions-openai-compatible").textContent).toContain(
        "model-a",
      ),
    );
  });
});

