"""Offline voice gold-set regression gate for backend intent routing (VG-05)."""

from __future__ import annotations

import json
from collections import defaultdict
from pathlib import Path

from engine.unified_chat_core import parse_chat_study_intent

GOLD_SET_PATH = Path(__file__).resolve().parent.parent / "fixtures" / "voice_gold_set.json"


def test_voice_gold_set_backend_accuracy_and_distractor_safety() -> None:
    payload = json.loads(GOLD_SET_PATH.read_text(encoding="utf-8"))
    utterances = payload["utterances"]
    distractors = payload["distractors"]

    assert len(utterances) >= 90
    assert len(distractors) >= 15

    dialect_totals: dict[str, int] = defaultdict(int)
    dialect_hits: dict[str, int] = defaultdict(int)
    backend_cases = [u for u in utterances if u["expected_intent"] is not None]

    total = 0
    hits = 0
    silent_misroutes = 0

    for item in backend_cases:
        total += 1
        dialect = item["dialect"]
        dialect_totals[dialect] += 1
        res = parse_chat_study_intent(item["text"])
        actual = res.study_type if res else None
        if actual == item["expected_intent"]:
            hits += 1
            dialect_hits[dialect] += 1
        else:
            silent_misroutes += 1

    # Distractors + UI-only emergency phrases MUST NOT misroute into backend studies
    for item in distractors:
        total += 1
        dialect = item["dialect"]
        dialect_totals[dialect] += 1
        res = parse_chat_study_intent(item["text"])
        if res is None:
            hits += 1
            dialect_hits[dialect] += 1
        else:
            silent_misroutes += 1

    overall_accuracy = hits / total
    misroute_rate = silent_misroutes / total

    assert overall_accuracy >= 0.95, f"Gold set accuracy {overall_accuracy:.3f} < 0.95"
    assert misroute_rate <= 0.02, f"Silent misroute rate {misroute_rate:.3f} > 0.02"

    for dialect, d_total in dialect_totals.items():
        d_acc = dialect_hits[dialect] / d_total
        assert d_acc >= 0.90, f"Dialect {dialect} accuracy {d_acc:.3f} < 0.90 ({dialect_hits[dialect]}/{d_total})"
