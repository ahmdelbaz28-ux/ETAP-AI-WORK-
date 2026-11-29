export type VoiceDialectPreference =
  | "auto"
  | "ar-SA"
  | "ar-AE"
  | "ar-KW"
  | "ar-BH"
  | "ar-QA"
  | "ar-OM"
  | "ar-EG"
  | "en-US";

export const VOICE_DIALECT_STORAGE_KEY = "etap_voice_dialect";
export const EMERGENCY_DOUBLE_REPEAT_WINDOW_MS = 10_000;

export interface VoiceDialectOption {
  readonly value: VoiceDialectPreference;
  readonly labelEn: string;
  readonly labelAr: string;
}

export const SUPPORTED_VOICE_DIALECTS: readonly VoiceDialectOption[] = [
  { value: "auto", labelEn: "Auto (match UI / browser locale)", labelAr: "تلقائي (حسب لغة الواجهة والمتصفح)" },
  { value: "ar-SA", labelEn: "Arabic — Saudi Arabia (ar-SA)", labelAr: "العربية — السعودية (ar-SA)" },
  { value: "ar-AE", labelEn: "Arabic — UAE (ar-AE)", labelAr: "العربية — الإمارات (ar-AE)" },
  { value: "ar-KW", labelEn: "Arabic — Kuwait (ar-KW)", labelAr: "العربية — الكويت (ar-KW)" },
  { value: "ar-BH", labelEn: "Arabic — Bahrain (ar-BH)", labelAr: "العربية — البحرين (ar-BH)" },
  { value: "ar-QA", labelEn: "Arabic — Qatar (ar-QA)", labelAr: "العربية — قطر (ar-QA)" },
  { value: "ar-OM", labelEn: "Arabic — Oman (ar-OM)", labelAr: "العربية — عُمان (ar-OM)" },
  { value: "ar-EG", labelEn: "Arabic — Egypt (ar-EG)", labelAr: "العربية — مصر (ar-EG)" },
  { value: "en-US", labelEn: "English — US (en-US)", labelAr: "الإنجليزية — الولايات المتحدة (en-US)" },
] as const;

const VALID_DIALECT_SET = new Set<string>(SUPPORTED_VOICE_DIALECTS.map((d) => d.value));

export function getSavedVoiceDialect(): VoiceDialectPreference {
  try {
    if (typeof window !== "undefined" && window.localStorage) {
      const saved = window.localStorage.getItem(VOICE_DIALECT_STORAGE_KEY);
      if (saved && VALID_DIALECT_SET.has(saved)) {
        return saved as VoiceDialectPreference;
      }
    }
  } catch {
    // Ignore storage read errors in restricted sandboxes
  }
  return "auto";
}

export function setSavedVoiceDialect(value: VoiceDialectPreference): void {
  const safeValue: VoiceDialectPreference = VALID_DIALECT_SET.has(value) ? value : "auto";
  try {
    if (typeof window !== "undefined" && window.localStorage) {
      window.localStorage.setItem(VOICE_DIALECT_STORAGE_KEY, safeValue);
      window.dispatchEvent(new CustomEvent("etap:voice-dialect-changed", { detail: safeValue }));
    }
  } catch {
    // Ignore storage write errors
  }
}

function dedupeLocaleChain(locales: readonly string[]): readonly string[] {
  const seen = new Set<string>();
  const out: string[] = [];
  for (const loc of locales) {
    if (loc && !seen.has(loc)) {
      seen.add(loc);
      out.push(loc);
    }
  }
  return out;
}

export interface ResolvedVoiceLocale {
  readonly primary: string;
  readonly fallbackChain: readonly string[];
}

/**
 * Resolve primary speech recognition BCP-47 locale and fallback chain (VG-04).
 * Removes any hardcoded `ar-EG` lock while preserving explicit regional fallbacks:
 * selected -> ar-SA -> ar-EG -> ar.
 */
export function resolveVoiceLocaleWithFallback(
  uiLanguage?: string,
  preferredDialect?: VoiceDialectPreference | string,
): ResolvedVoiceLocale {
  const pref = preferredDialect && VALID_DIALECT_SET.has(preferredDialect)
    ? (preferredDialect as VoiceDialectPreference)
    : getSavedVoiceDialect();

  if (pref !== "auto") {
    const fallbackChain = pref.startsWith("ar")
      ? dedupeLocaleChain([pref, "ar-SA", "ar-EG", "ar"])
      : dedupeLocaleChain([pref, "en-US", "en"]);
    return { primary: pref, fallbackChain };
  }

  const rawLang = (uiLanguage ?? "").trim();
  const lower = rawLang.toLowerCase();

  if (lower.startsWith("ar")) {
    // Preserve explicit BCP-47 Arabic subtag (e.g. ar-SA, ar-AE, ar-EG)
    if (rawLang.includes("-")) {
      const normalizedTag = `ar-${rawLang.split("-", 2)[1].toUpperCase()}`;
      return {
        primary: normalizedTag,
        fallbackChain: dedupeLocaleChain([normalizedTag, "ar-SA", "ar-EG", "ar"]),
      };
    }

    const navLang =
      typeof navigator !== "undefined" && typeof navigator.language === "string"
        ? navigator.language
        : "";
    if (navLang.toLowerCase().startsWith("ar-")) {
      const normalizedNav = `ar-${navLang.split("-", 2)[1].toUpperCase()}`;
      return {
        primary: normalizedNav,
        fallbackChain: dedupeLocaleChain([normalizedNav, "ar-SA", "ar-EG", "ar"]),
      };
    }

    return {
      primary: "ar-SA",
      fallbackChain: ["ar-SA", "ar-EG", "ar"],
    };
  }

  return {
    primary: "en-US",
    fallbackChain: ["en-US", "en"],
  };
}

/**
 * Check whether an EMERGENCY_STOP confirmation dialog can be bypassed (V-05-2):
 * Allowed ONLY if triggered twice within <= 10 seconds OR explicit immediate double repeat.
 */
export function shouldBypassEmergencyConfirm(
  previousTriggerTimestampMs: number | null,
  nowMs: number,
  transcript?: string,
): boolean {
  if (
    previousTriggerTimestampMs !== null &&
    nowMs >= previousTriggerTimestampMs &&
    nowMs - previousTriggerTimestampMs <= EMERGENCY_DOUBLE_REPEAT_WINDOW_MS
  ) {
    return true;
  }

  const text = (transcript ?? "").trim().toLowerCase();
  if (!text) return false;
  return (
    /(emergency stop).*?(emergency stop)/i.test(text) ||
    /(طوارئ).*?(طوارئ)/.test(text) ||
    /(stop all).*?(stop all)/i.test(text)
  );
}
