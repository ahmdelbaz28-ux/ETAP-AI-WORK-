"""engine/unified_chat_core.py — Gate N3: Unified Chat Core & DAG Orchestration.

Provides:
- ``UniversalSessionContext``: Session + Project + Revision (OCC) context shared
  between ChatWorkspace, voice/text streams, and engineering orchestrators.
- ``CompositeWorkflowDAG``: Kahn-sorted multi-step DAG execution plan with
  mandatory Dual-Control Gate halts before any physical engineering mutation.
- ``dispatch_chat_to_orchestrator``: Routes chat/voice ETAP study requests to
  ``ChiefEngineeringOrchestrator`` without guessing parameters.
"""

from __future__ import annotations

import json
import logging
import re
import uuid
from collections import deque
from dataclasses import dataclass, field
from datetime import UTC, datetime
from functools import lru_cache
from pathlib import Path
from typing import Any, Optional

from pydantic import BaseModel, Field
from sqlalchemy import JSON, DateTime, String, desc, select
from sqlalchemy.orm import Mapped, mapped_column

from api.database import Base
from engine.arabic_text import contains_phrase, is_negated_utterance, normalize_arabic
from engine.arc_flash_policy import (
    ARC_FLASH_SIMPLIFIED_BLOCKED,
    ARC_FLASH_SIMPLIFIED_BLOCKED_MESSAGE,
    arc_flash_study_blocked,
    is_arc_flash,
)

logger = logging.getLogger("engine.unified_chat_core")


class UniversalSessionContext(BaseModel):
    """Live project & revision context for ChatWorkspace and backend orchestration."""

    session_id: str = Field(default="default")
    tenant_id: str = Field(default="default_tenant")
    user_id: str = Field(default="anonymous")
    user_role: Optional[str] = Field(default=None)  # "admin" may read any project of the tenant
    project_id: Optional[str] = None
    active_revision: str = Field(default="Rev-0")
    expected_revision: int = Field(default=0, ge=0)


class CycleDetectedError(ValueError):
    """Raised when a CompositeWorkflowDAG contains a dependency cycle."""


@dataclass
class DAGStep:
    step_id: str
    action: str
    depends_on: list[str] = field(default_factory=list)
    requires_approval: bool = False
    parameters: dict[str, Any] = field(default_factory=dict)
    status: str = "PENDING"  # PENDING | PENDING_APPROVAL | COMPLETED | BLOCKED


class CompositeWorkflowDAG:
    """Multi-step agent DAG plan using Kahn topological ordering and Dual-Control halts."""

    def __init__(self, steps: list[DAGStep]) -> None:
        self._steps: dict[str, DAGStep] = {s.step_id: s for s in steps}

    def topological_order(self) -> list[DAGStep]:
        """Return steps in topological order via Kahn's algorithm; fail-closed on cycles."""
        in_degree: dict[str, int] = dict.fromkeys(self._steps, 0)
        dependents: dict[str, list[str]] = {sid: [] for sid in self._steps}

        for sid, step in self._steps.items():
            for dep in step.depends_on:
                if dep not in self._steps:
                    raise ValueError(f"Unknown dependency '{dep}' referenced by step '{sid}'")
                in_degree[sid] += 1
                dependents[dep].append(sid)

        queue: deque[str] = deque(sid for sid, deg in in_degree.items() if deg == 0)
        ordered: list[DAGStep] = []

        while queue:
            curr = queue.popleft()
            ordered.append(self._steps[curr])
            for nxt in dependents[curr]:
                in_degree[nxt] -= 1
                if in_degree[nxt] == 0:
                    queue.append(nxt)

        if len(ordered) != len(self._steps):
            raise CycleDetectedError("CompositeWorkflowDAG contains a dependency cycle")
        return ordered

    def prepare_execution_plan(self, *, approved_steps: set[str] | None = None) -> list[dict[str, Any]]:
        """Evaluate DAG steps, halting at mandatory Dual-Control Gates when unapproved."""
        approved = approved_steps or set()
        plan: list[dict[str, Any]] = []
        halted = False

        for step in self.topological_order():
            if halted:
                step.status = "BLOCKED"
            elif step.requires_approval and step.step_id not in approved:
                step.status = "PENDING_APPROVAL"
                halted = True
            else:
                step.status = "READY"
            plan.append(
                {
                    "step_id": step.step_id,
                    "action": step.action,
                    "requires_approval": step.requires_approval,
                    "status": step.status,
                }
            )
        return plan


async def dispatch_chat_to_orchestrator(
    *,
    prompt: str,
    context: UniversalSessionContext,
    study_type: Optional[str] = None,
    system_data: Optional[dict[str, Any]] = None,
) -> dict[str, Any]:
    """Bridge chat/voice intent to ChiefEngineeringOrchestrator without guessing parameters."""
    from agents.orchestrator import ChiefEngineeringOrchestrator

    if not study_type:
        return {
            "orchestrated": False,
            "reason": "INSUFFICIENT_DATA: study_type is required (zero-guessing).",
            "active_revision": context.active_revision,
        }

    if study_type == "generative_design":
        from agents.design_agent import DesignAgent
        from agents.models import EngineeringTask, StudyType
        from agents.orchestrator import get_orchestrator

        extracted = extract_generative_design_params(prompt)
        merged_params = {**extracted, **system_data} if isinstance(system_data, dict) else extracted
        if not all(
            merged_params.get(k) is not None
            for k in ("primary_voltage_kv", "secondary_voltage_kv", "total_load_mva")
        ):
            return {
                "orchestrated": False,
                "reason": "INSUFFICIENT_DATA: primary_voltage_kv, secondary_voltage_kv, and total_load_mva required (zero-guessing).",
                "active_revision": context.active_revision,
            }
        agent = DesignAgent(orchestrator=get_orchestrator())
        task = EngineeringTask(
            task_id=f"chat_gd_{uuid.uuid4().hex[:8]}",
            description=prompt or "Generative design from Unified Chat",
            study_types=[StudyType.GENERATIVE_DESIGN],
            parameters=merged_params,
        )
        res = await agent.execute(task)
        if res.status.value != "completed":
            return {
                "orchestrated": False,
                "reason": "; ".join(res.validation_errors) or "Generative design failed.",
                "active_revision": context.active_revision,
                "result": res.data,
            }
        formatted = format_generative_design_response(res.data)
        return {
            "orchestrated": True,
            "active_revision": context.active_revision,
            "result": res.data,
            "formatted_response": formatted,
        }

    if study_type == "zenon_import":
        from api.feature_flags import is_feature_enabled
        from integrations.zenon_network_export.reader import parse_zenon_export

        if not is_feature_enabled("zenon_import", default=False):
            return {
                "orchestrated": False,
                "reason": "FEATURE_DISABLED: zenon_import is disabled.",
                "active_revision": context.active_revision,
            }
        zenon_payload = (
            system_data.get("zenon_network")
            if isinstance(system_data, dict) and "zenon_network" in system_data
            else system_data
        )
        if not isinstance(zenon_payload, dict) or not zenon_payload:
            return {
                "orchestrated": False,
                "reason": "INSUFFICIENT_DATA: zenon_network export payload required for Zenon import.",
                "active_revision": context.active_revision,
            }
        import_res = parse_zenon_export(zenon_payload)
        if not import_res.is_valid:
            return {
                "orchestrated": False,
                "reason": "; ".join(import_res.errors) or "Zenon network export validation failed.",
                "active_revision": context.active_revision,
            }
        return {
            "orchestrated": True,
            "active_revision": context.active_revision,
            "result": {
                "status": "parsed",
                "buses_count": len(import_res.contract.buses),
                "transformers_count": len(import_res.contract.transformers),
                "lines_count": len(import_res.contract.lines),
                "breakers_count": len(import_res.contract.breakers),
                "warnings": list(import_res.warnings),
                "incomplete": list(import_res.incomplete),
            },
            "formatted_response": (
                f"Zenon network parsed: {len(import_res.contract.buses)} buses, "
                f"{len(import_res.contract.transformers)} transformers, "
                f"{len(import_res.contract.lines)} lines."
            ),
        }

    # Review item 2: the simplified arc flash model is quarantined — the deterministic chat route
    # reports the block and never reaches the orchestrator (which rejects it as well).
    if arc_flash_study_blocked(study_type):
        return {
            "orchestrated": False,
            "code": ARC_FLASH_SIMPLIFIED_BLOCKED,
            "reason": ARC_FLASH_SIMPLIFIED_BLOCKED_MESSAGE,
            "active_revision": context.active_revision,
        }

    if system_data is None:
        return {
            "orchestrated": False,
            "reason": "INSUFFICIENT_DATA: study_type and explicit system_data required (zero-guessing).",
            "active_revision": context.active_revision,
        }

    arc_flash_params: Optional[dict[str, Any]] = None
    if is_arc_flash(study_type):
        arc_flash_params = _arc_flash_params(prompt, system_data)
        missing = arc_flash_missing_inputs(arc_flash_params)
        if missing:
            return {
                "orchestrated": False,
                "reason": (
                    f"INCOMPLETE (arc_flash): missing required inputs: {', '.join(missing)}. "
                    "Give each one explicitly as name: value — no value is assumed."
                ),
                "missing_fields": missing,
                "active_revision": context.active_revision,
            }

    orchestrator = ChiefEngineeringOrchestrator()
    # execute_study declares tenant_id / user_id / trace_id — a ``context`` keyword raised
    # TypeError in production and cut the chat stream for every study requested from the chat
    result = await orchestrator.execute_study(
        study_type=study_type,
        system_data=system_data,
        tenant_id=context.tenant_id,
        user_id=context.user_id,
        trace_id=context.session_id,
        # the session's role comes from the authenticated identity; the execution policy
        # denies a study requested without it ("Missing trusted user role")
        user_role=context.user_role or "",
        **({"parameters": arc_flash_params} if arc_flash_params is not None else {}),
    )
    # The stream serialises this payload (SSE frames, the study cache): a pydantic
    # CanonicalExecutionResult raised "not JSON serializable" in production and cut the
    # stream after the study had run. Plain JSON data only, and a study that did not
    # complete is reported as blocked with its reason, never as a completed step.
    payload = _json_safe(result.model_dump(mode="json"))
    if result.status not in ("completed", "idempotent_replay"):
        reason = "; ".join(result.errors) if result.errors else f"{result.status.upper()}: the study did not complete."
        return {
            "orchestrated": False,
            "reason": reason,
            "active_revision": context.active_revision,
            "result": payload,
        }
    return {
        "orchestrated": True,
        "active_revision": context.active_revision,
        "result": payload,
    }


def _json_safe(value: Any) -> Any:
    """Plain JSON data: values a JSON encoder does not know (numpy scalars, paths, enums)
    become strings instead of raising."""
    return json.loads(json.dumps(value, default=str))


@dataclass(frozen=True)
class ChatStudyIntent:
    """Parsed explicit engineering study or mutation intent from chat input."""

    study_type: str
    requires_approval: bool = False
    matched_phrase: str = ""


_STUDY_INTENT_RULES: tuple[tuple[str, tuple[str, ...], bool], ...] = (
    (
        "zenon_etap_draw",
        (
            "استورد شبكة zenon",
            "استورد من zenon",
            "import zenon",
            "zenon network",
            "zenon",
            "زينون",
        ),
        True,
    ),
    (
        "generative_design",
        (
            "صمم محطة",
            "تصميم محطة",
            "generative design",
            "design substation",
            "design a substation",
            "substation design",
            "synthesize topology",
        ),
        False,
    ),
    (
        "etap_draw",
        ("draw in etap", "etap draw", "ارسم في etap", "تعديل المخطط", "update etap"),
        True,
    ),
    (
        "load_flow",
        ("run load flow", "load flow", "شغل تدفق الحمل", "احسب تدفق الحمل", "تدفق الحمل", "سريان الحمل"),
        False,
    ),
    (
        "short_circuit",
        ("run short circuit", "short circuit", "احسب تيار القصر", "تيار القصر", "شغل القصر"),
        False,
    ),
    (
        "arc_flash",
        ("run arc flash", "arc flash", "القوس الكهربائي", "ومضة القوس"),
        False,
    ),
    (
        "protection_coordination",
        ("protection coordination", "relay coordination", "تنسيق الحماية", "تتابع الحماية"),
        False,
    ),
    (
        "motor_starting",
        ("motor starting", "بدء المحرك", "تشغيل المحرك"),
        False,
    ),
    (
        "harmonic_analysis",
        ("harmonic analysis", "تحليل التوافقيات"),
        False,
    ),
    (
        "transient_stability",
        ("transient stability", "الاستقرار العابر"),
        False,
    ),
    (
        "cad_drafting",
        (
            "generate sld",
            "export sld",
            "draw sld",
            "autocad",
            "panel schedule",
            "cable schedule",
            "conduit layout",
            "revit sync",
            "sync revit",
            "مخطط احادي",
            "لوحة توزيع",
            "مزامنة ريفيت",
        ),
        False,
    ),
)


_LEXICON_PATH = Path(__file__).resolve().parent.parent / "config" / "voice_intents_lexicon.json"


# H1: explanation cues (Arabic + English, in normalize_arabic form) and execution verbs.
# "Explain arc flash in simple terms" / "ما هو تحليل تدفق الحمل؟" are questions;
# "run load flow" / "احسب تيار القصر" are commands. The first cue in the
# utterance decides, so "Explain how to run a load flow" stays a question while
# "Run the load flow and explain the result" stays a command.
_EXPLANATION_CUE_RE = re.compile(
    r"(?<![\w])(?:what(?:'s| is| are)?|whats|explain(?:s|ing)?|define|describe|tell me about|meaning of|"
    r"how does|how do|how to|why|difference between|introduce|overview of)"
    r"|(?:اشرح|شرح|ما هو|ما هي|ماهو|ماهي|ما معني|ماذا يعني|يعني ايه|ايه يعني|عرف|عرف لي|وضح|اوضح|"
    r"كيف|معلومات عن|نبذه عن|introduce me to)",
    re.IGNORECASE,
)
_EXECUTION_VERB_RE = re.compile(
    r"(?<![\w])(?:run|execute|calculate|compute|perform|simulate|launch|start|carry out)"
    r"|(?:شغل|احسب|حسب|اعمل|اعمل لي|نفيذ|ابدأ|اطلع|اعرض|طلع)",
    re.IGNORECASE,
)


def is_explanatory_utterance(normalized_text: str) -> bool:
    """True when ``normalized_text`` asks for an explanation rather than an execution (H1)."""
    text = (normalized_text or "").strip()
    if not text:
        return False
    cue = _EXPLANATION_CUE_RE.search(text)
    verb = _EXECUTION_VERB_RE.search(text)
    if not cue:
        return False
    return verb is None or cue.start() <= verb.start()


@lru_cache(maxsize=1)
def _load_voice_intents_lexicon() -> tuple[
    tuple[tuple[str, tuple[str, ...], bool, int], ...],
    frozenset[str],
]:
    """Load unified study intent lexicon and negative distractors from JSON (VG-02)."""
    if not _LEXICON_PATH.exists():
        fallback_entries = tuple(
            (st, tuple(phrases), req, 10) for st, phrases, req in _STUDY_INTENT_RULES
        )
        return fallback_entries, frozenset()

    raw = json.loads(_LEXICON_PATH.read_text(encoding="utf-8"))
    entries: list[tuple[str, tuple[str, ...], bool, int]] = []
    for item in raw.get("study_intents", []):
        study_type = str(item.get("study_type", "")).strip()
        if not study_type:
            continue
        phrases = tuple(
            p["text"] if isinstance(p, dict) else str(p)
            for p in item.get("phrases", [])
        )
        requires_approval = bool(item.get("requires_approval", False))
        priority = int(item.get("priority", 10))
        entries.append((study_type, phrases, requires_approval, priority))

    distractors = frozenset(
        norm
        for d in raw.get("distractors", [])
        if (norm := normalize_arabic(str(d)))
    )
    return tuple(entries), distractors


def rank_chat_study_intents(prompt: str) -> list[ChatStudyIntent]:
    """Rank all matching canonical study intents by longest-match then priority (VG-01/VG-02)."""
    normalized = normalize_arabic(prompt or "")
    if not normalized:
        return []

    entries, distractors = _load_voice_intents_lexicon()
    if normalized in distractors or is_negated_utterance(normalized):
        return []
    # H1: an explanation request is a QUESTION, never a run command — decided by
    # whichever comes first in the utterance: an explanation cue or an execution verb.
    if is_explanatory_utterance(normalized):
        return []

    best_by_type: dict[str, tuple[int, int, int, ChatStudyIntent]] = {}
    for idx, (study_type, phrases, requires_approval, priority) in enumerate(entries):
        for phrase in phrases:
            norm_phrase = normalize_arabic(phrase)
            if not norm_phrase:
                continue
            if contains_phrase(normalized, phrase):
                candidate = (
                    len(norm_phrase),
                    priority,
                    -idx,
                    ChatStudyIntent(
                        study_type=study_type,
                        requires_approval=requires_approval,
                        matched_phrase=phrase,
                    ),
                )
                prev = best_by_type.get(study_type)
                if prev is None or candidate[:3] > prev[:3]:
                    best_by_type[study_type] = candidate

    ranked = sorted(best_by_type.values(), key=lambda row: row[:3], reverse=True)
    return [row[3] for row in ranked]


def parse_chat_study_intent(prompt: str) -> Optional[ChatStudyIntent]:
    """Deterministically detect an explicit ETAP study/mutation intent from chat text."""
    ranked = rank_chat_study_intents(prompt)
    return ranked[0] if ranked else None


class DisambiguationRequest(BaseModel):
    """Format B zero-guessing clarification payload when network data is incomplete."""

    format: str = "Format B"
    status: str = "INCOMPLETE"
    study_type: str
    missing_fields: list[str]
    questions: list[str]
    message: str


def extract_project_id_from_prompt(prompt: str) -> Optional[str]:
    """Extract an explicit project identifier (e.g. SUBSTATION_001) mentioned in chat text."""
    text = prompt or ""
    m = re.search(
        r"(?:المشروع|مشروع|project)\s+([A-Za-z0-9_-]{2,64})",
        text,
        flags=re.IGNORECASE,
    )
    if m:
        return m.group(1)
    return None


# ── arc flash inputs from the chat (owner item 3d, 2027-01-02) ─────────────────
# Only an explicit "name: value" / "name = value" pair is read (canonical name, an alias,
# or the Arabic label). Nothing is inferred from free text and no default is applied: an
# input the user did not give is asked for by name.

_ARC_FLASH_NUMBER_INPUTS: tuple[tuple[str, tuple[str, ...], str], ...] = (
    ("voltage_kv", ("voltage_kv", "base_kv", "الجهد"), "kv"),
    ("bolted_fault_current_ka", ("bolted_fault_current_ka", "fault_current_ka", "bolted_fault_ka", "تيار القصر"), "ka"),
    ("arc_gap_mm", ("arc_gap_mm", "conductor_gap_mm", "gap_mm", "الفجوة"), "mm"),
    ("working_distance_mm", ("working_distance_mm", "working_distance", "مسافة العمل"), "mm"),
    ("enclosure_width_mm", ("enclosure_width_mm", "عرض الحاوية"), "mm"),
    ("enclosure_height_mm", ("enclosure_height_mm", "ارتفاع الحاوية"), "mm"),
    ("enclosure_depth_mm", ("enclosure_depth_mm", "عمق الحاوية"), "mm"),
    ("arc_duration_sec", ("arc_duration_sec", "clearing_time_full_s", "clearing_time_full_ms", "زمن الفصل"), "s"),
    ("clearing_time_reduced_s", ("clearing_time_reduced_s", "clearing_time_reduced_ms", "زمن الفصل للتيار المخفض"), "s"),
)
_ARC_FLASH_TEXT_INPUTS: dict[str, tuple[str, ...]] = {
    "electrode_config": ("electrode_config", "electrode_configuration", "تكوين الأقطاب"),
    "enclosure_type": ("enclosure_type", "enclosure", "نوع الحاوية"),
}
_ARC_FLASH_ELECTRODES = frozenset({"vcb", "vcbb", "hcb", "voa", "hoa"})
_ARC_FLASH_ENCLOSURES = {
    "box": "box", "enclosed": "box", "enclosure": "box", "صندوق": "box", "محكم": "box",
    "open": "open_air", "open_air": "open_air", "air": "open_air", "مفتوح": "open_air",
}
_ARC_FLASH_PAIR_RE = re.compile(r"^\s*[-*•]?\s*([^:=\n]{1,60}?)\s*[:=]\s*([^\n]{1,40}?)\s*$")
_ARC_FLASH_NUMBER_RE = re.compile(r"^([-+]?\d+(?:[.,]\d+)?)\s*(ms|s|kv|ka|mm)?\s*$", re.I)
_ARC_FLASH_REQUIRED: tuple[str, ...] = (
    "voltage_kv",
    "bolted_fault_current_ka",
    "arc_gap_mm",
    "working_distance_mm",
    "electrode_config",
    "arc_duration_sec",
    "clearing_time_reduced_s",
)
_ARC_FLASH_INPUT_KEYS: tuple[str, ...] = (
    "voltage_kv",
    "bolted_fault_current_ka",
    "arc_gap_mm",
    "working_distance_mm",
    "electrode_config",
    "enclosure_type",
    "enclosure_width_mm",
    "enclosure_height_mm",
    "enclosure_depth_mm",
    "arc_duration_sec",
    "clearing_time_reduced_s",
    "clearing_time_full_ms",
    "clearing_time_reduced_ms",
)
_ARC_FLASH_QUESTIONS = {
    "voltage_kv": "What is the voltage (kV)? / ما هو الجهد (kV)؟",
    "bolted_fault_current_ka": "What is the bolted fault current (kA)? / ما هو تيار القصر المعدني (kA)؟",
    "arc_gap_mm": "What is the gap between conductors (mm)? / ما هي المسافة بين الموصلات (mm)؟",
    "working_distance_mm": "What is the working distance (mm)? / ما هي مسافة العمل (mm)؟",
    "electrode_config": "What is the electrode configuration (VCB, VCBB, HCB, VOA, HOA)? / ما هو تكوين الأقطاب؟",
    "enclosure_type": "Is the equipment in an enclosure (box) or in open air? / هل المعدة داخل صندوق أم في الهواء الطلق؟",
    "enclosure_width_mm": "Enclosure width (mm)? / عرض الصندوق (mm)؟",
    "enclosure_height_mm": "Enclosure height (mm)? / ارتفاع الصندوق (mm)؟",
    "enclosure_depth_mm": "Enclosure depth (mm)? / عمق الصندوق (mm)؟",
    "arc_duration_sec": "Clearing time of the full arcing-current case (s)? / زمن الفصل لحالة التيار الكامل (s)؟",
    "clearing_time_reduced_s": "Clearing time of the reduced arcing-current case (s)? / زمن الفصل لحالة التيار المخفض (s)؟",
}


def extract_arc_flash_params(prompt: str) -> dict[str, Any]:
    """Explicit arc flash inputs written as ``name: value`` pairs in the prompt.

    A time may be given in seconds or milliseconds whatever its name (``0.2 s`` and
    ``200 ms`` are the same value); the canonical fields stay in their own unit.
    """
    found: dict[str, Any] = {}
    for line in str(prompt or "").splitlines():
        match = _ARC_FLASH_PAIR_RE.match(line)
        if not match:
            continue
        name = match.group(1).strip().lower()
        value = match.group(2).strip()
        for canonical, aliases, _unit in _ARC_FLASH_NUMBER_INPUTS:
            if name not in aliases:
                continue
            number = _ARC_FLASH_NUMBER_RE.match(value)
            if number:
                amount = float(number.group(1).replace(",", "."))
                given = (number.group(2) or "").lower()
                is_time = canonical in ("arc_duration_sec", "clearing_time_reduced_s")
                if is_time and given == "ms":
                    amount /= 1000.0
                if canonical.endswith("_ms") and given == "s":
                    amount *= 1000.0
                found[canonical] = amount
            break
        else:
            for canonical, aliases in _ARC_FLASH_TEXT_INPUTS.items():
                if name not in aliases:
                    continue
                text_value = value.lower()
                if canonical == "electrode_config" and text_value in _ARC_FLASH_ELECTRODES:
                    found[canonical] = text_value.upper()
                if canonical == "enclosure_type" and text_value in _ARC_FLASH_ENCLOSURES:
                    found[canonical] = _ARC_FLASH_ENCLOSURES[text_value]
                break
    return found


def arc_flash_missing_inputs(params: dict[str, Any]) -> list[str]:
    """The inputs the reference calculation needs that the user has not given."""
    missing = [name for name in _ARC_FLASH_REQUIRED if params.get(name) is None]
    if params.get("enclosure_type") == "box":
        missing.extend(name for name in ("enclosure_width_mm", "enclosure_height_mm", "enclosure_depth_mm") if params.get(name) is None)
    return missing


def _arc_flash_params(prompt: str, system_data: Optional[dict[str, Any]]) -> dict[str, Any]:
    """The explicit inputs of the prompt, completed by the same keys of the project data."""
    params = extract_arc_flash_params(prompt)
    if isinstance(system_data, dict):
        for key in _ARC_FLASH_INPUT_KEYS:
            if system_data.get(key) is not None and params.get(key) is None:
                params[key] = system_data[key]
    if params.get("clearing_time_full_ms") is not None and params.get("arc_duration_sec") is None:
        params["arc_duration_sec"] = float(params["clearing_time_full_ms"]) / 1000.0
    if params.get("clearing_time_reduced_ms") is not None and params.get("clearing_time_reduced_s") is None:
        params["clearing_time_reduced_s"] = float(params["clearing_time_reduced_ms"]) / 1000.0
    return params


def extract_generative_design_params(prompt: str) -> dict[str, Any]:
    """Deterministically extract explicit substation design parameters from prompt text.

    Zero Guessing: Only parameters explicitly stated by the user are populated.
    """
    text = prompt or ""
    extracted: dict[str, Any] = {}

    kv_match = re.search(
        r"(\d+(?:\.\d+)?)\s*/\s*(\d+(?:\.\d+)?)\s*(?:kv|ك\.?ف|كيلو\s*فولت)",
        text,
        flags=re.IGNORECASE,
    )
    if kv_match:
        extracted["primary_voltage_kv"] = float(kv_match.group(1))
        extracted["secondary_voltage_kv"] = float(kv_match.group(2))

    mva_match = re.search(
        r"(\d+(?:\.\d+)?)\s*(?:mva|ميجا\s*فولت\s*أمبير)",
        text,
        flags=re.IGNORECASE,
    )
    if mva_match:
        extracted["total_load_mva"] = float(mva_match.group(1))

    if re.search(r"\bN-1\b", text, flags=re.IGNORECASE):
        extracted["redundancy"] = "N-1"
    elif re.search(r"\b(?:radial|أحادي|فريد)\b", text, flags=re.IGNORECASE):
        extracted["redundancy"] = "RADIAL"

    feeders_match = re.search(
        r"(\d+)\s*(?:feeders?|فيدرات|فيدر|مغذيات|مغذي)",
        text,
        flags=re.IGNORECASE,
    )
    if feeders_match:
        extracted["num_feeders"] = int(feeders_match.group(1))

    margin_match = re.search(
        r"(?:growth(?:\s+margin)?|margin|هامش(?:\s+النمو)?)\s*(\d+(?:\.\d+)?)\s*%?",
        text,
        flags=re.IGNORECASE,
    )
    if margin_match:
        extracted["growth_margin_pct"] = float(margin_match.group(1))

    return extracted


def _format_arc_flash_validation_line(af: dict[str, Any]) -> str:
    """Arc flash line of the generative-design response: the block, or the (future) certified values."""
    if af.get("status") == "blocked" or af.get("incident_energy_cal_cm2") is None:
        return (
            f"- Arc Flash (IEEE 1584): BLOCKED — {af.get('code') or ARC_FLASH_SIMPLIFIED_BLOCKED} "
            "(certified model not implemented; no value produced)"
        )
    governing = af.get("clearing_time_governing_ms")
    full = af.get("clearing_time_full_ms")
    reduced = af.get("clearing_time_reduced_ms")
    times = (
        f"; clearing time: governing {af.get('governing_case')} case {governing} ms "
        f"(full {full} ms, reduced {reduced} ms)"
        if governing is not None
        else ""
    )
    return (
        f"- Arc Flash (IEEE 1584): {af.get('incident_energy_cal_cm2')} cal/cm², "
        f"AFB={af.get('arc_flash_boundary_mm')} mm ({af.get('method')}){times}"
    )


def _format_cross_agent_checks_line(validations: dict[str, Any]) -> str:
    """Executed cross-checks are listed; quarantined ones are reported as BLOCKED, never as passed."""
    executed = [
        label
        for key, label in (
            ("short_circuit", "ShortCircuit"),
            ("cable_sizing", "CableSizing"),
            ("protection_coordination", "ProtectionCoordination"),
        )
        if (validations.get(key) or {}).get("status") != "blocked"
    ]
    blocked = [label for key, label in (("arc_flash", "ArcFlash"),) if (validations.get(key) or {}).get("status") == "blocked"]
    line = f"- Cross-Agent Checks Passed: {validations.get('overall_valid')} ({', '.join(executed) or 'none'})"
    if blocked:
        line += f" — BLOCKED (no value produced): {', '.join(blocked)}"
    return line


def format_generative_design_response(data: dict[str, Any]) -> str:
    """Format DesignAgent synthesis & cross-agent validations in Format A."""
    import json as _json

    summary = data.get("summary") or {}
    topology = data.get("topology") or {}
    validations = data.get("validations") or {}
    sc = validations.get("short_circuit") or {}
    af = validations.get("arc_flash") or {}
    cs = validations.get("cable_sizing") or {}
    pc = validations.get("protection_coordination") or {}
    transformers = topology.get("transformers") or []
    xfmr_desc = (
        f"{len(transformers)} x {summary.get('transformer_mva_each')} MVA "
        f"({transformers[0].get('ratio_kv')} kV, Z={transformers[0].get('impedance_pct')}%)"
        if transformers
        else "N/A"
    )
    lines = [
        "✅ REQUEST ANALYSIS: COMPLETE",
        "",
        "INTERNAL SIMULATION:",
        f"- Substation Type: {summary.get('substation_type', 'N/A')} ({topology.get('bus_configuration', '')})",
        f"- Transformers: {xfmr_desc}",
        (
            f"- Switchgear (IEC 62271): Primary {summary.get('primary_breaker_a')} A | "
            f"Incomer {summary.get('secondary_breaker_a')} A | "
            f"{summary.get('num_feeders')} Feeders @ {summary.get('feeder_breaker_a')} A | "
            f"Breaking {sc.get('recommended_breaking_ka')} kA"
        ),
        (
            f"- Short Circuit (IEC 60909): {sc.get('secondary_bus_fault_ka')} kA on BUS-SEC "
            f"(valid={sc.get('validation_status')})"
        ),
        _format_arc_flash_validation_line(af),
        (
            f"- Cable Sizing (IEC 60364): {cs.get('recommended_cross_section_mm2')} mm² Cu/XLPE, "
            f"Vdrop={cs.get('voltage_drop_percent')}%"
        ),
        (
            f"- Protection Coordination (IEC 60255): all_coordinated={pc.get('all_coordinated')} "
            f"({pc.get('relay_count')} relays)"
        ),
        "",
        "ETAP STEPS:",
        "1. Create BUS-PRI and BUS-SEC buses with configured Double-bus / Single-bus layout.",
        "2. Place sized power transformers per IEC 60076 with computed impedance.",
        "3. Insert IEC 62271 incoming and feeder circuit breakers and IEC 60364 feeder cables.",
        "4. Configure 87T, 87B, and graded 50/51 protection relays and run verification.",
        "",
        "VALIDATION:",
        _format_cross_agent_checks_line(validations),
        "- Engineering Governance: PE review & stamp required prior to physical construction or PPE labeling.",
        "",
        "```json",
        _json.dumps(topology, ensure_ascii=False, indent=2),
        "```",
    ]
    return "\n".join(lines)


def _missing_network(system_data: Optional[dict[str, Any]]) -> tuple[list[str], list[str]]:
    """The network fields a study needs that the project data does not carry, with their questions."""
    if not isinstance(system_data, dict) or not system_data:
        return ["system_data"], [
            "What is the network topology (buses, nominal kV, and branches/transformers) for this project?",
            "Please select an active project with configured system_config or provide explicit system_data.",
        ]
    if not system_data.get("buses"):
        return ["system_data.buses"], [
            "The project system_data has no buses defined. Which buses and nominal voltages (kV) should be modeled?"
        ]
    return [], []


def validate_study_inputs_zero_guessing(
    study_type: str,
    system_data: Optional[dict[str, Any]],
    prompt: str = "",
) -> Optional[DisambiguationRequest]:
    """Fail-closed check ensuring required inputs exist before orchestration."""
    if study_type == "generative_design":
        extracted = extract_generative_design_params(prompt)
        merged = {**extracted, **(system_data if isinstance(system_data, dict) else {})}
        missing: list[str] = []
        questions: list[str] = []
        if merged.get("primary_voltage_kv") is None or merged.get("secondary_voltage_kv") is None:
            missing.extend(["primary_voltage_kv", "secondary_voltage_kv"])
            questions.append("ما هو الجهد الابتدائي والثانوي للمحطة (kV)؟ (مثال: 132/33 kV)")
        if merged.get("total_load_mva") is None:
            missing.append("total_load_mva")
            questions.append("ما هي القدرة الإجمالية المطلوبة للحمل (MVA)؟ (مثال: 40 MVA)")
        if not missing:
            return None
        return DisambiguationRequest(
            study_type=study_type,
            missing_fields=missing,
            questions=questions[:3],
            message=(
                f"INCOMPLETE ({study_type}): Missing required design parameters ({', '.join(missing)}). "
                + " ".join(questions[:2])
            ),
        )

    if study_type == "arc_flash":
        # The study runs on a project network like every other study (guard A07), and each
        # input of the IEEE 1584 model is given explicitly — nothing is read from free text.
        network_missing, network_questions = _missing_network(system_data)
        missing = network_missing + arc_flash_missing_inputs(_arc_flash_params(prompt, system_data))
        if not missing:
            return None
        questions = network_questions + [_ARC_FLASH_QUESTIONS.get(name, name) for name in missing[len(network_missing) :]]
        return DisambiguationRequest(
            study_type=study_type,
            missing_fields=missing,
            questions=questions[:8],
            message=(
                f"INCOMPLETE (arc_flash): missing required inputs: {', '.join(missing)}. "
                "Give each one explicitly as name: value — no value is assumed. / "
                f"المدخلات الناقصة: {', '.join(missing)}. اكتب كل قيمة صراحةً (الاسم: القيمة)؛ لا تُفترض أي قيمة."
            ),
        )

    if study_type == "zenon_etap_draw":
        if isinstance(system_data, dict) and (system_data.get("zenon_network") or system_data.get("buses")):
            return None
        return DisambiguationRequest(
            study_type=study_type,
            missing_fields=["project_id", "system_data.zenon_network"],
            questions=[
                "ما هو معرف المشروع (project_id) الذي يحتوي على تصدير شبكة Zenon؟",
                "يرجى اختيار المشروع أو تزويد ملف/بيانات تصدير شبكة Zenon (system_config.zenon_network).",
            ],
            message=(
                f"INCOMPLETE ({study_type}): Missing project_id or zenon_network topology. "
                "يرجى تحديد المشروع (project_id) الذي يحتوي على شبكة Zenon."
            ),
        )

    missing, questions = _missing_network(system_data)
    if not missing:
        return None

    return DisambiguationRequest(
        study_type=study_type,
        missing_fields=missing,
        questions=questions[:3],
        message=(
            f"INCOMPLETE ({study_type}): Missing required network data ({', '.join(missing)}). "
            + " ".join(questions[:2])
        ),
    )


def next_revision_label(current_revision: Optional[str]) -> str:
    """Increment 'Rev-N' -> 'Rev-(N+1)' deterministically."""
    raw = (current_revision or "Rev-0").strip()
    m = re.match(r"^Rev-(\d+)$", raw, flags=re.IGNORECASE)
    if m:
        return f"Rev-{int(m.group(1)) + 1}"
    return "Rev-1"


class AgentRunRecord(Base):
    """Persisted CompositeWorkflowDAG execution state for UI refresh & approval recovery."""

    __tablename__ = "agent_runs"

    run_id: Mapped[str] = mapped_column(String(36), primary_key=True, default=lambda: str(uuid.uuid4()))
    session_id: Mapped[str] = mapped_column(String(64), index=True, nullable=False)
    project_id: Mapped[Optional[str]] = mapped_column(String(64), index=True, nullable=True)
    tenant_id: Mapped[str] = mapped_column(String(64), index=True, nullable=False, default="default_tenant")
    user_id: Mapped[str] = mapped_column(String(64), nullable=False, default="anonymous")
    active_revision: Mapped[str] = mapped_column(String(64), nullable=False, default="Rev-0")
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="READY")
    steps_json: Mapped[list[dict[str, Any]]] = mapped_column(JSON, nullable=False, default=list)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
        nullable=False,
    )

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "session_id": self.session_id,
            "project_id": self.project_id,
            "tenant_id": self.tenant_id,
            "user_id": self.user_id,
            "active_revision": self.active_revision,
            "status": self.status,
            "steps": list(self.steps_json or []),
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None,
        }


class AgentRunStore:
    """Async persistence store for CompositeWorkflowDAG runs and Dual-Control links."""

    async def _ensure_tables(self) -> None:
        from api.database import engine

        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)

    async def save_run(
        self,
        *,
        run_id: Optional[str] = None,
        context: UniversalSessionContext,
        steps: list[dict[str, Any]],
        status: str,
    ) -> dict[str, Any]:
        from api.database import async_session

        await self._ensure_tables()
        rid = run_id or str(uuid.uuid4())
        async with async_session() as db:
            existing = (
                await db.execute(select(AgentRunRecord).where(AgentRunRecord.run_id == rid))
            ).scalar_one_or_none()
            if existing is None:
                rec = AgentRunRecord(
                    run_id=rid,
                    session_id=context.session_id,
                    project_id=context.project_id,
                    tenant_id=context.tenant_id or "default_tenant",
                    user_id=context.user_id,
                    active_revision=context.active_revision,
                    status=status,
                    steps_json=list(steps),
                )
                db.add(rec)
            else:
                existing.active_revision = context.active_revision
                existing.status = status
                existing.steps_json = list(steps)
                existing.updated_at = datetime.now(UTC)
                rec = existing
            await db.commit()
            await db.refresh(rec)
            return rec.to_dict()

    async def get_latest_run(
        self,
        *,
        session_id: Optional[str] = None,
        project_id: Optional[str] = None,
        tenant_id: str = "default_tenant",
        user_id: Optional[str] = None,
        is_admin: bool = False,
    ) -> Optional[dict[str, Any]]:
        """Return the latest run for the caller.

        SECURITY (audit 2026-12 HIGH): runs are user-scoped within the
        tenant. Without ``user_id`` admin privileges, only runs recorded by
        the requesting user are returned — this closes the discovery chain
        where any engineer in a tenant could read another user's run and
        learn their ``session_id`` to flip session auto-approval.
        """
        from api.database import async_session

        await self._ensure_tables()
        async with async_session() as db:
            stmt = select(AgentRunRecord).where(
                AgentRunRecord.tenant_id == (tenant_id or "default_tenant")
            )
            if not is_admin and user_id:
                stmt = stmt.where(AgentRunRecord.user_id == user_id)
            if project_id:
                stmt = stmt.where(AgentRunRecord.project_id == project_id)
            elif session_id:
                stmt = stmt.where(AgentRunRecord.session_id == session_id)
            stmt = stmt.order_by(desc(AgentRunRecord.updated_at)).limit(1)
            rec = (await db.execute(stmt)).scalar_one_or_none()
            return rec.to_dict() if rec is not None else None

    async def create_pending_approval_for_step(
        self,
        *,
        context: UniversalSessionContext,
        step: DAGStep,
    ) -> str:
        """Create a real PendingAction row in api/approvals.py for a Dual-Control DAG step."""
        import hashlib
        import json as _json
        from datetime import timedelta

        from api.approvals import PendingAction

        await self._ensure_tables()
        from api.database import async_session

        args_payload = {
            "step_id": step.step_id,
            "action": step.action,
            "project_id": context.project_id,
            "parameters": step.parameters,
        }
        canonical = _json.dumps(args_payload, sort_keys=True, separators=(",", ":"))
        args_hash = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
        action_id = str(uuid.uuid4())

        async with async_session() as db:
            row = PendingAction(
                id=action_id,
                tenant_id=context.tenant_id,
                session_id=context.session_id,
                tool=step.action,
                args_hash=args_hash,
                risk_class="critical",
                status="pending",
                expires_at=datetime.now(UTC) + timedelta(minutes=15),
                requested_by_user_id=context.user_id,
                requested_by_role="engineer",
                args=args_payload,
            )
            db.add(row)
            await db.commit()
        return action_id

