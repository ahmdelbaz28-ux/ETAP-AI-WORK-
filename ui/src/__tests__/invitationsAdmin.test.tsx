/**
 * Invitations tab of the RBAC administration page: create an invitation with a role,
 * see its link once, cancel a pending invitation (owner, closed beta 2027-01-02, item 3).
 */
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeAll, beforeEach, describe, expect, it, vi } from "vitest";
import { NotificationProvider } from "../context/NotificationContext";
import { InvitationsTab } from "../pages/RbacAdmin";

vi.mock("../lib/api-config", () => ({ API_BASE_URL: "" }));
vi.mock("../lib/admin-fetch", () => ({
  authHeaders: (h: Record<string, string>) => h,
  // the real helper asks api.ts for the CSRF token on state-changing calls; here it is a
  // fixed value so the requests can be checked for it without a network round trip
  withCsrfToken: async (h: Record<string, string>, method?: string) =>
    method && method !== "GET" ? { ...h, "X-CSRF-Token": "csrf-test" } : h,
}));

const future = new Date(Date.now() + 7 * 86_400_000).toISOString();
const past = new Date(Date.now() - 86_400_000).toISOString();
const rows = [
  {
    id: "p1",
    email: "pending@utility.org",
    role: "engineer",
    expires_at: future,
    created_at: past,
    used_at: null,
    revoked_at: null,
  },
  {
    id: "u1",
    email: "used@utility.org",
    role: "viewer",
    expires_at: future,
    created_at: past,
    used_at: past,
    revoked_at: null,
  },
  {
    id: "r1",
    email: "revoked@utility.org",
    role: "engineer",
    expires_at: future,
    created_at: past,
    used_at: null,
    revoked_at: past,
  },
  {
    id: "e1",
    email: "expired@utility.org",
    role: "viewer",
    expires_at: past,
    created_at: past,
    used_at: null,
    revoked_at: null,
  },
];

function mockFetch() {
  const calls: { url: string; init?: RequestInit }[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      calls.push({ url, init });
      const method = init?.method ?? "GET";
      if (method === "POST") {
        const body = JSON.parse(String(init?.body));
        return new Response(
          JSON.stringify({
            ...rows[0],
            id: "new1",
            email: body.email,
            role: body.role,
            token: "tok",
            invite_url: "https://app.example/register#invite_token=tok&email=x",
          }),
          { status: 201 },
        );
      }
      if (method === "DELETE") {
        return new Response(JSON.stringify({ ...rows[0], id: "p1", revoked_at: past }), {
          status: 200,
        });
      }
      return new Response(JSON.stringify(rows), { status: 200 });
    }),
  );
  return calls;
}

function renderTab() {
  return render(
    <NotificationProvider>
      <InvitationsTab />
    </NotificationProvider>,
  );
}

describe("InvitationsTab", () => {
  let calls: { url: string; init?: RequestInit }[];
  beforeAll(() => {
    vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  });
  beforeEach(() => {
    calls = mockFetch();
  });

  it("lists every invitation with its status and offers Cancel on pending ones only", async () => {
    renderTab();
    await screen.findByText("pending@utility.org");
    expect(screen.getAllByTestId("invite-status").map((el) => el.textContent)).toEqual([
      "pending",
      "used",
      "revoked",
      "expired",
    ]);
    expect(screen.getAllByTestId("invite-cancel")).toHaveLength(1);
    expect(screen.queryByText("token")).toBeNull(); // the listing never carries a token
  });

  it("creates an invitation with the chosen role and shows its link once", async () => {
    renderTab();
    await screen.findByText("pending@utility.org");
    fireEvent.change(screen.getByTestId("invite-email"), { target: { value: "new@utility.org" } });
    fireEvent.change(screen.getByTestId("invite-role"), { target: { value: "viewer" } });
    fireEvent.click(screen.getByTestId("invite-create"));
    await screen.findByTestId("invite-link");
    const post = calls.find((c) => c.init?.method === "POST");
    expect(post?.url).toBe("/api/v1/auth/invites");
    expect(JSON.parse(String(post?.init?.body))).toEqual({
      email: "new@utility.org",
      role: "viewer",
    });
    // the API refuses a write without the CSRF header (403 in production before the fix)
    expect((post?.init?.headers as Record<string, string>)["X-CSRF-Token"]).toBe("csrf-test");
    const list = calls.find(
      (c) => (c.init?.method ?? "GET") === "GET" && c.url === "/api/v1/auth/invites",
    );
    expect((list?.init?.headers as Record<string, string>)["X-CSRF-Token"]).toBeUndefined();
    expect(screen.getByTestId("invite-link").textContent).toContain("#invite_token=tok");
    expect(screen.getByText(/shown once/i)).toBeTruthy();
  });

  it("cancels a pending invitation after a confirmation and reloads the list", async () => {
    vi.stubGlobal(
      "confirm",
      vi.fn(() => true),
    );
    renderTab();
    await screen.findByText("pending@utility.org");
    fireEvent.click(screen.getByTestId("invite-cancel"));
    await waitFor(() =>
      expect(
        calls.some((c) => c.url === "/api/v1/auth/invites/p1" && c.init?.method === "DELETE"),
      ).toBe(true),
    );
    await waitFor(() =>
      expect(
        calls.filter((c) => !c.init?.method || c.init.method === "GET").length,
      ).toBeGreaterThanOrEqual(2),
    );
  });

  it("does not create an invitation without an email address", async () => {
    renderTab();
    await screen.findByText("pending@utility.org");
    fireEvent.click(screen.getByTestId("invite-create"));
    await screen.findByText("Enter the email address of the person to invite");
    expect(calls.some((c) => c.init?.method === "POST")).toBe(false);
  });

  it("shows the server's reason when the creation is refused", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async (_url: string, init?: RequestInit) =>
        init?.method === "POST"
          ? new Response(JSON.stringify({ detail: "Invitation role is not assignable" }), {
              status: 403,
            })
          : new Response(JSON.stringify(rows), { status: 200 }),
      ),
    );
    renderTab();
    await screen.findByText("pending@utility.org");
    fireEvent.change(screen.getByTestId("invite-email"), { target: { value: "new@utility.org" } });
    fireEvent.click(screen.getByTestId("invite-create"));
    await screen.findByText("Invitation role is not assignable");
    expect(screen.queryByTestId("invite-link")).toBeNull();
  });

  it("copies the one-time link and confirms it", async () => {
    const writeText = vi.fn(async () => undefined);
    Object.defineProperty(navigator, "clipboard", { value: { writeText }, configurable: true });
    renderTab();
    await screen.findByText("pending@utility.org");
    fireEvent.change(screen.getByTestId("invite-email"), { target: { value: "new@utility.org" } });
    fireEvent.click(screen.getByTestId("invite-create"));
    await screen.findByTestId("invite-link");
    fireEvent.click(screen.getByTestId("invite-copy"));
    await screen.findByText(/Copied/);
    expect(writeText).toHaveBeenCalledWith(expect.stringContaining("#invite_token=tok"));
  });

  it("asks to copy by hand when the clipboard is unavailable", async () => {
    Object.defineProperty(navigator, "clipboard", {
      value: {
        writeText: vi.fn(async () => {
          throw new Error("denied");
        }),
      },
      configurable: true,
    });
    renderTab();
    await screen.findByText("pending@utility.org");
    fireEvent.change(screen.getByTestId("invite-email"), { target: { value: "new@utility.org" } });
    fireEvent.click(screen.getByTestId("invite-create"));
    await screen.findByTestId("invite-link");
    fireEvent.click(screen.getByTestId("invite-copy"));
    await screen.findByText(/Clipboard unavailable/);
    expect(screen.queryByText(/Copied/)).toBeNull();
  });

  it("shows the server's reason when the cancellation fails", async () => {
    vi.stubGlobal(
      "confirm",
      vi.fn(() => true),
    );
    vi.stubGlobal(
      "fetch",
      vi.fn(async (_url: string, init?: RequestInit) =>
        init?.method === "DELETE"
          ? new Response(JSON.stringify({ detail: "This invitation has already been used." }), {
              status: 409,
            })
          : new Response(JSON.stringify(rows), { status: 200 }),
      ),
    );
    renderTab();
    await screen.findByText("pending@utility.org");
    fireEvent.click(screen.getByTestId("invite-cancel"));
    await screen.findByText("This invitation has already been used.");
    expect(screen.getByTestId("invite-cancel")).toBeTruthy(); // still pending: the list was not reloaded as cancelled
  });

  it("shows the loading failure instead of the table and retries on request", async () => {
    let failing = true;
    vi.stubGlobal(
      "fetch",
      vi.fn(async () =>
        failing
          ? new Response(JSON.stringify({ detail: "Administrator role required" }), { status: 403 })
          : new Response(JSON.stringify(rows), { status: 200 }),
      ),
    );
    renderTab();
    await screen.findByText("Administrator role required");
    expect(screen.queryByTestId("invites-table")).toBeNull();
    failing = false;
    fireEvent.click(screen.getByText("Retry"));
    await screen.findByText("pending@utility.org");
    expect(screen.getByTestId("invites-table")).toBeTruthy();
  });

  it("shows the empty state when there is no invitation yet", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => new Response(JSON.stringify([]), { status: 200 })),
    );
    renderTab();
    await screen.findByText("No invitations yet");
    expect(screen.queryByTestId("invites-table")).toBeNull();
  });

  it("does not cancel when the administrator dismisses the confirmation", async () => {
    vi.stubGlobal(
      "confirm",
      vi.fn(() => false),
    );
    renderTab();
    await screen.findByText("pending@utility.org");
    fireEvent.click(screen.getByTestId("invite-cancel"));
    expect(calls.some((c) => c.init?.method === "DELETE")).toBe(false);
  });
});
