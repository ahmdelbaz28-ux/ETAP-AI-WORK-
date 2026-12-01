/**
 * @vitest-environment jsdom
 */
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { NotificationProvider } from "../../context/NotificationContext";
import { toast } from "../../lib/toast";

describe("UX-21: Non-occluding Top-End Toasts, Dismiss Control & Deterministic TTL", () => {
  beforeEach(() => {
    vi.useFakeTimers();
  });

  afterEach(() => {
    cleanup();
    vi.useRealTimers();
    vi.restoreAllMocks();
  });

  it("positions toast container at top-end (never bottom composer area), provides explicit >=44px dismiss button, and auto-dismisses after 5s", () => {
    render(
      <NotificationProvider>
        <div>Workspace Content</div>
      </NotificationProvider>,
    );

    const container = screen.getByTestId("toast-container");
    expect(container.style.position).toBe("fixed");
    expect(container.style.bottom).toBe("");
    expect(container.style.top).toBe("96px");
    expect(container.style.right).toBe("");

    act(() => {
      toast.info("Study queued");
    });

    expect(screen.getByText("Study queued")).toBeTruthy();
    const dismissBtn = screen.getByTestId("toast-dismiss-btn");
    expect(dismissBtn.className).toContain("min-w-[44px]");
    expect(dismissBtn.className).toContain("min-h-[44px]");

    act(() => {
      fireEvent.click(dismissBtn);
      vi.advanceTimersByTime(600);
    });
    expect(screen.queryByText("Study queued")).toBeNull();

    // Auto-dismiss deterministic TTL (5000ms + exit animation)
    act(() => {
      toast.success("Simulation completed");
    });
    expect(screen.getByText("Simulation completed")).toBeTruthy();
    act(() => {
      vi.advanceTimersByTime(5600);
    });
    expect(screen.queryByText("Simulation completed")).toBeNull();
  });
});
