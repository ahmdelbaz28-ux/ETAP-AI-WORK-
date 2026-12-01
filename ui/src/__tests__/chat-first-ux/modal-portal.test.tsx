import { fireEvent, render, screen } from "@testing-library/react";
import { useState } from "react";
import { describe, expect, it, vi } from "vitest";
import { Modal } from "../../components/ui/Modal";
import { ApprovalCard } from "../../components/cards/ApprovalCard";

vi.mock("react-i18next", async (importOriginal) => {
  const actual = await importOriginal<typeof import("react-i18next")>();
  return {
    ...actual,
    useTranslation: () => ({
      t: (_key: string, fallback?: string) => fallback ?? _key,
      i18n: { language: "ar" },
    }),
  };
});

function TransformedParentHarness() {
  const [open, setOpen] = useState(false);
  return (
    <div data-testid="transformed-parent" style={{ transform: "translateX(24px)" }}>
      <button type="button" data-testid="trigger-btn" onClick={() => setOpen(true)}>
        Open Modal
      </button>
      <Modal
        open={open}
        onClose={() => setOpen(false)}
        title="Security Confirmation"
        footer={
          <button type="button" data-testid="modal-confirm-btn" onClick={() => setOpen(false)}>
            Confirm
          </button>
        }
      >
        <input data-testid="modal-input" type="text" />
      </Modal>
    </div>
  );
}

describe("UX-04: Modal portal, ARIA dialog semantics, and focus management", () => {
  it("portals Modal into document.body outside any transformed parent container", () => {
    render(<TransformedParentHarness />);
    fireEvent.click(screen.getByTestId("trigger-btn"));

    const dialog = screen.getByRole("dialog");
    expect(dialog.getAttribute("aria-modal")).toBe("true");
    const parent = screen.getByTestId("transformed-parent");
    expect(parent.contains(dialog)).toBe(false);
    expect(document.body.contains(dialog)).toBe(true);
  });

  it("moves focus inside dialog on open, traps Tab, closes on Escape, and restores focus to trigger", () => {
    render(<TransformedParentHarness />);
    const trigger = screen.getByTestId("trigger-btn");
    trigger.focus();
    fireEvent.click(trigger);

    const dialog = screen.getByRole("dialog");
    expect(dialog.contains(document.activeElement)).toBe(true);

    // Tab forward from last focusable wraps inside dialog
    const confirmBtn = screen.getByTestId("modal-confirm-btn");
    confirmBtn.focus();
    fireEvent.keyDown(document, { key: "Tab" });
    expect(dialog.contains(document.activeElement)).toBe(true);

    // Escape closes and returns focus
    fireEvent.keyDown(document, { key: "Escape" });
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(document.activeElement).toBe(trigger);
  });

  it("opens ApprovalCard self-confirm and QR modals via portal outside parent card", () => {
    const scadaApproval = {
      id: "pa-scada-1",
      session_id: "s1",
      tool: "scada_control",
      args_hash: "sha256:abc123",
      risk_class: "critical",
      status: "pending",
      expires_at: "2099-01-01T00:00:00Z",
      requested_by_role: "operator",
    };

    const { container } = render(
      <div data-testid="drawer-sim" style={{ transform: "translate3d(0,0,0)" }}>
        <ApprovalCard approval={scadaApproval} />
      </div>,
    );

    fireEvent.click(screen.getByTestId("approve-pa-scada-1"));
    const dialog = screen.getByRole("dialog");
    expect(container.contains(dialog)).toBe(false);
    expect(screen.getByTestId("confirm-execute-btn")).toBeTruthy();

    fireEvent.click(screen.getByTestId("cancel-self-confirm"));
    expect(screen.queryByRole("dialog")).toBeNull();
  });
});
