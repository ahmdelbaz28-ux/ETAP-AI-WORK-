/**
 * @vitest-environment jsdom
 */

import { act, cleanup, fireEvent, render, renderHook, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { EmergencyStopButton } from "../../components/chat/EmergencyStopButton";
import { useChatStore, _resetWsStateForTesting } from "../../store/chatStore";
import {
  ELECTRICAL_VOICE_COMMANDS,
  matchElectricalVoiceCommand,
  normalizeArabicVoiceText,
  resolveElectricalVoiceCommand,
  resolveSpeechLocale,
  sanitizeVoiceInput,
  useVoiceControl,
} from "../useVoiceControl";

describe("useVoiceControl - Unit Tests", () => {
  describe("sanitizeVoiceInput", () => {
    it("handles empty or null string gracefully", () => {
      expect(sanitizeVoiceInput("")).toBe("");
      expect(sanitizeVoiceInput(null as unknown as string)).toBe("");
    });

    it("strips non-printable control characters", () => {
      const input = "load\u0000flow\u001Fanalysis\u007Ftest";
      expect(sanitizeVoiceInput(input)).toBe("load flow analysis test");
    });

    it("neutralizes code and template injection characters", () => {
      const input = "test `rm -rf /` and ${dangerous_var} \\escape";
      expect(sanitizeVoiceInput(input)).toBe("test rm -rf / and dangerous_var escape");
    });

    it("normalizes multiple whitespace and trims output", () => {
      const input = "   calculate    load   flow   now   ";
      expect(sanitizeVoiceInput(input)).toBe("calculate load flow now");
    });
  });

  describe("resolveSpeechLocale (VG-04 dynamic dialect + fallback chain)", () => {
    it("respects explicit Gulf/Arabic BCP-47 locales instead of hardcoding ar-EG", () => {
      localStorage.removeItem("etap_voice_dialect");
      expect(resolveSpeechLocale("ar-SA")).toBe("ar-SA");
      expect(resolveSpeechLocale("ar-AE")).toBe("ar-AE");
      expect(resolveSpeechLocale("ar-KW")).toBe("ar-KW");
      expect(resolveSpeechLocale("ar-EG")).toBe("ar-EG");
      expect(resolveSpeechLocale("ar")).toBe("ar-SA");
    });

    it("resolves English and other non-Arabic dialects to en-US", () => {
      localStorage.removeItem("etap_voice_dialect");
      expect(resolveSpeechLocale("en")).toBe("en-US");
      expect(resolveSpeechLocale("en-US")).toBe("en-US");
      expect(resolveSpeechLocale("en-GB")).toBe("en-US");
      expect(resolveSpeechLocale("fr")).toBe("en-US");
    });
  });

  describe("matchElectricalVoiceCommand", () => {
    it("matches Load Flow commands in English and Arabic", () => {
      const en = matchElectricalVoiceCommand("please run load flow on feeder 1");
      expect(en).not.toBeNull();
      expect(en?.type).toBe("LOAD_FLOW");
      expect(en?.commandText).toBe("/flow");

      const ar = matchElectricalVoiceCommand("احسب سريان الحمل للشبكة");
      expect(ar).not.toBeNull();
      expect(ar?.type).toBe("LOAD_FLOW");
      expect(ar?.commandText).toBe("/flow");
    });

    it("matches Short Circuit commands in English and Arabic", () => {
      const en = matchElectricalVoiceCommand("calculate short circuit at bus 2");
      expect(en).not.toBeNull();
      expect(en?.type).toBe("SHORT_CIRCUIT");
      expect(en?.commandText).toBe("/fault");

      const ar = matchElectricalVoiceCommand("احسب تيار القصر ثلاثي الأوجه");
      expect(ar).not.toBeNull();
      expect(ar?.type).toBe("SHORT_CIRCUIT");
      expect(ar?.commandText).toBe("/fault");
    });

    it("matches Arc Flash commands", () => {
      const en = matchElectricalVoiceCommand("perform arc flash assessment");
      expect(en?.type).toBe("ARC_FLASH");
      expect(en?.commandText).toBe("/arc-flash");

      const ar = matchElectricalVoiceCommand("حساب وميض القوس للوحة الرئيسية");
      expect(ar?.type).toBe("ARC_FLASH");
      expect(ar?.commandText).toBe("/arc-flash");
    });

    it("matches Protection Coordination commands", () => {
      const en = matchElectricalVoiceCommand("verify protection coordination curve");
      expect(en?.type).toBe("PROTECTION_COORDINATION");
      expect(en?.commandText).toBe("/coordination");

      const ar = matchElectricalVoiceCommand("تنسيق أجهزة الوقاية والريليهات");
      expect(ar?.type).toBe("PROTECTION_COORDINATION");
      expect(ar?.commandText).toBe("/coordination");
    });

    it("matches Motor Starting commands", () => {
      const en = matchElectricalVoiceCommand("simulate dynamic motor start for M1");
      expect(en?.type).toBe("MOTOR_STARTING");
      expect(en?.commandText).toBe("/motor-start");

      const ar = matchElectricalVoiceCommand("بدء المحرك الكبير وفحص هبوط الجهد");
      expect(ar?.type).toBe("MOTOR_STARTING");
      expect(ar?.commandText).toBe("/motor-start");
    });

    it("matches Single Line Diagram / Drawing commands", () => {
      const en = matchElectricalVoiceCommand("draw sld for current substation");
      expect(en?.type).toBe("DRAW_SLD");
      expect(en?.commandText).toBe("/export dxf");

      const ar = matchElectricalVoiceCommand("ارسم مخطط أحادي الخط للشبكة");
      expect(ar?.type).toBe("DRAW_SLD");
      expect(ar?.commandText).toBe("/export dxf");
    });

    it("matches Emergency Stop commands", () => {
      const en = matchElectricalVoiceCommand("emergency stop now");
      expect(en?.type).toBe("EMERGENCY_STOP");
      expect(en?.commandText).toBe("EMERGENCY_STOP");

      const ar = matchElectricalVoiceCommand("إيقاف الطوارئ فورا");
      expect(ar?.type).toBe("EMERGENCY_STOP");
      expect(ar?.commandText).toBe("EMERGENCY_STOP");
    });

    it("returns null for non-command conversational text", () => {
      expect(matchElectricalVoiceCommand("hello how are you today")).toBeNull();
      expect(matchElectricalVoiceCommand("صباح الخير يا مهندس")).toBeNull();
    });
  });

  describe("V-05 Declarative parser, Arabic normalization & ambiguity handling", () => {
    it("declares all 8 canonical voice command categories", () => {
      expect(ELECTRICAL_VOICE_COMMANDS.length).toBeGreaterThanOrEqual(8);
    });

    it("normalizes tashkeel, tatweel, hamza-alef, and teh marbuta", () => {
      expect(normalizeArabicVoiceText("تَدَفُّقُ الحِمْلِ")).toBe("تدفق الحمل");
      expect(normalizeArabicVoiceText("إيقافُ الطَّوَارِئ")).toBe("ايقاف الطوارئ");
      expect(normalizeArabicVoiceText("سـريـان الـحـمل")).toBe("سريان الحمل");
      expect(normalizeArabicVoiceText("قصر الدائرة")).toBe("قصر الدائره");
    });

    it.each([
      ["تَدَفُّقُ الحِمْلِ على المغذي", "LOAD_FLOW", "/flow"],
      ["سـريـان الحمل للشبكة", "LOAD_FLOW", "/flow"],
      ["run power flow case B", "LOAD_FLOW", "/flow"],
      ["قصر الدائره الثلاثي", "SHORT_CIRCUIT", "/fault"],
      ["حساب fault current عند المحطة", "SHORT_CIRCUIT", "/fault"],
      ["حساب وميض القوس الكهربائي", "ARC_FLASH", "/arc-flash"],
      ["اجهزة الوقاية وتنسيق الريليه", "PROTECTION_COORDINATION", "/coordination"],
      ["اقلاع المحرك الرئيسي", "MOTOR_STARTING", "/motor-start"],
      ["simulate motor starting transient", "MOTOR_STARTING", "/motor-start"],
      ["تصدير التقرير بصيغة pdf", "EXPORT", "/export pdf"],
      ["export pdf study summary", "EXPORT", "/export pdf"],
      ["مخطط احادي للمحطة", "DRAW_SLD", "/export dxf"],
      ["لوحة اوتوكاد جديدة", "DRAW_SLD", "/export dxf"],
      ["ايقاف الطوارئ فورا", "EMERGENCY_STOP", "EMERGENCY_STOP"],
      ["halt everything right now", "EMERGENCY_STOP", "EMERGENCY_STOP"],
    ])("matches normalized Arabic/English utterance %j → %s", (utterance, expectedType, expectedCmd) => {
      const resolved = resolveElectricalVoiceCommand(utterance);
      expect(resolved.status).toBe("matched");
      if (resolved.status === "matched") {
        expect(resolved.command.type).toBe(expectedType);
        expect(resolved.command.commandText).toBe(expectedCmd);
      }
      expect(matchElectricalVoiceCommand(utterance)?.type).toBe(expectedType);
    });

    it("avoids false substring triggers inside unrelated words like asphalt", () => {
      expect(resolveElectricalVoiceCommand("inspect the asphalt substation yard").status).toBe("none");
      expect(matchElectricalVoiceCommand("inspect the asphalt substation yard")).toBeNull();
    });

    it("returns ambiguous with ordered suggestions and does not guess on multi-intent utterances", () => {
      const pairs = [
        "run load flow and short circuit together",
        "سريان الحمل وتيار القصر",
        "arc flash and export pdf",
        "draw sld then motor start check",
        "حساب القصر في المحرك",
      ];
      for (const text of pairs) {
        const res = resolveElectricalVoiceCommand(text);
        expect(res.status).toBe("ambiguous");
        if (res.status === "ambiguous") {
          expect(res.suggestions.length).toBeGreaterThanOrEqual(2);
          // Longest matched phrase appears first
          expect((res.suggestions[0].matchedPhrase ?? "").length).toBeGreaterThanOrEqual(
            (res.suggestions[1].matchedPhrase ?? "").length,
          );
        }
        // matchElectricalVoiceCommand must return null rather than silently picking one
        expect(matchElectricalVoiceCommand(text)).toBeNull();
      }
    });

    it("prioritizes EMERGENCY_STOP over any concurrent non-emergency phrase", () => {
      const res = resolveElectricalVoiceCommand("emergency stop load flow study");
      expect(res.status).toBe("matched");
      if (res.status === "matched") {
        expect(res.command.type).toBe("EMERGENCY_STOP");
      }
    });

    it("invokes onAmbiguousCommand instead of onCommand when transcript contains conflicting commands", () => {
      let localInstance: {
        onresult: ((e: unknown) => void) | null;
      } | null = null;
      class AmbiguousSpeechRecognition {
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
          localInstance = this;
        }
      }
      (window as unknown as { SpeechRecognition: unknown }).SpeechRecognition = AmbiguousSpeechRecognition;

      const onCommand = vi.fn();
      const onAmbiguousCommand = vi.fn();
      const { result } = renderHook(() =>
        useVoiceControl({ onCommand, onAmbiguousCommand }),
      );

      act(() => {
        localInstance?.onresult?.({
          resultIndex: 0,
          results: {
            length: 1,
            0: { isFinal: true, length: 1, 0: { transcript: "load flow and short circuit", confidence: 0.9 } },
          },
        });
      });

      expect(onCommand).not.toHaveBeenCalled();
      expect(onAmbiguousCommand).toHaveBeenCalledTimes(1);
      expect(result.current.ambiguousSuggestions.map((s) => s.type)).toEqual(
        expect.arrayContaining(["LOAD_FLOW", "SHORT_CIRCUIT"]),
      );
    });
  });

  describe("useVoiceControl hook lifecycle with mock SpeechRecognition", () => {
    let mockStart: ReturnType<typeof vi.fn>;
    let mockStop: ReturnType<typeof vi.fn>;
    let mockAbort: ReturnType<typeof vi.fn>;
    let instance: {
      continuous: boolean;
      interimResults: boolean;
      lang: string;
      onresult: ((e: unknown) => void) | null;
      onerror: ((e: unknown) => void) | null;
      onend: (() => void) | null;
      onstart: (() => void) | null;
      start: ReturnType<typeof vi.fn>;
      stop: ReturnType<typeof vi.fn>;
      abort: ReturnType<typeof vi.fn>;
    };

    beforeEach(() => {
      mockStart = vi.fn();
      mockStop = vi.fn();
      mockAbort = vi.fn();

      class MockSpeechRecognition {
        continuous = false;
        interimResults = true;
        lang = "en-US";
        onresult = null;
        onerror = null;
        onend = null;
        onstart = null;
        start = mockStart;
        stop = mockStop;
        abort = mockAbort;
        constructor() {
          // eslint-disable-next-line @typescript-eslint/no-this-alias
          instance = this;
        }
      }

      (window as unknown as { SpeechRecognition: unknown }).SpeechRecognition = MockSpeechRecognition;
    });

    it("initializes as supported when SpeechRecognition is present", () => {
      const { result } = renderHook(() => useVoiceControl());
      expect(result.current.isSupported).toBe(true);
      expect(result.current.isListening).toBe(false);
    });

    it("calls start and stop on the speech recognition instance", () => {
      const { result } = renderHook(() => useVoiceControl());

      act(() => {
        result.current.startListening();
      });

      expect(mockStart).toHaveBeenCalledTimes(1);

      act(() => {
        result.current.stopListening();
      });

      expect(mockStop).toHaveBeenCalledTimes(1);
    });

    it("triggers onTranscript and onCommand callbacks on speech event", () => {
      const onTranscript = vi.fn();
      const onCommand = vi.fn();

      renderHook(() =>
        useVoiceControl({
          onTranscript,
          onCommand,
        })
      );

      act(() => {
        instance.onresult?.({
          resultIndex: 0,
          results: [
            {
              0: { transcript: "احسب سريان الحمل", confidence: 0.98 },
              length: 1,
              isFinal: true,
            },
          ],
        });
      });

      expect(onTranscript).toHaveBeenCalledWith("احسب سريان الحمل");
      expect(onCommand).toHaveBeenCalledWith(
        expect.objectContaining({ type: "LOAD_FLOW", commandText: "/flow" }),
        "احسب سريان الحمل"
      );
    });

    it("clears transcript when clearTranscript is called", () => {
      const { result } = renderHook(() => useVoiceControl());

      act(() => {
        instance.onresult?.({
          resultIndex: 0,
          results: [
            {
              0: { transcript: "test transcript", confidence: 0.95 },
              length: 1,
              isFinal: true,
            },
          ],
        });
      });

      expect(result.current.transcript).toBe("test transcript");

      act(() => {
        result.current.clearTranscript();
      });

      expect(result.current.transcript).toBe("");
    });
  });

  describe("Gate G.2: Local-only MediaRecorder & zero network audio egress", () => {
    it("stops all tracks, discards Blob, and makes ZERO fetch/XHR/WebSocket calls during full recording lifecycle", async () => {
      const stopTrackMock = vi.fn();
      const fakeStream = {
        getTracks: () => [{ stop: stopTrackMock }],
      } as unknown as MediaStream;

      const getUserMediaMock = vi.fn().mockResolvedValue(fakeStream);
      Object.defineProperty(navigator, "mediaDevices", {
        configurable: true,
        value: { getUserMedia: getUserMediaMock },
      });

      class MockMediaRecorder {
        state = "inactive";
        mimeType = "audio/webm";
        ondataavailable: ((e: { data: Blob }) => void) | null = null;
        onstop: (() => void) | null = null;
        start = vi.fn(() => {
          this.state = "recording";
        });
        stop = vi.fn(() => {
          this.state = "inactive";
          this.ondataavailable?.({ data: new Blob(["audio-sample"], { type: "audio/webm" }) });
          this.onstop?.();
        });
      }
      (window as unknown as { MediaRecorder: unknown }).MediaRecorder = MockMediaRecorder;

      const fetchSpy = vi.spyOn(globalThis, "fetch");
      const xhrSpy = vi.fn();
      const wsSpy = vi.fn();
      const origXhr = window.XMLHttpRequest;
      const origWs = window.WebSocket;
      (window as unknown as { XMLHttpRequest: unknown }).XMLHttpRequest = xhrSpy;
      (window as unknown as { WebSocket: unknown }).WebSocket = wsSpy;

      try {
        const { result } = renderHook(() => useVoiceControl());
        expect(result.current.isMediaRecorderSupported).toBe(true);

        await act(async () => {
          await result.current.startRecording();
        });
        expect(result.current.isRecording).toBe(true);

        let stoppedResult: Blob | null = new Blob();
        await act(async () => {
          stoppedResult = await result.current.stopRecording();
        });

        expect(stoppedResult).toBeNull();
        expect(result.current.audioBlob).toBeNull();
        expect(result.current.isRecording).toBe(false);
        expect(stopTrackMock).toHaveBeenCalledTimes(1);
        expect(fetchSpy).not.toHaveBeenCalled();
        expect(xhrSpy).not.toHaveBeenCalled();
        expect(wsSpy).not.toHaveBeenCalled();
      } finally {
        fetchSpy.mockRestore();
        (window as unknown as { XMLHttpRequest: unknown }).XMLHttpRequest = origXhr;
        (window as unknown as { WebSocket: unknown }).WebSocket = origWs;
      }
    });
  });

  describe("Gate G.7: Resource cleanup on unmount", () => {
    it("aborts SpeechRecognition and stops active MediaStream tracks on unmount", async () => {
      const abortFn = vi.fn();
      const stopTrackMock = vi.fn();

      class UnmountMockSpeechRecognition {
        continuous = false;
        interimResults = true;
        lang = "en-US";
        onresult = null;
        onerror = null;
        onend = null;
        onstart = null;
        start = vi.fn();
        stop = vi.fn();
        abort = abortFn;
      }
      (window as unknown as { SpeechRecognition: unknown }).SpeechRecognition = UnmountMockSpeechRecognition;

      const fakeStream = { getTracks: () => [{ stop: stopTrackMock }] } as unknown as MediaStream;
      Object.defineProperty(navigator, "mediaDevices", {
        configurable: true,
        value: { getUserMedia: vi.fn().mockResolvedValue(fakeStream) },
      });
      class UnmountMockMediaRecorder {
        state = "inactive";
        mimeType = "audio/webm";
        ondataavailable = null;
        onstop = null;
        start = vi.fn(() => {
          this.state = "recording";
        });
        stop = vi.fn(() => {
          this.state = "inactive";
        });
      }
      (window as unknown as { MediaRecorder: unknown }).MediaRecorder = UnmountMockMediaRecorder;

      const { result, unmount } = renderHook(() => useVoiceControl());
      await act(async () => {
        await result.current.startRecording();
      });

      unmount();

      expect(abortFn).toHaveBeenCalledTimes(1);
      expect(stopTrackMock).toHaveBeenCalledTimes(1);
    });
  });

  describe("Gate G.5 (F13): Unified Emergency Stop parity (Button vs Voice)", () => {
    afterEach(() => {
      cleanup();
    });

    it("button click and EMERGENCY_STOP voice command invoke the same store activateEmergencyStop and yield identical final state", async () => {
      const fetchMock = vi.fn().mockResolvedValue({
        ok: true,
        status: 200,
        json: async () => ({ active: true, success: true }),
      });
      const origFetch = globalThis.fetch;
      globalThis.fetch = fetchMock as unknown as typeof fetch;

      if (!window.matchMedia) {
        window.matchMedia = vi.fn().mockImplementation((q: string) => ({
          matches: false,
          media: q,
          onchange: null,
          addListener: vi.fn(),
          removeListener: vi.fn(),
          addEventListener: vi.fn(),
          removeEventListener: vi.fn(),
          dispatchEvent: vi.fn(),
        }));
      }

      const resetState = () => {
        _resetWsStateForTesting();
        useChatStore.setState({
          streamStatus: "streaming",
          activity: [],
          results: [],
          selectedResultId: null,
          emergencyStop: { active: false, activating: false, lastResult: null, error: null },
          autoApprove: { enabled: false, loading: false, error: null },
          approvals: [],
          lastSeq: 0,
          wsStatus: "disconnected",
        });
      };

      try {
        // Path 1: UI EmergencyStopButton click
        resetState();
        const activateSpy1 = vi.spyOn(useChatStore.getState(), "activateEmergencyStop");
        render(<EmergencyStopButton />);
        fireEvent.click(screen.getByTestId("emergency-stop-button"));
        await waitFor(() => expect(useChatStore.getState().emergencyStop.active).toBe(true));
        expect(activateSpy1).toHaveBeenCalledTimes(1);
        const buttonFinalState = {
          active: useChatStore.getState().emergencyStop.active,
          lastResult: useChatStore.getState().emergencyStop.lastResult,
          streamStatus: useChatStore.getState().streamStatus,
        };
        activateSpy1.mockRestore();
        cleanup();

        // Path 2: Voice EMERGENCY_STOP command via useVoiceControl -> same store action
        resetState();
        let recInstance: { onresult: ((e: unknown) => void) | null } = { onresult: null };
        const captureRecInstance = (instance: { onresult: ((e: unknown) => void) | null }) => {
          recInstance = instance;
        };
        class VoiceStopSpeechRec {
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
            captureRecInstance(this);
          }
        }
        (window as unknown as { SpeechRecognition: unknown }).SpeechRecognition = VoiceStopSpeechRec;

        const activateSpy2 = vi.spyOn(useChatStore.getState(), "activateEmergencyStop");
        renderHook(() =>
          useVoiceControl({
            onCommand: (cmd) => {
              if (cmd.type === "EMERGENCY_STOP") {
                void useChatStore.getState().activateEmergencyStop("Voice emergency stop");
              }
            },
          })
        );

        act(() => {
          recInstance.onresult?.({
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

        await waitFor(() => expect(useChatStore.getState().emergencyStop.active).toBe(true));
        expect(activateSpy2).toHaveBeenCalledWith("Voice emergency stop");
        const voiceFinalState = {
          active: useChatStore.getState().emergencyStop.active,
          lastResult: useChatStore.getState().emergencyStop.lastResult,
          streamStatus: useChatStore.getState().streamStatus,
        };
        expect(voiceFinalState).toEqual(buttonFinalState);
        activateSpy2.mockRestore();
      } finally {
        globalThis.fetch = origFetch;
      }
    });
  });
});
