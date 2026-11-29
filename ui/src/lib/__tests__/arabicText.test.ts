import { describe, expect, it } from "vitest";
import { containsPhrase, isNegatedUtterance, normalizeArabic } from "../arabicText";

const PARITY_CASES: readonly [string, string][] = [
  ["تَدَفُّقُ الحِمْلِ", "تدفق الحمل"],
  ["إيقافُ الطَّوَارِئ", "ايقاف الطوارئ"],
  ["سـريـان الـحـمل", "سريان الحمل"],
  ["قصر الدائرة", "قصر الدائره"],
  ["أحاديُّ الخَطِّ", "احادي الخط"],
  ["إعـداد مـحـرك ١١ ك.ف", "اعداد محرك 11 ك ف"],
  ["فحص جهد باص ٠٤", "فحص جهد باص 04"],
  ["شورت سركت على باص ٣٣، و ١١", "شورت سركت علي باص 33 و 11"],
  ["آلة وَإِلَىٰ أَعْلَى", "اله والي اعلي"],
  ["Run LOAD_FLOW / Fault-Study!", "run load flow fault study"],
  ["arc-flash 495mm — محطة ١", "arc flash 495mm محطه 1"],
  ["لاَ تُوَقِّفُ التَّشْغِيلَ؟", "لا توقف التشغيل"],
  ["تنسيق الوقاية والريليهات", "تنسيق الوقايه والريليهات"],
  ["   شغّل   الـلود   فلو   ", "شغل اللود فلو"],
  ["وميض القوس الكهربائي", "وميض القوس الكهربائي"],
  ["دراسة التوافقيات ٢٠٢٦", "دراسه التوافقيات 2026"],
  ["هَبُوط الجهد بالـ Feeder 2", "هبوط الجهد بال feeder 2"],
  ["تصدير PDF؛ ثم DXF", "تصدير pdf ثم dxf"],
];

describe("arabicText (VG-01 parity with engine/arabic_text.py)", () => {
  it.each(PARITY_CASES)("normalizes %j -> %j", (raw, expected) => {
    expect(normalizeArabic(raw)).toBe(expected);
  });

  it("enforces standalone boundaries and avoids asphalt -> fault bug", () => {
    const norm = normalizeArabic("inspect the asphalt substation yard");
    expect(containsPhrase(norm, "fault")).toBe(false);

    const normAr = normalizeArabic("شغّل اللود فلو والوقايه على الباص");
    expect(containsPhrase(normAr, "اللود فلو")).toBe(true);
    expect(containsPhrase(normAr, "وقايه")).toBe(true);
  });

  it("detects explicit Arabic and English negation cues", () => {
    expect(isNegatedUtterance(normalizeArabic("ما نبي نسوي شورت سيركت"))).toBe(true);
    expect(isNegatedUtterance(normalizeArabic("لا تشغل سريان الحمل الحين"))).toBe(true);
    expect(isNegatedUtterance(normalizeArabic("don't run load flow now"))).toBe(true);
    expect(isNegatedUtterance(normalizeArabic("احسب سريان الحمل للشبكة"))).toBe(false);
  });
});
