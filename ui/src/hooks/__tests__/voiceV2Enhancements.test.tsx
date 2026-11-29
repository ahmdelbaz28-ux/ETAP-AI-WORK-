import { act, cleanup, fireEvent, render, renderHook, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { MessageInput } from "../../components/chat/MessageInput";
import { VoiceDialectSettingsCard } from "../../components/settings/VoiceDialectSettingsCard";
import { removeAuthToken, setAuthToken } from "../../lib/tokenStorage";
import {
  VOICE_DIALECT_STORAGE_KEY,
  getSavedVoiceDialect,
  setSavedVoiceDialect,
  shouldBypassEmergencyConfirm,
} from "../../lib/voicePreferences";
import {
  getVoiceFallbackChain,
  resolveElectricalVoiceCommand,
  useVoiceControl,
} from "../useVoiceControl";

describe("Directive v2.0 Stage 1 — VG-02, VG-04, V-05-2, V-07 Integration Tests", () => {
  afterEach(() => {
    cleanup();
    removeAuthToken();
    localStorage.removeItem(VOICE_DIALECT_STORAGE_KEY);
    vi.restoreAllMocks();
  });

  it("VG-02: resolves 30+ Gulf Arabic, MSA, Arabizi, and distractor cases accurately", () => {
    const positives: readonly [string, string][] = [
      ["شغل اللود فلو", "LOAD_FLOW"],
      ["ابغى سريان الحمل", "LOAD_FLOW"],
      ["سولنا تحليل الحمل", "LOAD_FLOW"],
      ["شوف لنا الاحمال", "LOAD_FLOW"],
      ["جيك على اللود فلو", "LOAD_FLOW"],
      ["اعمل لود فلو", "LOAD_FLOW"],
      ["سو شورت سركت", "SHORT_CIRCUIT"],
      ["فحص تيار العطل", "SHORT_CIRCUIT"],
      ["شيك تيار القصر", "SHORT_CIRCUIT"],
      ["تحديد سعه القواطع", "SHORT_CIRCUIT"],
      ["سو ارك فلاش", "ARC_FLASH"],
      ["احسب الارك فلاش", "ARC_FLASH"],
      ["مسافة الامان للقوس", "ARC_FLASH"],
      ["سوي تتابع الحماية", "PROTECTION_COORDINATION"],
      ["تناسق القواطع", "PROTECTION_COORDINATION"],
      ["كوردينيشن الحماية", "PROTECTION_COORDINATION"],
      ["بداية تشغيل المحرك", "MOTOR_STARTING"],
      ["سوي اختبار اقلاع الموتور", "MOTOR_STARTING"],
      ["فحص الهارمونيك", "HARMONIC_ANALYSIS"],
      ["استقرار المولدات", "TRANSIENT_STABILITY"],
      ["ارسم السنجل لاين", "DRAW_SLD"],
      ["صدر التقرير", "EXPORT"],
    ];

    for (const [text, expectedType] of positives) {
      const res = resolveElectricalVoiceCommand(text);
      expect(res.status, `Utterance: ${text}`).toBe("matched");
      if (res.status === "matched") {
        expect(res.command.type).toBe(expectedType);
      }
    }

    const distractors = [
      "وقف التحميل لحظه",
      "وقف التحميل مؤقتا",
      "لا تشغل سريان الحمل الحين",
      "ما نبي نسوي شورت سيركت",
      "مش عاوز اعمل حساب القصر دلوقتي",
      "do not trigger emergency shutdown",
      "كيف حالة الطقس في دبي الان",
      "صباح الخير يا مهندس",
    ];
    for (const bad of distractors) {
      expect(resolveElectricalVoiceCommand(bad).status, `Distractor: ${bad}`).toBe("none");
    }
  });

  it("VG-04: VoiceDialectSettingsCard persists dialect selection & computes fallback chain", () => {
    render(<VoiceDialectSettingsCard />);
    const select = screen.getByTestId("voice-dialect-select") as HTMLSelectElement;
    expect(select.value).toBe("auto");

    fireEvent.change(select, { target: { value: "ar-KW" } });
    expect(getSavedVoiceDialect()).toBe("ar-KW");
    expect(getVoiceFallbackChain("ar")).toEqual(["ar-KW", "ar-SA", "ar-EG", "ar"]);
  });

  it("VG-04: falls back across selected -> ar-SA -> ar-EG -> ar on language-not-supported error", () => {
    setSavedVoiceDialect("ar-KW");
    let recInstance: {
      lang: string;
      start: ReturnType<typeof vi.fn>;
      onerror: ((e: { error: string }) => void) | null;
      onend: (() => void) | null;
    } | null = null;

    class FallbackSpeechRec {
      continuous = false;
      interimResults = true;
      lang = "";
      onresult = null;
      onerror = null;
      onend = null;
      onstart = null;
      start = vi.fn();
      stop = vi.fn();
      abort = vi.fn();
      constructor() {
        // eslint-disable-next-line @typescript-eslint/no-this-alias
        recInstance = this;
      }
    }
    (window as unknown as { SpeechRecognition: unknown }).SpeechRecognition = FallbackSpeechRec;

    const { result } = renderHook(() => useVoiceControl({ lang: "ar" }));
    expect(result.current.activeLocale).toBe("ar-KW");

    act(() => {
      recInstance?.onerror?.({ error: "language-not-supported" });
    });
    expect(result.current.activeLocale).toBe("ar-SA");

    act(() => {
      recInstance?.onerror?.({ error: "language-not-supported" });
    });
    expect(result.current.activeLocale).toBe("ar-EG");
  });

  it("V-05-2: MessageInput requires confirmation dialog before EMERGENCY_STOP unless repeated <= 10s", () => {
    expect(shouldBypassEmergencyConfirm(null, 5000, "طوارئ")).toBe(false);
    expect(shouldBypassEmergencyConfirm(5000, 12000, "طوارئ")).toBe(true);
    expect(shouldBypassEmergencyConfirm(5000, 18000, "طوارئ")).toBe(false);
    expect(shouldBypassEmergencyConfirm(null, 5000, "طوارئ طوارئ")).toBe(true);

    let recInstance: { onresult: ((e: unknown) => void) | null } | null = null;
    class ConfirmSpeechRec {
      continuous = false;
      interimResults = true;
      lang = "en-US";
      onresult = null;
      onerror = null;
      onend = null;
      onstart = null;
      start = vi.fn();
      stop = vi.fn();
      abort = vi.fn();
      constructor() {
        // eslint-disable-next-line @typescript-eslint/no-this-alias
        recInstance = this;
      }
    }
    (window as unknown as { SpeechRecognition: unknown }).SpeechRecognition = ConfirmSpeechRec;

    render(<MessageInput />);

    act(() => {
      recInstance?.onresult?.({
        resultIndex: 0,
        results: [
          {
            0: { transcript: "إيقاف الطوارئ فورا", confidence: 0.99 },
            length: 1,
            isFinal: true,
          },
        ],
      });
    });

    const dialog = screen.getByTestId("voice-emergency-confirm-dialog");
    expect(dialog).toBeTruthy();

    fireEvent.click(screen.getByTestId("cancel-voice-emergency-stop"));
    expect(screen.queryByTestId("voice-emergency-confirm-dialog")).toBeNull();
  });

  it("V-07 / DEP-5: stopRecordingAndTranscribe honors disabled 503 state and uploads cleanly when enabled", async () => {
    setAuthToken("jwt-vg03-token");
    const stopTrackMock = vi.fn();
    Object.defineProperty(navigator, "mediaDevices", {
      configurable: true,
      value: {
        getUserMedia: vi.fn().mockResolvedValue({
          getTracks: () => [{ stop: stopTrackMock }],
        }),
      },
    });

    class MockRecorder {
      state = "inactive";
      mimeType = "audio/webm";
      ondataavailable: ((e: { data: Blob }) => void) | null = null;
      onstop: (() => void) | null = null;
      start = vi.fn(() => {
        this.state = "recording";
      });
      stop = vi.fn(() => {
        this.state = "inactive";
        this.ondataavailable?.({ data: new Blob(["voice-bytes"], { type: "audio/webm" }) });
        this.onstop?.();
      });
    }
    (window as unknown as { MediaRecorder: unknown }).MediaRecorder = MockRecorder;

    const onCommand = vi.fn();
    const fetchMock = vi
      .spyOn(globalThis, "fetch")
      .mockResolvedValueOnce(
        new Response(JSON.stringify({ enabled: false, provider: "disabled" }), { status: 200 }),
      )
      .mockResolvedValueOnce(
        new Response(JSON.stringify({ enabled: true, provider: "selfhosted" }), { status: 200 }),
      )
      .mockResolvedValueOnce(
        new Response(
          JSON.stringify({
            success: true,
            enabled: true,
            provider: "selfhosted",
            transcript: "شغل اللود فلو",
            sanitized_text: "شغل اللود فلو",
            normalized_text: "شغل اللود فلو",
            detected_intent: "load_flow",
          }),
          { status: 200 },
        ),
      );

    const { result } = renderHook(() => useVoiceControl({ onCommand }));

    await act(async () => {
      await result.current.startRecording();
    });
    let textDisabled: string | null = "unexpected";
    await act(async () => {
      textDisabled = await result.current.stopRecordingAndTranscribe();
    });
    expect(textDisabled).toBeNull();
    expect(result.current.asrStatus).toBe("disabled");
    expect(onCommand).not.toHaveBeenCalled();

    await act(async () => {
      await result.current.startRecording();
    });
    let textEnabled: string | null = null;
    await act(async () => {
      textEnabled = await result.current.stopRecordingAndTranscribe();
    });
    expect(textEnabled).toBe("شغل اللود فلو");
    expect(result.current.asrStatus).toBe("enabled");
    expect(onCommand).toHaveBeenCalledWith(
      expect.objectContaining({ type: "LOAD_FLOW", commandText: "/flow" }),
      "شغل اللود فلو",
    );
    expect(stopTrackMock).toHaveBeenCalledTimes(2);
    expect(fetchMock).toHaveBeenCalledTimes(3);
  });
});
