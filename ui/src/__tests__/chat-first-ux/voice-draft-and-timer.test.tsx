/**
 * @vitest-environment jsdom
 */
import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { I18nextProvider } from "react-i18next";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { MessageInput } from "../../components/chat/MessageInput";
import i18n from "../../i18n";
import { _resetWsStateForTesting } from "../../store/chatStore";

class MockSpeechRecognition {
  continuous = false;
  interimResults = true;
  lang = "ar-SA";
  onresult: ((event: { resultIndex?: number; results: ArrayLike<{ isFinal?: boolean; 0: { transcript: string; confidence: number }; length: number }> }) => void) | null = null;
  onerror: ((event: { error: string }) => void) | null = null;
  onend: (() => void) | null = null;
  onstart: (() => void) | null = null;
  start = vi.fn(() => {
    MockSpeechRecognition.latestInstance = this;
    this.onstart?.();
  });
  stop = vi.fn(() => {
    this.onend?.();
  });
  abort = vi.fn();

  static latestInstance: MockSpeechRecognition | null = null;
}

describe("UX-19: Voice 45s countdown timer, dialect indicator, draft confirmation & fallback", () => {
  beforeEach(async () => {
    vi.useFakeTimers();
    _resetWsStateForTesting();
    await i18n.changeLanguage("ar");
    MockSpeechRecognition.latestInstance = null;
    (window as unknown as { SpeechRecognition: unknown }).SpeechRecognition = MockSpeechRecognition;
  });

  afterEach(() => {
    cleanup();
    vi.useRealTimers();
    delete (window as unknown as { SpeechRecognition?: unknown }).SpeechRecognition;
    vi.restoreAllMocks();
  });

  it("shows 45s countdown timer during listening, auto-stops on timeout, and surfaces voice draft preview with Send / Type instead", async () => {
    const onSend = vi.fn().mockResolvedValue(true);

    render(
      <I18nextProvider i18n={i18n}>
        <MessageInput onSend={onSend} />
      </I18nextProvider>,
    );

    const micBtn = screen.getByTestId("voice-input-btn");
    act(() => {
      fireEvent.click(micBtn);
    });

    // Active dialect badge & 45s countdown timer visible
    expect(screen.getByTestId("voice-listening-indicator")).toBeTruthy();
    expect(screen.getByTestId("voice-active-dialect").textContent).toMatch(/ar-/i);
    expect(screen.getByTestId("voice-countdown-timer").textContent).toBe("00:45");

    // Advance 5 seconds -> 00:40
    act(() => {
      vi.advanceTimersByTime(5000);
    });
    expect(screen.getByTestId("voice-countdown-timer").textContent).toBe("00:40");

    // Simulate recognized final result -> surfaces voice draft preview with explicit Send & Type instead
    act(() => {
      MockSpeechRecognition.latestInstance?.onresult?.({
        resultIndex: 0,
        results: [
          {
            isFinal: true,
            length: 1,
            0: { transcript: "احسب سريان الحمل", confidence: 0.95 },
          },
        ],
      });
    });

    const draftPreview = screen.getByTestId("voice-draft-preview");
    expect(draftPreview).toBeTruthy();
    expect(draftPreview.textContent).toContain("احسب سريان الحمل");
    const sendBtn = screen.getByTestId("voice-draft-send-btn");
    const editBtn = screen.getByTestId("voice-draft-edit-btn");
    expect(sendBtn).toBeTruthy();
    expect(editBtn).toBeTruthy();

    // Clicking "Type instead" clears the voice draft overlay and keeps editable draft in textarea
    act(() => {
      fireEvent.click(editBtn);
    });
    expect(screen.queryByTestId("voice-draft-preview")).toBeNull();
    const textarea = screen.getByRole("textbox") as HTMLTextAreaElement;
    expect(textarea.value).toContain("/flow");

    // Restart mic and verify 45s timeout stops safely and shows Type instead fallback
    act(() => {
      fireEvent.click(micBtn);
    });
    act(() => {
      vi.advanceTimersByTime(45_000);
    });
    expect(screen.queryByTestId("voice-listening-indicator")).toBeNull();
    expect(screen.getByTestId("voice-fallback-banner")).toBeTruthy();
    expect(screen.getByTestId("voice-type-instead-btn")).toBeTruthy();
  }, 20_000);
});
