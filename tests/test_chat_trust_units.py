"""tests/test_chat_trust_units.py — unit coverage of the chat trust helpers (review item 1).

Exercises every unit family, the hold-back classifier, the quantity lexicons, the source
extractors and the two chat tools (unknown tool / unknown study / missing data / pending
approval / results store outcomes) at the function level.
"""

from __future__ import annotations

import asyncio
import re
from types import SimpleNamespace

import pytest

import api.chat_trust as ct

# ── unit lexicon ──────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("text", "family", "unit"),
    [
        ("cal/cm²", "energy_density", "cal/cm^2"),
        ("calories/cm²", "energy_density", "cal/cm^2"),
        ("سعرة/سم²", "energy_density", "cal/cm^2"),
        ("J/cm²", "energy_density", "J/cm^2"),
        ("جول/سم²", "energy_density", "J/cm^2"),
        ("kA", "current", "kA"),
        ("كيلو أمبير", "current", "kA"),
        ("mA", "current", "mA"),
        ("amps", "current", "A"),
        ("أمبير", "current", "A"),
        ("MV", "voltage", "MV"),
        ("ك.ف", "voltage", "kV"),
        ("mV", "voltage", "mV"),
        ("volts", "voltage", "V"),
        ("فولت", "voltage", "V"),
        ("km", "length", "km"),
        ("millimetres", "length", "mm"),
        ("ملم", "length", "mm"),
        ("centimeter", "length", "cm"),
        ("سم", "length", "cm"),
        ("metre", "length", "m"),
        ("متر", "length", "m"),
        ("inches", "length", "in"),
        ("بوصة", "length", "in"),
        ("feet", "length", "ft"),
        ("قدم", "length", "ft"),
        ("hours", "time", "h"),
        ("ساعة", "time", "h"),
        ("minutes", "time", "min"),
        ("دقيقة", "time", "min"),
        ("ms", "time", "ms"),
        ("seconds", "time", "s"),
        ("ثانية", "time", "s"),
        ("GW", "power", "GW"),
        ("ميجا وات", "power", "MW"),
        ("kW", "power", "kW"),
        ("كيلوواط", "power", "kW"),
        ("وات", "power", "W"),
        ("MVA", "apparent_power", "MVA"),
        ("م.ف.أ", "apparent_power", "MVA"),
        ("kVA", "apparent_power", "kVA"),
        ("VA", "apparent_power", "VA"),
        ("Mvar", "reactive_power", "MVAr"),
        ("kvar", "reactive_power", "kvar"),
        ("var", "reactive_power", "var"),
        ("MWh", "energy", "MWh"),
        ("kWh", "energy", "kWh"),
        ("Wh", "energy", "Wh"),
        ("kohm", "resistance", "kΩ"),
        ("كيلو أوم", "resistance", "kΩ"),
        ("ohms", "resistance", "Ω"),
        ("اوم", "resistance", "Ω"),
        ("mΩ", "resistance", "mΩ"),
        ("GHz", "frequency", "GHz"),
        ("MHz", "frequency", "MHz"),
        ("كيلو هرتز", "frequency", "kHz"),
        ("هرتز", "frequency", "Hz"),
        ("٪", "percent", "%"),
        ("°C", "temperature", "°C"),
        ("درجة مئوية", "temperature", "°C"),
        ("°", "angle", "°"),
        ("درجة", "angle", "°"),
        ("p.u.", "per_unit", "p.u."),
        ("pu", "per_unit", "p.u."),
    ],
)
def test_every_unit_family_resolves(text, family, unit):
    resolved = ct._canonical_unit(text)
    assert resolved is not None and resolved[0] == family and resolved[1] == unit


def test_unknown_unit_text_resolves_to_nothing():
    assert ct._canonical_unit("furlongs") is None
    assert ct._canonical_unit("") is None


# ── hold-back classifier ──────────────────────────────────────────────────────


def test_ambiguous_short_unit_words_are_not_units_but_attached_forms_are():
    # "in" after a space followed by a word is the preposition: the 5 is held as a unit-less number only
    assert ct._iter_number_matches("There are 5 in the box") == [(10, 11, 11)]
    assert ct._iter_number_matches("The panel is 5in wide") == [
        (13, 14, 16)
    ]  # attached "in" is a unit


def test_clause_numbers_and_ids_are_left_alone_while_decimals_are_held():
    # 130.7(C)(15)(a) is a clause designation; a bare decimal is always held
    assert ct._iter_number_matches("per 130.7(C)(15)(a)") == []
    assert ct._iter_number_matches("the ratio is 0.87 today") == [(13, 17, 17)]


def test_mask_all_numbers_and_token_value():
    masked = ct.mask_all_numbers("Energy 8.3 cal/cm² at 455 mm and ratio 0.9")
    assert "8.3" not in masked and "455" not in masked and "0.9" not in masked
    assert masked.count(ct.MASK) == 3
    assert ct._token_value("abc") is None
    assert ct._token_value("١٢٫٥") == 12.5 and ct._token_value("1,250.4") == 1250.4


# ── quantity lexicons ─────────────────────────────────────────────────────────


def test_quantity_from_context_handles_arabic_variants_and_no_noun():
    assert ct._quantity_from_context("طاقة الحادثة هي ") == "incident_energy"
    assert ct._quantity_from_context("أَحَدّ الحَدّ الفاصل ") == "arc_flash_boundary"
    assert ct._quantity_from_context("the bolted fault current is ") == "bolted_fault_current"
    assert ct._quantity_from_context("clearing time ") == "arc_duration"
    assert ct._quantity_from_context("soil resistivity ") == "resistance"
    assert ct._quantity_from_context("nothing relevant here ") is None


def test_quantity_after_only_accepts_count_nouns():
    assert ct._quantity_after(" iterations were needed") == "count"
    assert ct._quantity_after(" buses") == "count"
    assert ct._quantity_after(" transformers") == "count"
    assert ct._quantity_after(" of the feeders") is None
    assert ct._quantity_after("") is None


# ── source extractors ─────────────────────────────────────────────────────────


def test_tool_sources_walk_lists_booleans_strings_and_bare_results():
    results = [
        {
            "name": "get_study_results",
            "result": {
                "status": "OK",
                "ok": True,
                "locations": [
                    {"equipment": "SWG-1", "incident_energy_cal_cm2": 6.8, "ppe_category": "2"}
                ],
                "pending_action_id": "pa-123",
                "arc_flash_boundary_mm": 1250.4,
            },
        },
        {"results": {"iterations": 3}},  # bare result: tool name defaults to "tool"
    ]
    sources = ct._tool_sources(results)
    by_origin = {s.origin: s for s in sources}
    assert (
        by_origin["tool:get_study_results.locations[0].incident_energy_cal_cm2"].quantity
        == "incident_energy"
    )
    assert by_origin["tool:get_study_results.locations[0].ppe_category"].value == 2.0
    assert by_origin["tool:get_study_results.arc_flash_boundary_mm"].unit == "mm"
    assert by_origin["tool:tool.results.iterations"].quantity == "count"
    assert not any(
        "pending_action_id" in origin for origin in by_origin
    )  # unknown string keys are not numbers
    assert not any(s.token == "True" for s in sources)  # booleans are never numbers


def test_user_sources_read_units_quantities_and_unit_less_counts():
    sources = ct._user_sources(["Bolted fault current 12.5 kA, 3 buses, ppe category 2"])
    quantities = sorted((str(s.quantity), str(s.unit), s.value) for s in sources)
    assert ("bolted_fault_current", "kA", 12.5) in quantities
    assert ("count", "None", 3.0) not in quantities  # counts are shown, they need no source
    assert ("ppe_category", "None", 2.0) in quantities
    assert ct._user_sources(["no numbers here"]) == []


def test_unit_less_user_input_can_be_restateable():
    f = ct.NumericHoldbackFilter()
    f.feed("Required PPE Category 2.") + f.flush()
    verdicts = ct.verify_numbers(f.segments, user_texts=["use ppe category 2"])
    assert verdicts["1"]["masked"] is False
    assert verdicts["1"]["bindings"][0]["source"] == "user_input"


# ── release + summary helpers ─────────────────────────────────────────────────


def test_apply_release_masks_markers_without_a_verdict_and_counts_masked():
    text, masked = ct.apply_release(
        "A ⟦n1⟧ B ⟦n2⟧ C ⟦n3⟧",
        {"1": {"text": "8.3", "masked": False}, "2": {"text": "▒▒▒", "masked": True}},
    )
    assert text == "A 8.3 B ▒▒▒ C ▒▒▒" and masked == 2
    summary = ct.summarize_verification({"1": {"masked": True}}, verifier_error=False)
    assert summary == {"status": "partially_verified", "held": 1, "released": 0, "masked": 1, "general": 0}
    assert ct.summarize_verification({}, verifier_error=False)["status"] == "no_numbers"
    assert (
        ct.summarize_verification({"1": {"masked": True}}, verifier_error=True)["status"]
        == "verifier_error"
    )


def test_envelope_and_provenance_shapes():
    assert ct.tool_result_envelope({"a": 1}).startswith(ct._DATA_ENVELOPE_NOTICE)
    prov = ct.prompt_provenance("prompt", "v1", 2)
    assert prov["prompt_version"] == "v1" and re.fullmatch(r"[0-9a-f]{64}", prov["prompt_sha256"])


# ── chat tools ────────────────────────────────────────────────────────────────


class _Ctx:
    tenant_id = "tenant-1"
    project_id = "proj-1"


def test_unknown_tool_fails_closed():
    out = asyncio.run(
        ct.execute_chat_tool("delete_everything", {}, context=_Ctx(), system_data=None)
    )
    assert out["status"] == "ERROR" and out["code"] == "UNKNOWN_TOOL"


def test_canonical_study_types_come_from_the_lexicon_or_the_enum():
    assert "load_flow" in ct._canonical_study_types()


@pytest.mark.asyncio
async def test_request_study_rejects_unknown_type_and_missing_data():
    ctx = _Ctx()
    out = await ct._request_study("not_a_study", None, ctx, None)
    assert out["status"] == "ERROR" and out["code"] == "UNKNOWN_STUDY_TYPE"
    out = await ct._request_study("load_flow", {"base_kv": 11.0}, ctx, {})
    assert out["status"] == "INSUFFICIENT_DATA" and any(
        field.startswith("system_data") for field in out["missing_fields"]
    )


@pytest.mark.asyncio
async def test_request_study_creates_a_pending_approval_when_inputs_are_complete(monkeypatch):
    from engine.unified_chat_core import AgentRunStore

    calls: list[dict] = []

    async def _pending(self, *, context, step):
        calls.append(
            {
                "context": context.tenant_id,
                "action": step.action,
                "requires_approval": step.requires_approval,
            }
        )
        return "pa-42"

    monkeypatch.setattr(AgentRunStore, "create_pending_approval_for_step", _pending)
    system_data = {
        "buses": [
            {
                "bus_id": 1,
                "bus_type": "slack",
                "voltage_magnitude": 1.0,
                "voltage_angle": 0.0,
                "base_kv": 110.0,
            }
        ],
        "lines": [],
        "transformers": [],
        "generators": [],
    }
    out = await ct._request_study("load_flow", None, _Ctx(), system_data)
    assert out["status"] == "PENDING_APPROVAL" and out["pending_action_id"] == "pa-42"
    assert calls and calls[0]["requires_approval"] is True


class _FakeRows:
    def __init__(self, rows):
        self.rows = rows

    def scalars(self):
        return self

    def all(self):
        return list(self.rows)

    def one_or_none(self):
        return self.rows[0] if self.rows else None


class _FakeDB:
    """``rows`` is the answer of every execute(); a list of lists gives one answer per call
    (first the project lookup, then the study results)."""

    def __init__(self, rows=None, error: Exception | None = None):
        self.rows, self.error = rows or [], error
        self.calls = 0

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def execute(self, stmt):
        if self.error:
            raise self.error
        self.calls += 1
        if self.rows and isinstance(self.rows[0], list):
            return _FakeRows(self.rows.pop(0))
        return _FakeRows(self.rows)


def _project(owner: str = "user-1", tenant: str = "tenant-1", status: str = "active"):
    return SimpleNamespace(id="proj-1", created_by=owner, tenant_id=tenant, status=status, name="P")


class _OwnCtx:
    tenant_id = "tenant-1"
    project_id = "proj-1"
    user_id = "user-1"
    user_role = "engineer"


def _row(study_type: str, results: dict):
    return SimpleNamespace(
        study_type=study_type, completed_at=None, created_at=None, results=results
    )


def _patch_store(monkeypatch, db):
    import api.database as db_mod

    monkeypatch.setattr(db_mod, "async_session", lambda: db)


@pytest.mark.asyncio
async def test_get_study_results_without_project_is_not_found():
    class _NoProject:
        tenant_id = "tenant-1"
        project_id = None

    out = await ct._get_study_results(_NoProject(), "")
    assert out["status"] == "NOT_FOUND"


@pytest.mark.asyncio
async def test_get_study_results_serves_only_non_arc_flash_rows(monkeypatch):
    _patch_store(
        monkeypatch,
        _FakeDB(
            [
                [_project()],
                [
                    _row("arc_flash", {"incident_energy_cal_per_cm2": 9.9}),
                    _row("load_flow", {"converged": True}),
                ],
            ]
        ),
    )
    out = await ct._get_study_results(_OwnCtx(), "")
    assert (
        out["status"] == "OK"
        and out["study_type"] == "load_flow"
        and out["results"] == {"converged": True}
    )

    _patch_store(
        monkeypatch,
        _FakeDB([[_project()], [_row("arc_flash", {"incident_energy_cal_per_cm2": 9.9})]]),
    )
    out = await ct._get_study_results(_OwnCtx(), "")
    assert out["status"] == "NOT_FOUND" and "9.9" not in str(out)


@pytest.mark.parametrize(
    ("ctx_changes", "project", "served"),
    [
        ({}, _project(), True),  # the owner
        ({"user_role": "admin"}, _project(owner="someone-else"), True),  # an admin of the tenant
        (
            {"user_role": "engineer"},
            _project(owner="someone-else"),
            False,
        ),  # another user's project
        ({}, _project(owner="someone-else"), False),  # no role claimed → owner only
        ({}, _project(tenant="tenant-2"), False),  # another tenant
        ({}, _project(status="deleted"), False),  # deleted
        ({}, None, False),  # unknown id
    ],
)
@pytest.mark.asyncio
async def test_get_study_results_requires_project_access(monkeypatch, ctx_changes, project, served):
    """The project id is caller-supplied: the results of a project the caller may not read are
    never queried (same rule as the project endpoints; non-disclosing NOT_FOUND)."""
    ctx = SimpleNamespace(
        **{
            "tenant_id": "tenant-1",
            "project_id": "proj-1",
            "user_id": "user-1",
            "user_role": "engineer",
            **ctx_changes,
        }
    )
    db = _FakeDB(
        [[project] if project is not None else [], [_row("load_flow", {"converged": True})]]
    )
    _patch_store(monkeypatch, db)
    out = await ct._get_study_results(ctx, "")
    if served:
        assert out["status"] == "OK" and out["results"] == {"converged": True}
        assert db.calls == 2
    else:
        assert out["status"] == "NOT_FOUND"
        assert db.calls == 1  # refused before any study-result query


@pytest.mark.asyncio
async def test_get_study_results_reports_an_unreadable_store(monkeypatch):
    _patch_store(monkeypatch, _FakeDB(error=RuntimeError("connection refused")))
    out = await ct._get_study_results(_Ctx(), "load_flow")
    assert out["status"] == "ERROR" and out["code"] == "RESULTS_STORE_UNAVAILABLE"
