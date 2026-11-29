import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { describe, expect, it } from "vitest";
import { resolveElectricalVoiceCommand } from "../../hooks/useVoiceControl";

interface GoldUtterance {
  text: string;
  dialect: string;
  expected_intent: string | null;
  expected_ui: string | null;
}

interface GoldSetFixture {
  utterances: GoldUtterance[];
  distractors: GoldUtterance[];
}

const FIXTURE_PATH = resolve(__dirname, "../../../../tests/fixtures/voice_gold_set.json");

describe("VG-05 Offline Voice Gold Set (UI Parser Accuracy & Zero False EMERGENCY_STOP)", () => {
  const fixture = JSON.parse(readFileSync(FIXTURE_PATH, "utf-8")) as GoldSetFixture;
  const uiCases = fixture.utterances.filter((u) => u.expected_ui !== null);
  const allTested = [...uiCases, ...fixture.distractors];

  it("contains >= 90 total utterances and >= 15 negative distractors across 11 dialects", () => {
    expect(fixture.utterances.length).toBeGreaterThanOrEqual(90);
    expect(fixture.distractors.length).toBeGreaterThanOrEqual(15);
    const coveredDialects = new Set(allTested.map((u) => u.dialect));
    expect(coveredDialects.size).toBeGreaterThanOrEqual(11);
  });

  it("achieves >= 95% overall accuracy, >= 90% per dialect, 0 false EMERGENCY_STOP, and <= 2% silent misroutes", () => {
    const byDialect = new Map<string, { hits: number; total: number }>();
    let hits = 0;
    let falseEmergencyStops = 0;
    let silentMisroutes = 0;

    for (const item of allTested) {
      const bucket = byDialect.get(item.dialect) ?? { hits: 0, total: 0 };
      bucket.total += 1;

      const resolved = resolveElectricalVoiceCommand(item.text);
      const actualType = resolved.status === "matched" ? resolved.command.type : null;

      if (actualType === "EMERGENCY_STOP" && item.expected_ui !== "EMERGENCY_STOP") {
        falseEmergencyStops += 1;
      }

      if (actualType === item.expected_ui) {
        hits += 1;
        bucket.hits += 1;
      } else if (resolved.status === "matched") {
        silentMisroutes += 1;
      }

      byDialect.set(item.dialect, bucket);
    }

    const total = allTested.length;
    const accuracy = hits / total;
    const misrouteRate = silentMisroutes / total;

    expect(falseEmergencyStops).toBe(0);
    expect(accuracy).toBeGreaterThanOrEqual(0.95);
    expect(misrouteRate).toBeLessThanOrEqual(0.02);

    for (const [dialect, stats] of byDialect.entries()) {
      expect(stats.hits / stats.total, `Dialect ${dialect}`).toBeGreaterThanOrEqual(0.9);
    }
  });
});
