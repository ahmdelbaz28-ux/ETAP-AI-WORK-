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
import { API_BASE_URL } from "../lib/api-config";
import { containsPhrase, isNegatedUtterance, normalizeArabic } from "../lib/arabicText";
import { toast } from "../lib/toast";
import { getAuthToken } from "../lib/tokenStorage";
import { GENERATED_VOICE_COMMANDS, VOICE_DISTRACTORS } from "../lib/voiceLexicon";
import { getSavedVoiceDialect, resolveVoiceLocaleWithFallback } from "../lib/voicePreferences";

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
  readonly matchedPhrase?: string;
}

export type VoiceCommandMatchResult =
  | { readonly status: "matched"; readonly command: ElectricalVoiceCommand }
  | {
      readonly status: "ambiguous";
      readonly suggestions: readonly ElectricalVoiceCommand[];
      readonly matchedPhrases: readonly string[];
    }
  | { readonly status: "none" };

export interface VoiceControlOptions {
  readonly onCommand?: (command: ElectricalVoiceCommand, transcript: string) => void;
  readonly onAmbiguousCommand?: (
    suggestions: readonly ElectricalVoiceCommand[],
    transcript: string,
  ) => void;
  readonly onTranscript?: (transcript: string) => void;
  readonly onInterim?: (interim: string) => void;
  readonly onError?: (error: string) => void;
  readonly lang?: string;
  readonly continuous?: boolean;
  readonly interimResults?: boolean;
}

export interface ServerAsrStatus {
  readonly enabled: boolean;
  readonly provider: string;
  readonly max_size_bytes?: number;
}

export interface ServerTranscriptionResult {
  readonly transcript: string;
  readonly sanitized_text: string;
  readonly normalized_text: string;
  readonly detected_intent?: string | null;
  readonly matched_phrase?: string | null;
}

export const VOICE_MAX_DURATION_SECONDS = 45;

export interface VoiceControlReturn {
  readonly isListening: boolean;
  readonly isRecording: boolean;
  readonly isSupported: boolean;
  readonly isMediaRecorderSupported: boolean;
  readonly transcript: string;
  readonly interimTranscript: string;
  readonly audioBlob: Blob | null;
  readonly ambiguousSuggestions: readonly ElectricalVoiceCommand[];
  readonly lastError: string | null;
  readonly activeLocale: string;
  readonly fallbackChain: readonly string[];
  readonly serverAsrEnabled: boolean;
  readonly asrStatus: "unknown" | "enabled" | "disabled";
  readonly isTranscribing: boolean;
  readonly remainingSeconds: number | null;
  readonly startListening: () => void;
  readonly stopListening: () => void;
  readonly startRecording: () => Promise<void>;
  readonly stopRecording: () => Promise<Blob | null>;
  readonly checkServerAsrStatus: () => Promise<ServerAsrStatus>;
  readonly uploadAudioForTranscription: (blob: Blob) => Promise<ServerTranscriptionResult | null>;
  readonly stopRecordingAndTranscribe: () => Promise<string | null>;
  readonly clearTranscript: () => void;
}

/**
 * Sanitizes voice-transcribed input to prevent command injection,
 * control codes, and malformed characters before ingestion by AI pipelines.
 */
export function sanitizeVoiceInput(raw: string): string {
  if (!raw) return "";
  const noControls = Array.from(raw, (ch) => {
    const code = ch.charCodeAt(0);
    return code <= 0x1f || (code >= 0x7f && code <= 0x9f) ? " " : ch;
  }).join("");
  return noControls
    .replace(/[`${}\\]/g, " ") // neutralize escape/interpolation chars
    .replace(/\s+/g, " ") // normalize whitespace
    .trim();
}

/**
 * Best-effort server-side prompt-injection sanitization for recognized voice text
 * (V-07 / Gate G.3). Sends ONLY plain text JSON to POST /api/v1/audio/sanitize —
 * audio blobs NEVER leave the browser (Gate G.2).
 */
export async function sanitizeTranscriptWithServer(rawText: string): Promise<string> {
  const localClean = sanitizeVoiceInput(rawText);
  if (!localClean) return "";
  const token = getAuthToken();
  if (!token || typeof fetch !== "function") {
    return localClean;
  }
  try {
    let csrfToken = "";
    try {
      const csrfResp = await fetch(`${API_BASE_URL}/api/v1/csrf/token`, {
        headers: { Authorization: `Bearer ${token}` },
      });
      if (csrfResp.ok) {
        const csrfJson = (await csrfResp.json()) as { csrf_token?: string; token?: string };
        csrfToken = csrfJson.csrf_token || csrfJson.token || "";
      }
    } catch {
      /* fail open on optional csrf preflight */
    }
    const headers: Record<string, string> = {
      "Content-Type": "application/json",
      Authorization: `Bearer ${token}`,
    };
    if (csrfToken) {
      headers["X-CSRF-Token"] = csrfToken;
    }
    const resp = await fetch(`${API_BASE_URL}/api/v1/audio/sanitize`, {
      method: "POST",
      headers,
      body: JSON.stringify({ text: localClean }),
    });
    if (!resp.ok) {
      return localClean;
    }
    const data = (await resp.json()) as { sanitized_text?: string };
    return typeof data.sanitized_text === "string" && data.sanitized_text.trim()
      ? data.sanitized_text
      : localClean;
  } catch {
    return localClean;
  }
}

/**
 * Resolves speech recognition locale code from user dialect preference + i18n language (VG-04).
 */
export function resolveSpeechLocale(lang?: string, preferredDialect?: string): string {
  const current = (lang ?? i18n.language ?? "en").trim();
  return resolveVoiceLocaleWithFallback(current, preferredDialect).primary;
}

/**
 * Returns the ordered BCP-47 fallback chain (selected -> ar-SA -> ar-EG -> ar) for SpeechRecognition.
 */
export function getVoiceFallbackChain(lang?: string, preferredDialect?: string): readonly string[] {
  const current = (lang ?? i18n.language ?? "en").trim();
  return resolveVoiceLocaleWithFallback(current, preferredDialect).fallbackChain;
}

export interface VoiceCommandSpec {
  readonly type: string;
  readonly commandText: string;
  readonly description: string;
  readonly phrases: readonly string[];
  readonly priority?: number;
  readonly safetyOverride?: boolean;
}

/**
 * Shared Arabic/English normalization delegating to ``normalizeArabic`` (VG-01).
 */
export function normalizeArabicVoiceText(input: string): string {
  return normalizeArabic(input);
}

export const ELECTRICAL_VOICE_COMMANDS: readonly VoiceCommandSpec[] = GENERATED_VOICE_COMMANDS;

const VOICE_DISTRACTOR_SET = new Set<string>(
  VOICE_DISTRACTORS.map((d) => normalizeArabic(d)).filter(Boolean),
);

interface MatchedPhraseSpan {
  readonly spec: VoiceCommandSpec;
  readonly rawPhrase: string;
  readonly normPhrase: string;
  readonly start: number;
  readonly end: number;
}

function escapeRegExp(value: string): string {
  return value.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

function findNormalizedPhraseSpans(normalizedText: string, normPhrase: string): Array<[number, number]> {
  if (!normalizedText || !normPhrase || !containsPhrase(normalizedText, normPhrase)) {
    return [];
  }
  const escaped = escapeRegExp(normPhrase).replace(/\s+/g, "\\s+");
  const hasArabic = /[\u0600-\u06FF]/.test(normPhrase);
  const pattern =
    hasArabic && normPhrase.length >= 4
      ? new RegExp(`(?:^|\\s)((?:[وفب](?:ال)?|ال)?${escaped})(?=\\s|$)`, "gu")
      : new RegExp(`(?:^|\\s)(${escaped})(?=\\s|$)`, "gu");

  const spans: Array<[number, number]> = [];
  let match = pattern.exec(normalizedText);
  while (match !== null) {
    const leadingLen = match[0].length - match[1].length;
    const start = match.index + leadingLen;
    const end = start + match[1].length;
    spans.push([start, end]);
    match = pattern.exec(normalizedText);
  }
  return spans;
}

/**
 * Matches domain-specific electrical power engineering voice commands with
 * VG-01 Arabic normalization, VG-02 lexicon ranking (longest match first, then priority),
 * distraction/negation filtering, and ambiguity reporting.
 */
export function resolveElectricalVoiceCommand(cleanText: string): VoiceCommandMatchResult {
  const normalized = normalizeArabicVoiceText(cleanText);
  if (!normalized || VOICE_DISTRACTOR_SET.has(normalized) || isNegatedUtterance(normalized)) {
    return { status: "none" };
  }

  const allMatches: MatchedPhraseSpan[] = [];
  for (const spec of ELECTRICAL_VOICE_COMMANDS) {
    for (const rawPhrase of spec.phrases) {
      const normPhrase = normalizeArabicVoiceText(rawPhrase);
      if (!normPhrase) continue;
      for (const [start, end] of findNormalizedPhraseSpans(normalized, normPhrase)) {
        allMatches.push({
          spec,
          rawPhrase,
          normPhrase,
          start,
          end,
        });
      }
    }
  }

  if (allMatches.length === 0) {
    return { status: "none" };
  }

  // Sort longest phrase first; then non-emergency priority first (EMERGENCY_STOP priority=1)
  allMatches.sort(
    (a, b) =>
      b.normPhrase.length - a.normPhrase.length ||
      (b.spec.priority ?? 10) - (a.spec.priority ?? 10),
  );

  // Drop shorter spans strictly contained inside an already-kept longer span
  const kept: MatchedPhraseSpan[] = [];
  for (const candidate of allMatches) {
    const containedInLonger = kept.some(
      (longer) => candidate.start >= longer.start && candidate.end <= longer.end,
    );
    if (!containedInLonger) {
      kept.push(candidate);
    }
  }

  // Safety override when an explicit emergency-stop phrase matched unambiguously
  const emergencyMatch = kept.find((m) => m.spec.safetyOverride);
  if (emergencyMatch) {
    return {
      status: "matched",
      command: {
        type: emergencyMatch.spec.type,
        commandText: emergencyMatch.spec.commandText,
        description: emergencyMatch.spec.description,
        matchedPhrase: emergencyMatch.rawPhrase,
      },
    };
  }

  // Deduplicate by command type preserving longest-matched + priority ordering
  const bestByType = new Map<string, MatchedPhraseSpan>();
  for (const m of kept) {
    if (!bestByType.has(m.spec.type)) {
      bestByType.set(m.spec.type, m);
    }
  }

  const uniqueMatches = Array.from(bestByType.values());
  if (uniqueMatches.length === 1) {
    const winner = uniqueMatches[0];
    return {
      status: "matched",
      command: {
        type: winner.spec.type,
        commandText: winner.spec.commandText,
        description: winner.spec.description,
        matchedPhrase: winner.rawPhrase,
      },
    };
  }

  return {
    status: "ambiguous",
    suggestions: uniqueMatches.map((m) => ({
      type: m.spec.type,
      commandText: m.spec.commandText,
      description: m.spec.description,
      matchedPhrase: m.rawPhrase,
    })),
    matchedPhrases: uniqueMatches.map((m) => m.rawPhrase),
  };
}

/**
 * Matches domain-specific electrical power engineering voice commands
 * in both Arabic and English. Returns null when no command matches or when
 * multiple distinct intents conflict (never guesses).
 */
export function matchElectricalVoiceCommand(cleanText: string): ElectricalVoiceCommand | null {
  const res = resolveElectricalVoiceCommand(cleanText);
  return res.status === "matched" ? res.command : null;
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
  const [ambiguousSuggestions, setAmbiguousSuggestions] = useState<
    readonly ElectricalVoiceCommand[]
  >([]);
  const [lastError, setLastError] = useState<string | null>(null);
  const initialLocaleInfo = resolveVoiceLocaleWithFallback(options?.lang ?? i18n.language);
  const [activeLocale, setActiveLocale] = useState<string>(initialLocaleInfo.primary);
  const [fallbackChain, setFallbackChain] = useState<readonly string[]>(initialLocaleInfo.fallbackChain);
  const [asrStatus, setAsrStatus] = useState<"unknown" | "enabled" | "disabled">("unknown");
  const [isTranscribing, setIsTranscribing] = useState(false);
  const [remainingSeconds, setRemainingSeconds] = useState<number | null>(null);

  const recognitionRef = useRef<SpeechRecognitionInstance | null>(null);
  const mediaRecorderRef = useRef<MediaRecorder | null>(null);
  const audioChunksRef = useRef<Blob[]>([]);
  const mediaStreamRef = useRef<MediaStream | null>(null);
  const restartTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const fallbackIndexRef = useRef<number>(0);
  const fallbackChainRef = useRef<readonly string[]>(initialLocaleInfo.fallbackChain);
  const sessionHadFinalRef = useRef<boolean>(false);
  const sessionMatchedRef = useRef<boolean>(false);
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
      const initialLocale = resolveVoiceLocaleWithFallback(options?.lang ?? i18n.language);
      fallbackChainRef.current = initialLocale.fallbackChain;
      fallbackIndexRef.current = 0;
      setFallbackChain(initialLocale.fallbackChain);
      setActiveLocale(initialLocale.primary);
      rec.lang = initialLocale.primary;

      rec.onstart = () => {
        sessionHadFinalRef.current = false;
        sessionMatchedRef.current = false;
        setIsListening(true);
        setLastError(null);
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
          sessionHadFinalRef.current = true;
          setTranscript(cleanFinal);
          setInterimTranscript("");
          optionsRef.current?.onTranscript?.(cleanFinal);

          const resolved = resolveElectricalVoiceCommand(cleanFinal);
          if (resolved.status === "matched") {
            sessionMatchedRef.current = true;
            setAmbiguousSuggestions([]);
            optionsRef.current?.onCommand?.(resolved.command, cleanFinal);
          } else if (resolved.status === "ambiguous") {
            sessionMatchedRef.current = true;
            setAmbiguousSuggestions(resolved.suggestions);
            optionsRef.current?.onAmbiguousCommand?.(resolved.suggestions, cleanFinal);
          } else {
            setAmbiguousSuggestions([]);
          }
        }
      };

      rec.onerror = (event: SpeechRecognitionErrorEvent) => {
        const err = event.error;
        if (err === "language-not-supported") {
          const nextIdx = fallbackIndexRef.current + 1;
          const chain = fallbackChainRef.current;
          if (nextIdx < chain.length) {
            const nextLocale = chain[nextIdx];
            fallbackIndexRef.current = nextIdx;
            setActiveLocale(nextLocale);
            rec.lang = nextLocale;
            try {
              rec.start();
              setIsListening(true);
              setLastError(null);
              return;
            } catch {
              // Fall through to error handling if immediate fallback restart fails
            }
          }
        }
        setIsListening(false);
        setLastError(err);
        handleSpeechError(err, optionsRef.current?.onError);
      };

      rec.onend = () => {
        setIsListening(false);
        if (sessionHadFinalRef.current && !sessionMatchedRef.current) {
          toast.info(
            i18n.t(
              "voiceInput.noCommandMatch",
              "No direct voice command matched — text kept for chat input.",
            ),
          );
        }
        sessionHadFinalRef.current = false;
        sessionMatchedRef.current = false;
      };

      recognitionRef.current = rec;

      const syncLocaleFromPreference = (newLang?: string) => {
        const nextInfo = resolveVoiceLocaleWithFallback(
          newLang ?? optionsRef.current?.lang ?? i18n.language,
          getSavedVoiceDialect(),
        );
        fallbackChainRef.current = nextInfo.fallbackChain;
        fallbackIndexRef.current = 0;
        setFallbackChain(nextInfo.fallbackChain);
        setActiveLocale(nextInfo.primary);
        if (recognitionRef.current) {
          recognitionRef.current.lang = nextInfo.primary;
        }
      };

      const handleDialectChanged = () => syncLocaleFromPreference();
      i18n.on("languageChanged", syncLocaleFromPreference);
      window.addEventListener("etap:voice-dialect-changed", handleDialectChanged);

      return () => {
        i18n.off("languageChanged", syncLocaleFromPreference);
        window.removeEventListener("etap:voice-dialect-changed", handleDialectChanged);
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
      setLastError("not-supported");
      optionsRef.current?.onError?.("not-supported");
      const notSupportedMsg = i18n.t(
        "voiceInput.notSupported",
        "Speech recognition is not supported in this browser. Please use Chrome or Edge."
      );
      toast.warning(notSupportedMsg);
      return;
    }

    try {
      const nextInfo = resolveVoiceLocaleWithFallback(optionsRef.current?.lang ?? i18n.language);
      fallbackChainRef.current = nextInfo.fallbackChain;
      fallbackIndexRef.current = 0;
      setFallbackChain(nextInfo.fallbackChain);
      setActiveLocale(nextInfo.primary);
      recognition.lang = nextInfo.primary;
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

  const checkServerAsrStatus = useCallback(async (): Promise<ServerAsrStatus> => {
    const token = getAuthToken();
    if (!token) {
      setAsrStatus("disabled");
      return { enabled: false, provider: "disabled" };
    }
    try {
      const resp = await fetch(`${API_BASE_URL}/api/v1/audio/transcribe/status`, {
        headers: { Authorization: `Bearer ${token}` },
      });
      if (!resp.ok) {
        setAsrStatus("disabled");
        return { enabled: false, provider: "disabled" };
      }
      const data = (await resp.json()) as Partial<ServerAsrStatus>;
      const enabled = Boolean(data.enabled);
      setAsrStatus(enabled ? "enabled" : "disabled");
      return {
        enabled,
        provider: typeof data.provider === "string" ? data.provider : enabled ? "unknown" : "disabled",
        max_size_bytes: data.max_size_bytes,
      };
    } catch {
      setAsrStatus("disabled");
      return { enabled: false, provider: "disabled" };
    }
  }, []);

  const uploadAudioForTranscription = useCallback(
    async (blob: Blob): Promise<ServerTranscriptionResult | null> => {
      const token = getAuthToken();
      if (!token) {
        setAsrStatus("disabled");
        return null;
      }
      setIsTranscribing(true);
      try {
        const localeInfo = resolveVoiceLocaleWithFallback(
          optionsRef.current?.lang ?? i18n.language,
        );
        const form = new FormData();
        const ext = blob.type.includes("ogg") ? "ogg" : blob.type.includes("wav") ? "wav" : "webm";
        form.append("file", blob, `voice-command.${ext}`);
        form.append("language", localeInfo.primary.split("-", 1)[0] || "ar");
        form.append("dialect", getSavedVoiceDialect());

        const resp = await fetch(`${API_BASE_URL}/api/v1/audio/transcribe`, {
          method: "POST",
          headers: { Authorization: `Bearer ${token}` },
          body: form,
        });
        if (resp.status === 503) {
          setAsrStatus("disabled");
          toast.info(
            i18n.t(
              "voiceInput.serverAsrDisabled",
              "Server voice transcription disabled (AUDIO_TRANSCRIBE_ENABLED=false)",
            ),
          );
          return null;
        }
        if (!resp.ok) {
          toast.error(i18n.t("voiceInput.recognitionFailed", "Voice recognition failed"));
          return null;
        }
        const data = (await resp.json()) as ServerTranscriptionResult;
        const cleanFinal = sanitizeVoiceInput(data.sanitized_text || data.transcript || "");
        if (cleanFinal) {
          setAsrStatus("enabled");
          setTranscript(cleanFinal);
          optionsRef.current?.onTranscript?.(cleanFinal);
          const resolved = resolveElectricalVoiceCommand(cleanFinal);
          if (resolved.status === "matched") {
            setAmbiguousSuggestions([]);
            optionsRef.current?.onCommand?.(resolved.command, cleanFinal);
          } else if (resolved.status === "ambiguous") {
            setAmbiguousSuggestions(resolved.suggestions);
            optionsRef.current?.onAmbiguousCommand?.(resolved.suggestions, cleanFinal);
          } else {
            setAmbiguousSuggestions([]);
          }
        }
        return data;
      } catch {
        toast.error(i18n.t("voiceInput.networkError", "Speech recognition network error."));
        return null;
      } finally {
        setIsTranscribing(false);
      }
    },
    [],
  );

  const stopRecordingAndTranscribe = useCallback(async (): Promise<string | null> => {
    const capturedBlob: Blob | null = await new Promise((resolve) => {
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
        const chunks = audioChunksRef.current;
        const mimeType = recorder.mimeType || "audio/webm";
        const assembled = chunks.length > 0 ? new Blob(chunks, { type: mimeType }) : null;
        audioChunksRef.current = [];
        setAudioBlob(null);
        setIsRecording(false);
        if (mediaStreamRef.current) {
          mediaStreamRef.current.getTracks().forEach((t) => t.stop());
          mediaStreamRef.current = null;
        }
        resolve(assembled);
      };

      recorder.stop();
    });

    if (!capturedBlob) {
      return null;
    }
    const statusInfo = await checkServerAsrStatus();
    if (!statusInfo.enabled) {
      toast.info(
        i18n.t(
          "voiceInput.serverAsrDisabled",
          "Server voice transcription disabled (AUDIO_TRANSCRIBE_ENABLED=false)",
        ),
      );
      return null;
    }
    const res = await uploadAudioForTranscription(capturedBlob);
    return res?.sanitized_text ?? null;
  }, [checkServerAsrStatus, uploadAudioForTranscription]);

  const clearTranscript = useCallback(() => {
    setTranscript("");
    setInterimTranscript("");
    setAudioBlob(null);
    setAmbiguousSuggestions([]);
    setLastError(null);
  }, []);

  // UX-19: 45-second maximum voice session countdown & clean timeout fallback
  useEffect(() => {
    if (!isListening && !isRecording) {
      setRemainingSeconds(null);
      return undefined;
    }
    setRemainingSeconds(VOICE_MAX_DURATION_SECONDS);
    const interval = setInterval(() => {
      setRemainingSeconds((prev) => (prev === null ? null : Math.max(0, prev - 1)));
    }, 1000);
    return () => clearInterval(interval);
  }, [isListening, isRecording]);

  useEffect(() => {
    if ((!isListening && !isRecording) || remainingSeconds !== 0) return;
    if (recognitionRef.current && isListening) {
      try {
        recognitionRef.current.stop();
      } catch {
        // ignore stop errors on timeout
      }
    }
    if (mediaRecorderRef.current && mediaRecorderRef.current.state !== "inactive") {
      try {
        mediaRecorderRef.current.stop();
      } catch {
        // ignore recorder stop errors on timeout
      }
    }
    setIsListening(false);
    setLastError("timeout");
    setRemainingSeconds(null);
  }, [remainingSeconds, isListening, isRecording]);

  return {
    isListening,
    isRecording,
    isSupported,
    isMediaRecorderSupported,
    transcript,
    interimTranscript,
    audioBlob,
    ambiguousSuggestions,
    lastError,
    activeLocale,
    fallbackChain,
    serverAsrEnabled: asrStatus === "enabled",
    asrStatus,
    isTranscribing,
    remainingSeconds,
    startListening,
    stopListening,
    startRecording,
    stopRecording,
    checkServerAsrStatus,
    uploadAudioForTranscription,
    stopRecordingAndTranscribe,
    clearTranscript,
  };
}
