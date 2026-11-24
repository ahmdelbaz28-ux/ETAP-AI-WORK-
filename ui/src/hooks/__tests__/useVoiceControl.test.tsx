/**
 * @vitest-environment jsdom
 */

import { act, renderHook } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import {
  matchElectricalVoiceCommand,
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

  describe("resolveSpeechLocale", () => {
    it("resolves Arabic dialects to ar-EG", () => {
      expect(resolveSpeechLocale("ar")).toBe("ar-EG");
      expect(resolveSpeechLocale("ar-EG")).toBe("ar-EG");
      expect(resolveSpeechLocale("ar-SA")).toBe("ar-EG");
    });

    it("resolves English and other dialects to en-US", () => {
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
});
