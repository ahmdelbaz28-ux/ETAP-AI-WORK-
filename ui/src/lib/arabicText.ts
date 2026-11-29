/**
 * Deterministic Arabic and bilingual voice/text normalization utilities (VG-01).
 *
 * Parity contract with ``engine/arabic_text.py``.
 * Zero external runtime dependencies; safe Unicode boundary matching.
 */

const DIACRITICS_AND_TATWEEL_RE = /[\u0610-\u061A\u064B-\u065F\u0670\u06D6-\u06ED\u0640]/g;
const ALEF_VARIANTS_RE = /[أإآٱ]/g;
const EASTERN_DIGITS_RE = /[\u0660-\u0669\u06F0-\u06F9]/g;
const NON_TOKEN_CHARS_RE = /[^\p{L}\p{N}]+/gu;
const MULTI_SPACE_RE = /\s+/g;
const ARABIC_CHAR_RE = /[\u0600-\u06FF]/;

const NEGATION_PATTERNS: readonly RegExp[] = [
  /(?:^|\s)(?:don t|dont|do not|never|avoid|skip)(?=\s|$)/,
  /(?:^|\s)(?:لا تسوي|لا تشغل|لا تعمل|لا تفعل|لا تبدا|لا تحسب|ما نبي|ما ابي|ما ابغي|ما يحتاج|مش عايز|مش عاوز|مو الحين)(?=\s|$)/,
];

function escapeRegExp(value: string): string {
  return value.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

function foldArabicDigits(value: string): string {
  return value.replace(EASTERN_DIGITS_RE, (ch) => {
    const code = ch.charCodeAt(0);
    if (code >= 0x0660 && code <= 0x0669) {
      return String(code - 0x0660);
    }
    return String(code - 0x06f0);
  });
}

/**
 * Normalize Arabic and English text deterministically for voice/command matching.
 * Mirrors ``normalize_arabic`` in ``engine/arabic_text.py``.
 */
export function normalizeArabic(text: string): string {
  if (!text) return "";
  let s = text.normalize("NFKC");
  s = foldArabicDigits(s);
  s = s.replace(DIACRITICS_AND_TATWEEL_RE, "");
  s = s.replace(ALEF_VARIANTS_RE, "ا");
  s = s.replace(/ى/g, "ي").replace(/ة/g, "ه");
  s = s.toLowerCase();
  s = s.replace(/_/g, " ");
  s = s.replace(NON_TOKEN_CHARS_RE, " ");
  return s.replace(MULTI_SPACE_RE, " ").trim();
}

/**
 * Return true if `phrase` appears on standalone word boundaries in `normalizedText`.
 * Prevents inside-word false matches (e.g. `fault` inside `asphalt`).
 */
export function containsPhrase(normalizedText: string, phrase: string): boolean {
  const normPhrase = normalizeArabic(phrase);
  if (!normalizedText || !normPhrase) return false;

  const escaped = escapeRegExp(normPhrase).replace(/\s+/g, "\\s+");
  const exactRe = new RegExp(`(?:^|\\s)${escaped}(?=\\s|$)`);
  if (exactRe.test(normalizedText)) {
    return true;
  }

  if (ARABIC_CHAR_RE.test(normPhrase) && normPhrase.length >= 4) {
    const procliticRe = new RegExp(`(?:^|\\s)(?:[وفب](?:ال)?|ال)${escaped}(?=\\s|$)`);
    if (procliticRe.test(normalizedText)) {
      return true;
    }
  }

  return false;
}

/**
 * Return true when the normalized utterance contains an explicit negation cue.
 */
export function isNegatedUtterance(normalizedText: string): boolean {
  if (!normalizedText) return false;
  return NEGATION_PATTERNS.some((pat) => pat.test(normalizedText));
}
