"""Generate ``ui/src/lib/voiceLexicon.ts`` from ``config/voice_intents_lexicon.json`` (VG-02).

Guarantees a single shared lexicon source between Python (`engine/unified_chat_core.py`)
and TypeScript (`ui/src/lib/voiceLexicon.ts` -> `ui/src/hooks/useVoiceControl.ts`).

Usage:
    python scripts/generate_voice_lexicon.py          # Generate/overwrite TS file
    python scripts/generate_voice_lexicon.py --check  # Fail (exit 1) if out of sync
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LEXICON_JSON = ROOT / "config" / "voice_intents_lexicon.json"
OUT_TS = ROOT / "ui" / "src" / "lib" / "voiceLexicon.ts"


def build_ts_source(data: dict) -> str:
    """Render deterministic TypeScript lexicon module from parsed JSON."""
    ui_commands: list[dict] = []

    for entry in data.get("study_intents", []):
        ui_meta = entry.get("ui_command")
        if not ui_meta:
            continue
        phrases = [p["text"] if isinstance(p, dict) else str(p) for p in entry.get("phrases", [])]
        ui_commands.append(
            {
                "type": ui_meta["type"],
                "commandText": ui_meta["commandText"],
                "description": ui_meta["description"],
                "priority": int(entry.get("priority", 10)),
                "safetyOverride": bool(ui_meta.get("safetyOverride", False)),
                "phrases": phrases,
            }
        )

    for entry in data.get("ui_only_commands", []):
        phrases = [p["text"] if isinstance(p, dict) else str(p) for p in entry.get("phrases", [])]
        ui_commands.append(
            {
                "type": entry["type"],
                "commandText": entry["commandText"],
                "description": entry["description"],
                "priority": int(entry.get("priority", 1)),
                "safetyOverride": bool(entry.get("safetyOverride", False)),
                "phrases": phrases,
            }
        )

    # Sort commands so non-emergency priority comes first, EMERGENCY_STOP strictly last
    ui_commands.sort(key=lambda item: (1 if item["type"] == "EMERGENCY_STOP" else 0, -item["priority"], item["type"]))

    distractors = [str(d) for d in data.get("distractors", [])]
    dialects = [str(d) for d in data.get("dialects_covered", [])]

    commands_json = json.dumps(ui_commands, ensure_ascii=False, indent=2)
    distractors_json = json.dumps(distractors, ensure_ascii=False, indent=2)
    dialects_json = json.dumps(dialects, ensure_ascii=False, indent=2)

    return f"""/* eslint-disable */
// AUTO-GENERATED from config/voice_intents_lexicon.json by scripts/generate_voice_lexicon.py.
// Do NOT hand-edit phrases here — update config/voice_intents_lexicon.json and re-run the generator.

export type GeneratedVoiceCommandType =
  | "LOAD_FLOW"
  | "SHORT_CIRCUIT"
  | "ARC_FLASH"
  | "PROTECTION_COORDINATION"
  | "MOTOR_STARTING"
  | "HARMONIC_ANALYSIS"
  | "TRANSIENT_STABILITY"
  | "EXPORT"
  | "DRAW_SLD"
  | "EMERGENCY_STOP";

export interface GeneratedVoiceCommandSpec {{
  readonly type: GeneratedVoiceCommandType;
  readonly commandText: string;
  readonly description: string;
  readonly priority: number;
  readonly safetyOverride?: boolean;
  readonly phrases: readonly string[];
}}

export const VOICE_LEXICON_VERSION = {json.dumps(str(data.get("version", "2.0.0")))};

export const VOICE_DIALECTS_COVERED: readonly string[] = {dialects_json} as const;

export const GENERATED_VOICE_COMMANDS: readonly GeneratedVoiceCommandSpec[] = {commands_json} as const;

export const VOICE_DISTRACTORS: readonly string[] = {distractors_json} as const;
"""


def main() -> int:
    parser = argparse.ArgumentParser(description="Generate voiceLexicon.ts from JSON lexicon.")
    parser.add_argument("--check", action="store_true", help="Exit non-zero if TS output is stale.")
    args = parser.parse_args()

    data = json.loads(LEXICON_JSON.read_text(encoding="utf-8"))
    rendered = build_ts_source(data)

    if args.check:
        if not OUT_TS.exists():
            print(f"Missing generated file: {OUT_TS}", file=sys.stderr)
            return 1
        existing = OUT_TS.read_text(encoding="utf-8")
        if existing != rendered:
            print(f"Stale generated file: {OUT_TS} (run scripts/generate_voice_lexicon.py)", file=sys.stderr)
            return 1
        print(f"OK: {OUT_TS} matches {LEXICON_JSON}")
        return 0

    OUT_TS.parent.mkdir(parents=True, exist_ok=True)
    OUT_TS.write_text(rendered, encoding="utf-8")
    print(f"Generated {OUT_TS} from {LEXICON_JSON}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
