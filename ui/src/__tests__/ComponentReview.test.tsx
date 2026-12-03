import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import ComponentReview from "../pages/ComponentReview";

const notifyMock = vi.fn();
const navigateMock = vi.fn();

vi.mock("react-router", async () => {
  const actual = await vi.importActual<typeof import("react-router")>("react-router");
  return {
    ...actual,
    useNavigate: () => navigateMock,
  };
});

vi.mock("../context/NotificationContext", () => ({
  useNotify: () => ({ notify: notifyMock }),
}));

vi.mock("../lib/tokenStorage", () => ({
  getAuthToken: () => "test-admin-jwt",
}));

const pendingItem = {
  id: "pend-1",
  type: "transformer",
  category: "Power Transformer",
  name: "Dyn11 20MVA",
  manufacturer: "Siemens",
  model_number: "S20",
  specs: { rated_power_kva: 20000 },
  standards: ["IEC 60076"],
  is_verified: false,
  source: "community",
  review_status: "pending",
};

describe("ComponentReview workflow and promise handling (S9383)", () => {
  beforeEach(() => {
    notifyMock.mockReset();
    navigateMock.mockReset();
  });

  afterEach(() => {
    cleanup();
    vi.unstubAllGlobals();
    vi.clearAllMocks();
  });

  it("loads pending components and approves without floating promise errors", async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes("/verify")) {
        return { ok: true, json: async () => ({ status: "verified" }) } as Response;
      }
      return { ok: true, json: async () => [pendingItem] } as Response;
    });
    vi.stubGlobal("fetch", fetchMock);

    render(
      <MemoryRouter>
        <ComponentReview />
      </MemoryRouter>,
    );

    expect(await screen.findByText("Dyn11 20MVA")).toBeDefined();
    fireEvent.click(screen.getByRole("button", { name: /verify & approve/i }));
    fireEvent.click(await screen.findByText(/confirm approval/i));

    await waitFor(() => {
      expect(notifyMock).toHaveBeenCalledWith(
        "success",
        expect.stringContaining("approved and published"),
      );
    });
    expect(fetchMock).toHaveBeenCalledTimes(3);
  });
});
