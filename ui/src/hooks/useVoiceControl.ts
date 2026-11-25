/**
 * useVoiceControl.ts - Bilingual Voice Recognition & Speech Control Hook for AhmedETAP.
 *
 * Provides production-grade speech-to-text recognition with:
 * - Dynamic i18n locale binding ('ar-EG' for Arabic, 'en-US' for English)
 * - Domain-specific electrical engineering command matching (Load Flow, Short Circuit, Arc Flash, Coordination, Motor Start, SLD Draw, Emergency Stop)
 * - Accessible toast notifications on permission denial and network issues
 * - Cross-browser fallback detection and standard MediaRecorder API support
 * - Input text sanitization against injection attacks
 * - 100% responsive and accessible for desktop and mobile clients
 */

import { useCallback, useEffect, useRef, useState } from "react";
import i18n from "../i18n";
import { toast } from "../lib/toast";

// Web Speech API interfaces
export interface SpeechRecognitionAlternative {
  readonly transcript: string;
  readonly confidence: number;
}

export interface SpeechRecognitionResult {
  readonly 0: SpeechRecognitionAlternative;
  readonly length: number;
  readonly isFinal?: boolean;
  item?(index: number): SpeechRecognitionAlternative;
}

export interface SpeechRecognitionResultList {
  readonly [index: number]: SpeechRecognitionResult;
  readonly length: number;
  item?(index: number): SpeechRecognitionResult;
}

export interface SpeechRecognitionEvent {
  readonly resultIndex?: number;
  readonly results: SpeechRecognitionResultList;
}

export interface SpeechRecognitionErrorEvent {
  readonly error: string;
  readonly message?: string;
}

export interface SpeechRecognitionInstance extends EventTarget {
  continuous: boolean;
  interimResults: boolean;
  lang: string;
  onresult: ((event: SpeechRecognitionEvent) => void) | null;
  onerror: ((event: SpeechRecognitionErrorEvent) => void) | null;
  onend: (() => void) | null;
  onstart: (() => void) | null;
  start(): void;
  stop(): void;
  abort(): void;
}

export type SpeechRecognitionConstructor = new () => SpeechRecognitionInstance;

export interface ElectricalVoiceCommand {
  readonly type: string;
  readonly commandText: string;
  readonly description: string;
}

export interface VoiceControlOptions {
  readonly onCommand?: (command: ElectricalVoiceCommand, transcript: string) => void;
  readonly onTranscript?: (transcript: string) => void;
  readonly onInterim?: (interim: string) => void;
  readonly onError?: (error: string) => void;
  readonly lang?: string;
  readonly continuous?: boolean;
  readonly interimResults?: boolean;
}

export interface VoiceControlReturn {
  readonly isListening: boolean;
  readonly isRecording: boolean;
  readonly isSupported: boolean;
  readonly isMediaRecorderSupported: boolean;
  readonly transcript: string;
  readonly interimTranscript: string;
  readonly audioBlob: Blob | null;
  readonly startListening: () => void;
  readonly stopListening: () => void;
  readonly startRecording: () => Promise<void>;
  readonly stopRecording: () => Promise<Blob | null>;
  readonly clearTranscript: () => void;
}

/**
 * Sanitizes voice-transcribed input to prevent command injection,
 * control codes, and malformed characters before ingestion by AI pipelines.
 */
export function sanitizeVoiceInput(raw: string): string {
  if (!raw) return "";
  return raw
    .replace(/[\u0000-\u001F\u007F-\u009F]/g, " ") // strip control characters with whitespace boundary
    .replace(/[`${}\\]/g, " ") // neutralize escape/interpolation chars
    .replace(/\s+/g, " ") // normalize whitespace
    .trim();
}

/**
 * Resolves standard speech recognition locale code based on i18n language.
 */
export function resolveSpeechLocale(lang?: string): string {
  const current = (lang || i18n.language || "en").toLowerCase();
  return current.startsWith("ar") ? "ar-EG" : "en-US";
}

/**
 * Matches domain-specific electrical power engineering voice commands
 * in both Arabic and English.
 */
export function matchElectricalVoiceCommand(cleanText: string): ElectricalVoiceCommand | null {
  const lower = cleanText.toLowerCase();

  // Load Flow (IEEE 3002.7)
  if (
    lower.includes("load flow") ||
    lower.includes("سريان الحمل") ||
    lower.includes("تدفق الحمل") ||
    lower.includes("احسب سريان") ||
    lower.includes("تحليل سريان")
  ) {
    return {
      type: "LOAD_FLOW",
      commandText: "/flow",
      description: "Run Newton-Raphson Load Flow (IEEE 3002.7)",
    };
  }

  // Short Circuit (IEC 60909)
  if (
    lower.includes("short circuit") ||
    lower.includes("fault") ||
    lower.includes("تيار القصر") ||
    lower.includes("قصر الدائرة") ||
    lower.includes("احسب القصر") ||
    lower.includes("حساب القصر") ||
    lower.includes("عطل")
  ) {
    return {
      type: "SHORT_CIRCUIT",
      commandText: "/fault",
      description: "Calculate short-circuit fault currents (IEC 60909)",
    };
  }

  // Arc Flash (IEEE 1584)
  if (
    lower.includes("arc flash") ||
    lower.includes("arc-flash") ||
    lower.includes("وميض القوس") ||
    lower.includes("قوس كهربائي") ||
    lower.includes("حساب وميض")
  ) {
    return {
      type: "ARC_FLASH",
      commandText: "/arc-flash",
      description: "Run IEEE 1584 Arc Flash Incident Energy & PPE assessment",
    };
  }

  // Relay / Protection Coordination (IEC 60255)
  if (
    lower.includes("coordination") ||
    lower.includes("protection") ||
    lower.includes("relay") ||
    lower.includes("تنسيق الوقاية") ||
    lower.includes("أجهزة الوقاية") ||
    lower.includes("منحنى التنسيق") ||
    lower.includes("ريليه")
  ) {
    return {
      type: "PROTECTION_COORDINATION",
      commandText: "/coordination",
      description: "Verify relay time-current curve coordination (IEC 60255)",
    };
  }

  // Motor Starting (IEEE 399)
  if (
    lower.includes("motor start") ||
    lower.includes("motor-start") ||
    lower.includes("بدء المحرك") ||
    lower.includes("إقلاع المحرك") ||
    lower.includes("محرك")
  ) {
    return {
      type: "MOTOR_STARTING",
      commandText: "/motor-start",
      description: "Simulate dynamic motor starting & voltage dip (IEEE 399)",
    };
  }

  // Export / Reports
  if (
    lower.includes("export report") ||
    lower.includes("تصدير التقرير") ||
    lower.includes("تقرير بي دي اف") ||
    lower.includes("export pdf")
  ) {
    return {
      type: "EXPORT",
      commandText: "/export pdf",
      description: "Export calculation reports in PDF, Excel, CSV, or JSON",
    };
  }

  // Draw SLD / CAD
  if (
    lower.includes("draw sld") ||
    lower.includes("single line") ||
    lower.includes("مخطط أحادي") ||
    lower.includes("رسم شبكة") ||
    lower.includes("لوحة أوتوكاد")
  ) {
    return {
      type: "DRAW_SLD",
      commandText: "/export dxf",
      description: "Generate Single-Line Diagram DXF export",
    };
  }

  // Emergency Stop
  if (
    lower.includes("emergency stop") ||
    lower.includes("stop all") ||
    lower.includes("halt") ||
    lower.includes("إيقاف الطوارئ") ||
    lower.includes("طوارئ") ||
    lower.includes("وقف فوري")
  ) {
    return {
      type: "EMERGENCY_STOP",
      commandText: "EMERGENCY_STOP",
      description: "Trigger system-wide emergency stop safeguard",
    };
  }

  return null;
}

function handleSpeechError(err: string, onError?: (error: string) => void) {
  onError?.(err);

  if (
    err === "not-allowed" ||
    err === "permission-denied" ||
    err === "service-not-allowed"
  ) {
    const msg = i18n.t(
      "voiceInput.microphoneDenied",
      "Microphone access denied. Please allow microphone access to use voice typing."
    );
    toast.error(msg);
  } else if (err === "network") {
    const msg = i18n.t(
      "voiceInput.networkError",
      "Speech recognition network error. Please check your connection."
    );
    toast.error(msg);
  } else if (err !== "no-speech" && err !== "aborted") {
    const msg = i18n.t(
      "voiceInput.recognitionFailed",
      "Voice recognition failed"
    );
    toast.error(`${msg}: ${err}`);
  }
}

export function useVoiceControl(options?: VoiceControlOptions): VoiceControlReturn {
  const [isListening, setIsListening] = useState(false);
  const [isRecording, setIsRecording] = useState(false);
  const [transcript, setTranscript] = useState("");
  const [interimTranscript, setInterimTranscript] = useState("");
  const [audioBlob, setAudioBlob] = useState<Blob | null>(null);

  const recognitionRef = useRef<SpeechRecognitionInstance | null>(null);
  const mediaRecorderRef = useRef<MediaRecorder | null>(null);
  const audioChunksRef = useRef<Blob[]>([]);
  const mediaStreamRef = useRef<MediaStream | null>(null);
  const restartTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const optionsRef = useRef<VoiceControlOptions | undefined>(options);

  useEffect(() => {
    optionsRef.current = options;
  });

  const isSupported =
    typeof window !== "undefined" &&
    Boolean(
      (
        window as unknown as {
          SpeechRecognition?: SpeechRecognitionConstructor;
          webkitSpeechRecognition?: SpeechRecognitionConstructor;
        }
      ).SpeechRecognition ||
        (
          window as unknown as {
            webkitSpeechRecognition?: SpeechRecognitionConstructor;
          }
        ).webkitSpeechRecognition
    );

  const isMediaRecorderSupported =
    typeof window !== "undefined" &&
    typeof navigator !== "undefined" &&
    navigator.mediaDevices !== undefined &&
    typeof navigator.mediaDevices.getUserMedia === "function" &&
    typeof window.MediaRecorder !== "undefined";

  // Initialize SpeechRecognition
  useEffect(() => {
    if (typeof window === "undefined") return undefined;

    const SpeechRecognitionCtor =
      (
        window as unknown as {
          SpeechRecognition?: SpeechRecognitionConstructor;
        }
      ).SpeechRecognition ||
      (
        window as unknown as {
          webkitSpeechRecognition?: SpeechRecognitionConstructor;
        }
      ).webkitSpeechRecognition;

    if (!SpeechRecognitionCtor) {
      return undefined;
    }

    const rec = new SpeechRecognitionCtor();
      rec.continuous = options?.continuous ?? false;
      rec.interimResults = options?.interimResults ?? true;
      rec.lang = resolveSpeechLocale(options?.lang);

      rec.onstart = () => {
        setIsListening(true);
      };

      rec.onresult = (event: SpeechRecognitionEvent) => {
        let finalTranscript = "";
        let currentInterim = "";

        const results = event.results;
        const startIndex = event.resultIndex ?? 0;

        for (let i = startIndex; i < results.length; i++) {
          const result = results[i];
          const text = result[0]?.transcript || "";
          if (result.isFinal || !rec.interimResults) {
            finalTranscript += text;
          } else {
            currentInterim += text;
          }
        }

        if (currentInterim) {
          const cleanInterim = sanitizeVoiceInput(currentInterim);
          setInterimTranscript(cleanInterim);
          optionsRef.current?.onInterim?.(cleanInterim);
        }

        if (finalTranscript) {
          const cleanFinal = sanitizeVoiceInput(finalTranscript);
          setTranscript(cleanFinal);
          setInterimTranscript("");
          optionsRef.current?.onTranscript?.(cleanFinal);

          const matchedCmd = matchElectricalVoiceCommand(cleanFinal);
          if (matchedCmd) {
            optionsRef.current?.onCommand?.(matchedCmd, cleanFinal);
          }
        }
      };

      rec.onerror = (event: SpeechRecognitionErrorEvent) => {
        const err = event.error;
        setIsListening(false);
        handleSpeechError(err, optionsRef.current?.onError);
      };

      rec.onend = () => {
        setIsListening(false);
      };

      recognitionRef.current = rec;

      const handleLanguageChanged = (newLang: string) => {
        if (recognitionRef.current) {
          recognitionRef.current.lang = resolveSpeechLocale(newLang);
        }
      };

      i18n.on("languageChanged", handleLanguageChanged);

      return () => {
        i18n.off("languageChanged", handleLanguageChanged);
        if (restartTimerRef.current) {
          clearTimeout(restartTimerRef.current);
          restartTimerRef.current = null;
        }
        try {
          rec.abort();
        } catch {
          // Ignore abort errors during cleanup
        }
      };
  }, [options?.continuous, options?.interimResults, options?.lang]);

  // Clean up media recorder, audio chunks, and media stream tracks on unmount
  useEffect(() => {
    return () => {
      if (mediaRecorderRef.current && mediaRecorderRef.current.state !== "inactive") {
        try {
          mediaRecorderRef.current.stop();
        } catch {
          // Ignore stop errors during cleanup
        }
      }
      mediaRecorderRef.current = null;
      audioChunksRef.current = [];
      if (mediaStreamRef.current) {
        mediaStreamRef.current.getTracks().forEach((track) => track.stop());
        mediaStreamRef.current = null;
      }
    };
  }, []);

  const startListening = useCallback(() => {
    const recognition = recognitionRef.current;
    if (!recognition) {
      const notSupportedMsg = i18n.t(
        "voiceInput.notSupported",
        "Speech recognition is not supported in this browser. Please use Chrome or Edge."
      );
      toast.warning(notSupportedMsg);
      return;
    }

    try {
      recognition.lang = resolveSpeechLocale(optionsRef.current?.lang);
      recognition.start();
      setIsListening(true);
    } catch {
      try {
        recognition.stop();
        if (restartTimerRef.current) {
          clearTimeout(restartTimerRef.current);
        }
        restartTimerRef.current = setTimeout(() => {
          restartTimerRef.current = null;
          try {
            recognition.start();
            setIsListening(true);
          } catch {
            // Ignore re-start failure
          }
        }, 100);
      } catch {
        // Ignore reset error
      }
    }
  }, []);

  const stopListening = useCallback(() => {
    if (restartTimerRef.current) {
      clearTimeout(restartTimerRef.current);
      restartTimerRef.current = null;
    }
    const recognition = recognitionRef.current;
    if (recognition) {
      try {
        recognition.stop();
      } catch {
        // Ignore stop error
      }
    }
    setIsListening(false);
  }, []);

  const startRecording = useCallback(async () => {
    if (!isMediaRecorderSupported) {
      toast.warning(
        i18n.t("voiceInput.notSupported", "Media recording is not supported in this browser.")
      );
      return;
    }

    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      mediaStreamRef.current = stream;
      audioChunksRef.current = [];

      const recorder = new MediaRecorder(stream);
      recorder.ondataavailable = (e) => {
        if (e.data.size > 0) {
          audioChunksRef.current.push(e.data);
        }
      };

      recorder.onstop = () => {
        // Gate G.2: Audio stays strictly local — stop all mic tracks and discard Blob immediately.
        audioChunksRef.current = [];
        setAudioBlob(null);
        setIsRecording(false);
        if (mediaStreamRef.current) {
          mediaStreamRef.current.getTracks().forEach((t) => t.stop());
          mediaStreamRef.current = null;
        }
      };

      recorder.start();
      mediaRecorderRef.current = recorder;
      setIsRecording(true);
    } catch {
      toast.error(
        i18n.t("voiceInput.microphoneDenied", "Microphone access denied.")
      );
      setIsRecording(false);
    }
  }, [isMediaRecorderSupported]);

  const stopRecording = useCallback(async (): Promise<Blob | null> => {
    return new Promise((resolve) => {
      const recorder = mediaRecorderRef.current;
      if (!recorder || recorder.state === "inactive") {
        audioChunksRef.current = [];
        setAudioBlob(null);
        setIsRecording(false);
        if (mediaStreamRef.current) {
          mediaStreamRef.current.getTracks().forEach((t) => t.stop());
          mediaStreamRef.current = null;
        }
        resolve(null);
        return;
      }

      recorder.onstop = () => {
        // Gate G.2: Stop all MediaStream tracks and discard local Blob; zero audio leaves browser.
        audioChunksRef.current = [];
        setAudioBlob(null);
        setIsRecording(false);

        if (mediaStreamRef.current) {
          mediaStreamRef.current.getTracks().forEach((t) => t.stop());
          mediaStreamRef.current = null;
        }

        resolve(null);
      };

      recorder.stop();
    });
  }, []);

  const clearTranscript = useCallback(() => {
    setTranscript("");
    setInterimTranscript("");
    setAudioBlob(null);
  }, []);

  return {
    isListening,
    isRecording,
    isSupported,
    isMediaRecorderSupported,
    transcript,
    interimTranscript,
    audioBlob,
    startListening,
    stopListening,
    startRecording,
    stopRecording,
    clearTranscript,
  };
}
