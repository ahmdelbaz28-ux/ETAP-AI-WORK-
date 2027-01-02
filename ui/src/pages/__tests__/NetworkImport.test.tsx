import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router";
/**
 * @vitest-environment jsdom
 *
 * Network import page (launch phase 1, item 2): the file is loaded or pasted, previewed with its
 * errors and summary, and saved only after the approval of that same content.
 */
import { beforeEach, describe, expect, it, vi } from "vitest";
import i18n from "../../i18n";
import NetworkImport, { formatFromFileName } from "../NetworkImport";

const HASH = "a".repeat(64);
const IEEE9 = '{"format":"etap-network-import/1","name":"IEEE 9-bus","base_mva":100,"buses":[]}';

const mockGetProject = vi.fn();
const mockPreview = vi.fn();
const mockCommit = vi.fn();
const mockNotify = vi.fn();

vi.mock("../../lib/api", async () => {
  const actual = await vi.importActual<typeof import("../../lib/api")>("../../lib/api");
  return {
    ...actual,
    getProject: (id: string) => mockGetProject(id),
    previewNetworkImport: (id: string, format: string, content: string) =>
      mockPreview(id, format, content),
    commitNetworkImport: (id: string, format: string, content: string, hash: string) =>
      mockCommit(id, format, content, hash),
  };
});

vi.mock("../../context/NotificationContext", () => ({
  useNotify: () => ({ notify: mockNotify, dismiss: vi.fn() }),
}));

function renderPage() {
  return render(
    <MemoryRouter initialEntries={["/advanced/projects/p1/import"]}>
      <Routes>
        <Route path="/advanced/projects/:projectId/import" element={<NetworkImport />} />
      </Routes>
    </MemoryRouter>,
  );
}

const validPreview = {
  valid: true,
  format: "etap-network-import/1",
  errors: [],
  warnings: [],
  summary: {
    name: "IEEE 9-bus",
    base_mva: 100,
    bus_count: 9,
    line_count: 6,
    transformer_count: 3,
    generator_count: 0,
    load_count: 3,
    slack_bus_ids: [1],
    voltage_levels_kv: [13.8, 16.5, 18, 230],
    total_load_mw: 315,
    total_generation_mw: 248,
    buses: [
      {
        bus_id: 1,
        name: "Gen 1 (16.5 kV)",
        base_kv: 16.5,
        bus_type: "slack",
        voltage_magnitude: 1.04,
        load_mw: 0,
        load_mvar: 0,
        generation_mw: 0,
      },
    ],
  },
  import_hash: HASH,
  system_config: { base_mva: 100, buses: [], lines: [], transformers: [] },
};

beforeEach(async () => {
  vi.clearAllMocks();
  await i18n.changeLanguage("en");
  mockGetProject.mockResolvedValue({ id: "p1", name: "Plant A", system_config: null });
  mockPreview.mockResolvedValue(validPreview);
  mockCommit.mockResolvedValue({
    saved: true,
    project_id: "p1",
    import_hash: HASH,
    summary: validPreview.summary,
  });
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => ({ ok: true, status: 200, text: async () => IEEE9 })),
  );
});

describe("formatFromFileName", () => {
  it("takes the format from the extension only", () => {
    expect(formatFromFileName("net.JSON")).toBe("json");
    expect(formatFromFileName("net.csv")).toBe("csv");
    expect(formatFromFileName("net.xlsx")).toBeNull();
    expect(formatFromFileName("net")).toBeNull();
  });
});

describe("NetworkImport page", () => {
  it("previews the example and saves it only after the approval of that preview", async () => {
    const user = userEvent.setup();
    renderPage();
    await screen.findByText("Plant A");

    await user.click(screen.getByTestId("network-import-example-json"));
    expect(screen.getByTestId("network-import-content")).toHaveValue(IEEE9);
    expect(screen.getByTestId("network-import-format")).toHaveValue("json");

    await user.click(screen.getByTestId("network-import-preview"));
    await waitFor(() => expect(mockPreview).toHaveBeenCalledWith("p1", "json", IEEE9));
    expect(await screen.findByTestId("network-import-summary")).toHaveTextContent("9");
    expect(screen.getByTestId("network-import-hash")).toHaveTextContent(HASH);

    const save = screen.getByTestId("network-import-save");
    const approve = screen.getByTestId("network-import-approve");
    expect(save).toBeDisabled();
    await user.click(approve);
    expect(save).toBeEnabled();
    await user.click(save);
    await waitFor(() => expect(mockCommit).toHaveBeenCalledWith("p1", "json", IEEE9, HASH));
    expect(await screen.findByText("Network saved")).toBeInTheDocument();
  });

  it("shows every located error and keeps the approval closed for an invalid network", async () => {
    const user = userEvent.setup();
    mockPreview.mockResolvedValue({
      ...validPreview,
      valid: false,
      import_hash: null,
      system_config: null,
      summary: {},
      errors: [
        { where: "line 1", message: "Unknown field 'x'.", suggestion: "x_pu" },
        {
          where: "bus 2",
          message: "'base_kv' must be a plain number, got '110 kV'.",
          suggestion: null,
        },
      ],
    });
    renderPage();
    await screen.findByText("Plant A");
    await user.click(screen.getByTestId("network-import-example-json"));
    await user.click(screen.getByTestId("network-import-preview"));

    const errors = await screen.findByTestId("network-import-errors");
    expect(errors).toHaveTextContent("line 1");
    expect(errors).toHaveTextContent("Did you mean 'x_pu'?");
    expect(errors).toHaveTextContent("110 kV");
    expect(screen.getByTestId("network-import-approve")).toBeDisabled();
    expect(screen.getByTestId("network-import-save")).toBeDisabled();
    expect(mockCommit).not.toHaveBeenCalled();
  });

  it("asks for a new preview when the content changed after the last one", async () => {
    const user = userEvent.setup();
    renderPage();
    await screen.findByText("Plant A");
    await user.click(screen.getByTestId("network-import-example-json"));
    await user.click(screen.getByTestId("network-import-preview"));
    await screen.findByTestId("network-import-summary");
    await user.click(screen.getByTestId("network-import-approve"));

    const content = screen.getByTestId("network-import-content");
    await user.type(content, " ");
    expect(screen.getByTestId("network-import-save")).toBeDisabled();
    expect(screen.queryByTestId("network-import-changed")).toBeInTheDocument();
    expect(mockCommit).not.toHaveBeenCalled();
  });

  it("refuses to save when the server reports other content than the preview", async () => {
    const user = userEvent.setup();
    mockCommit.mockRejectedValue(Object.assign(new Error("API 409"), { status: 409 }));
    renderPage();
    await screen.findByText("Plant A");
    await user.click(screen.getByTestId("network-import-example-json"));
    await user.click(screen.getByTestId("network-import-preview"));
    await screen.findByTestId("network-import-summary");
    await user.click(screen.getByTestId("network-import-approve"));
    await user.click(screen.getByTestId("network-import-save"));

    await waitFor(() =>
      expect(mockNotify).toHaveBeenCalledWith(
        "error",
        expect.stringContaining("changed after the preview"),
      ),
    );
    expect(screen.queryByTestId("network-import-preview-result")).toBeNull();
    expect(screen.getByTestId("network-import-save")).toBeDisabled();
  });

  it("announces that the project already has a network", async () => {
    mockGetProject.mockResolvedValue({
      id: "p1",
      name: "Plant A",
      system_config: { buses: [{}, {}] },
    });
    renderPage();
    const existing = await screen.findByTestId("network-import-existing");
    expect(existing).toHaveTextContent("2");
  });
});
