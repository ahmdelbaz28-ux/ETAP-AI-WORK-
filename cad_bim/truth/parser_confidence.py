"""cad_bim/truth/parser_confidence.py — Parser Confidence Gate for DXF/PDF Importers."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum


class ParserConfidence(str, Enum):
    REJECT = "REJECT"
    CAUTION = "CAUTION"
    HIGH_CONFIDENCE = "HIGH_CONFIDENCE"


@dataclass(frozen=True)
class ParserConfidenceResult:
    level: ParserConfidence
    score: float
    reasons: tuple[str, ...]


def assess_parser_confidence(
    *,
    recognized_entities: int,
    total_entities: int,
    missing_required_fields: int = 0,
) -> ParserConfidenceResult:
    if total_entities <= 0 or recognized_entities <= 0:
        return ParserConfidenceResult(
            level=ParserConfidence.REJECT,
            score=0.0,
            reasons=("no_recognized_engineering_entities",),
        )
    ratio = recognized_entities / total_entities
    if ratio < 0.5 or missing_required_fields > 2:
        return ParserConfidenceResult(
            level=ParserConfidence.REJECT,
            score=round(ratio, 3),
            reasons=("recognition_ratio_below_threshold_or_excess_missing_fields",),
        )
    if ratio < 0.9 or missing_required_fields > 0:
        return ParserConfidenceResult(
            level=ParserConfidence.CAUTION,
            score=round(ratio, 3),
            reasons=("partial_entity_recognition_or_minor_field_gaps",),
        )
    return ParserConfidenceResult(
        level=ParserConfidence.HIGH_CONFIDENCE,
        score=round(ratio, 3),
        reasons=(),
    )
