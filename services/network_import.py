"""services/network_import.py — strict import of a network (JSON or CSV) into the engine's
system configuration (``Project.system_config``).

Owner brief, launch phase 1 item 2 (2027-01-02): import from the interface with a preview and
clear errors, then an approval and a save — a template and an IEEE 9-bus example — and no
silent defaults. Therefore:

* every required field must be written by the user;
* every key (JSON) or column (CSV) must be a known field whose unit is part of its name
  (``load_mw``, ``r_pu`` …) — a number is never guessed to be kV or ohm, MW or pu;
* every value the engine applies when a field is absent (initial angle 0, positive-sequence
  impedance for the other sequences) is reported as a warning, never applied silently;
* structural errors (unknown bus, duplicate id, no slack bus, load defined twice) block the save.

The imported file uses physical units (MW, Mvar, kV) and per-unit impedances; the saved
configuration keeps the engine's own keys (``load_power_real`` in pu on ``base_mva`` …) so
every study reads it unchanged.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import math
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

FORMAT = "etap-network-import/1"
MAX_FILE_CHARS = 2_000_000

BUS_TYPES = ("slack", "pv", "pq")
RECORD_TYPES = ("system", "bus", "line", "transformer", "generator", "load")


@dataclass
class Issue:
    where: str
    message: str
    suggestion: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {"where": self.where, "message": self.message, "suggestion": self.suggestion}


@dataclass
class ImportResult:
    system_config: dict[str, Any] | None = None
    errors: list[Issue] = field(default_factory=list)
    warnings: list[Issue] = field(default_factory=list)
    summary: dict[str, Any] = field(default_factory=dict)
    import_hash: str | None = None

    @property
    def valid(self) -> bool:
        return not self.errors and self.system_config is not None

    def as_dict(self) -> dict[str, Any]:
        return {
            "valid": self.valid,
            "format": FORMAT,
            "summary": self.summary,
            "errors": [e.as_dict() for e in self.errors],
            "warnings": [w.as_dict() for w in self.warnings],
            "import_hash": self.import_hash,
            "system_config": self.system_config,
        }


# ── the fields, with the unit in the name ─────────────────────────────────────
# field -> (required, applies to)
BUS_FIELDS: dict[str, bool] = {
    "bus_id": True,
    "name": True,
    "base_kv": True,
    "bus_type": True,
    "voltage_magnitude": True,
    "voltage_angle": False,
    "load_mw": True,
    "load_mvar": True,
    "generation_mw": False,
    "generation_mvar": False,
    "q_min_mvar": False,
    "q_max_mvar": False,
}
BRANCH_COMMON: dict[str, bool] = {
    "name": False,
    "from_bus_id": True,
    "to_bus_id": True,
    "r_pu": True,
    "x_pu": True,
    "rating_mva": False,
}
LINE_FIELDS: dict[str, bool] = {**BRANCH_COMMON, "line_id": True, "b_pu": True}
TRANSFORMER_FIELDS: dict[str, bool] = {**BRANCH_COMMON, "transformer_id": True, "tap_ratio": True}
GENERATOR_FIELDS: dict[str, bool] = {
    "generator_id": True,
    "name": False,
    "bus_id": True,
    "r_pu": True,
    "x_pu": True,
    "internal_voltage_pu": True,
}
LOAD_FIELDS: dict[str, bool] = {
    "load_id": True,
    "name": False,
    "bus_id": True,
    "p_mw": True,
    "q_mvar": True,
}
FIELDS: dict[str, dict[str, bool]] = {
    "bus": BUS_FIELDS,
    "line": LINE_FIELDS,
    "transformer": TRANSFORMER_FIELDS,
    "generator": GENERATOR_FIELDS,
    "load": LOAD_FIELDS,
}
ID_FIELD = {
    "bus": "bus_id",
    "line": "line_id",
    "transformer": "transformer_id",
    "generator": "generator_id",
    "load": "load_id",
}
NUMBER_FIELDS = {f for fields in FIELDS.values() for f in fields} - {"name", "bus_type"} | {
    "base_mva"
}
TEXT_FIELDS = {"name", "bus_type"}
INTEGER_FIELDS = {
    "bus_id",
    "line_id",
    "transformer_id",
    "generator_id",
    "load_id",
    "from_bus_id",
    "to_bus_id",
}
SYSTEM_FIELDS: dict[str, bool] = {"name": True, "base_mva": True}

# what a user may have called the field before the unit was in its name
SUGGESTIONS: dict[str, str] = {
    "r": "r_pu",
    "x": "x_pu",
    "b": "b_pu",
    "resistance": "r_pu",
    "reactance": "x_pu",
    "bshunt": "b_pu",
    "bshunt1": "b_pu",
    "load": "load_mw",
    "load_mw_real": "load_mw",
    "p": "load_mw",
    "pd": "load_mw",
    "p_load": "load_mw",
    "load_power_real": "load_mw",
    "q": "load_mvar",
    "qd": "load_mvar",
    "q_load": "load_mvar",
    "load_power_imag": "load_mvar",
    "load_power_reactive": "load_mvar",
    "gen": "generation_mw",
    "pg": "generation_mw",
    "generation_power_real": "generation_mw",
    "generation_power_imag": "generation_mvar",
    "kv": "base_kv",
    "voltage": "base_kv",
    "voltage_kv": "base_kv",
    "basekv": "base_kv",
    "type": "bus_type",
    "vm": "voltage_magnitude",
    "v": "voltage_magnitude",
    "va": "voltage_angle",
    "angle": "voltage_angle",
    "from": "from_bus_id",
    "to": "to_bus_id",
    "from_bus": "from_bus_id",
    "to_bus": "to_bus_id",
    "f": "from_bus_id",
    "t": "to_bus_id",
    "tap": "tap_ratio",
    "rating": "rating_mva",
    "mva": "rating_mva",
    "rate_a": "rating_mva",
    "id": None,
    "p_mw ": "p_mw",
    "xd": "x_pu",
    "xd_pu": "x_pu",
    "e": "internal_voltage_pu",
    "voltage_setpoint": "internal_voltage_pu",
    "qmin": "q_min_mvar",
    "qmax": "q_max_mvar",
    "q_min": "q_min_mvar",
    "q_max": "q_max_mvar",
}


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _unknown(record_type: str, where: str, key: str, errors: list[Issue]) -> None:
    suggestion = SUGGESTIONS.get(key.strip().lower()) or None
    hint = f" Did you mean '{suggestion}'?" if suggestion else ""
    errors.append(
        Issue(where, f"Unknown field '{key}' for a {record_type} record.{hint}", suggestion)
    )


def _check_fields(
    record_type: str, where: str, record: dict[str, Any], errors: list[Issue]
) -> None:
    allowed = FIELDS[record_type]
    for key in record:
        if key not in allowed:
            _unknown(record_type, where, key, errors)
    for key, required in allowed.items():
        if required and record.get(key) is None:
            errors.append(
                Issue(where, f"Missing required field '{key}' (nothing is assumed).", key)
            )


def _typed(
    record_type: str, where: str, record: dict[str, Any], errors: list[Issue]
) -> dict[str, Any]:
    """Check every value's type; a number must be a plain number (the unit is in the field name)."""
    out: dict[str, Any] = {}
    for key, value in record.items():
        if key not in FIELDS[record_type]:
            continue
        if value is None:
            continue
        if key in INTEGER_FIELDS:
            if isinstance(value, bool) or not isinstance(value, int):
                if isinstance(value, float) and value.is_integer():
                    value = int(value)
                else:
                    errors.append(Issue(where, f"'{key}' must be a whole number, got {value!r}."))
                    continue
        elif key in TEXT_FIELDS:
            if not isinstance(value, str) or not value.strip():
                errors.append(Issue(where, f"'{key}' must be a non-empty text, got {value!r}."))
                continue
            value = value.strip()
        elif not _is_number(value):
            errors.append(
                Issue(
                    where,
                    f"'{key}' must be a plain number (its unit is part of its name), got {value!r}.",
                    "Write the number only, e.g. 10.5 — not '10.5 kV'.",
                )
            )
            continue
        out[key] = value
    return out


def _to_engine_bus(
    bus: dict[str, Any], base_mva: float, warnings: list[Issue], where: str
) -> dict[str, Any]:
    angle = bus.get("voltage_angle")
    if angle is None:
        warnings.append(
            Issue(
                where,
                "'voltage_angle' not written: 0° is used as the initial voltage angle.",
                "voltage_angle",
            )
        )
        angle = 0.0
    out: dict[str, Any] = {
        "bus_id": bus["bus_id"],
        "name": bus["name"],
        "base_kv": bus["base_kv"],
        "bus_type": bus["bus_type"],
        "voltage_magnitude": bus["voltage_magnitude"],
        "voltage_angle": angle,
        "load_power_real": bus["load_mw"] / base_mva,
        "load_power_imag": bus["load_mvar"] / base_mva,
        "generation_power_real": (bus.get("generation_mw") or 0.0) / base_mva,
        "generation_power_imag": (bus.get("generation_mvar") or 0.0) / base_mva,
    }
    if bus["bus_type"] in ("slack", "pv"):
        out["voltage_setpoint"] = bus["voltage_magnitude"]
        if bus.get("q_min_mvar") is None or bus.get("q_max_mvar") is None:
            warnings.append(
                Issue(
                    where,
                    "'q_min_mvar' / 'q_max_mvar' not written: the generator has no reactive limit in this import.",
                    "q_min_mvar, q_max_mvar",
                )
            )
        else:
            out["q_min"] = bus["q_min_mvar"] / base_mva
            out["q_max"] = bus["q_max_mvar"] / base_mva
            if out["q_min"] > out["q_max"]:
                raise ValueError(f"{where}: 'q_min_mvar' is greater than 'q_max_mvar'.")
    return out


def _assemble(
    system: dict[str, Any],
    buses: list[dict[str, Any]],
    lines: list[dict[str, Any]],
    transformers: list[dict[str, Any]],
    generators: list[dict[str, Any]],
    loads: list[dict[str, Any]],
    errors: list[Issue],
    warnings: list[Issue],
) -> ImportResult:
    base_mva = system["base_mva"]
    engine_buses: list[dict[str, Any]] = []
    for bus in buses:
        where = f"bus {bus.get('bus_id')}"
        if bus.get("bus_type") not in BUS_TYPES:
            errors.append(
                Issue(
                    where,
                    f"'bus_type' must be one of {', '.join(BUS_TYPES)}, got {bus.get('bus_type')!r}.",
                )
            )
            continue
        if base_mva <= 0:
            errors.append(Issue("system", "'base_mva' must be greater than 0."))
            continue
        if bus.get("base_kv") is not None and bus["base_kv"] <= 0:
            errors.append(Issue(where, f"'base_kv' must be greater than 0, got {bus['base_kv']}."))
            continue
        if bus.get("voltage_magnitude") is not None and not 0.5 <= bus["voltage_magnitude"] <= 2.0:
            errors.append(
                Issue(
                    where,
                    f"'voltage_magnitude' must be between 0.5 and 2.0 pu, got {bus['voltage_magnitude']}.",
                )
            )
            continue
        has_generation = bus.get("generation_mw") not in (None, 0) or bus.get(
            "generation_mvar"
        ) not in (None, 0)
        if has_generation and bus.get("bus_type") == "pq":
            errors.append(
                Issue(
                    where,
                    "A 'pq' bus cannot carry generation; use 'pv' or 'slack', or write generation_mw = 0.",
                )
            )
            continue
        if bus.get("bus_type") in ("slack", "pv") and bus.get("generation_mw") is None:
            # 0 is an explicit value (the slack bus balances the network); a missing field is not
            errors.append(
                Issue(
                    where,
                    f"A '{bus['bus_type']}' bus needs 'generation_mw' (the scheduled active power).",
                    "generation_mw",
                )
            )
            continue
        try:
            engine_buses.append(_to_engine_bus(bus, base_mva, warnings, where))
        except ValueError as exc:
            errors.append(Issue(where, str(exc).split(": ", 1)[1]))

    bus_ids = [b["bus_id"] for b in engine_buses]
    for bid in sorted({b for b in bus_ids if bus_ids.count(b) > 1}):
        errors.append(Issue(f"bus {bid}", "The same 'bus_id' is used more than once."))
    known = set(bus_ids)
    slack = [b for b in engine_buses if b["bus_type"] == "slack"]
    if not slack:
        errors.append(Issue("buses", "The network must have exactly one 'slack' bus."))
    if len(slack) > 1:
        warnings.append(Issue("buses", f"{len(slack)} 'slack' buses; usually a network has one."))

    def branch(
        rows: list[dict[str, Any]],
        kind: str,
        id_field: str,
        extra_fields: Callable[[dict[str, Any]], dict[str, Any]] | None = None,
    ) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        seen: set[int] = set()
        for row in rows:
            where = f"{kind} {row.get(id_field)}"
            rid = row[id_field]
            if rid in seen:
                errors.append(Issue(where, f"The same '{id_field}' is used more than once."))
                continue
            seen.add(rid)
            bad = False
            for side in ("from_bus_id", "to_bus_id"):
                if row[side] not in known:
                    errors.append(
                        Issue(where, f"'{side}' {row[side]} is not a bus of this network.")
                    )
                    bad = True
            for key in ("r_pu", "x_pu"):
                if row.get(key) is not None and row[key] < 0:
                    errors.append(Issue(where, f"'{key}' must not be negative, got {row[key]}."))
                    bad = True
            if row.get("rating_mva") is None:
                warnings.append(
                    Issue(
                        where,
                        "'rating_mva' not written: the branch has no rating for rating-based studies.",
                        "rating_mva",
                    )
                )
            if row.get("rating_mva") is not None and row["rating_mva"] <= 0:
                errors.append(
                    Issue(where, f"'rating_mva' must be greater than 0, got {row['rating_mva']}.")
                )
                bad = True
            if bad:
                continue
            item: dict[str, Any] = {
                id_field: rid,
                "from_bus_id": row["from_bus_id"],
                "to_bus_id": row["to_bus_id"],
                "r1": row["r_pu"],
                "x1": row["x_pu"],
            }
            if row.get("name") is not None:
                item["name"] = row["name"]
            if row.get("rating_mva") is not None:
                item["rating_mva"] = row["rating_mva"]
            item.update(extra_fields(row) if extra_fields else {})
            out.append(item)
        return out

    engine_lines = branch(lines, "line", "line_id", lambda row: {"bshunt1": row["b_pu"]})
    engine_transformers = branch(
        transformers, "transformer", "transformer_id", lambda row: {"tap_ratio": row["tap_ratio"]}
    )
    for t in transformers:
        if t.get("tap_ratio") is not None and t["tap_ratio"] <= 0:
            errors.append(
                Issue(
                    f"transformer {t.get('transformer_id')}",
                    f"'tap_ratio' must be greater than 0, got {t['tap_ratio']}.",
                )
            )
    engine_transformers = [t for t in engine_transformers if t["tap_ratio"] > 0]

    engine_generators: list[dict[str, Any]] = []
    seen_gen: set[int] = set()
    for gen in generators:
        where = f"generator {gen.get('generator_id')}"
        gid = gen["generator_id"]
        if gid in seen_gen:
            errors.append(Issue(where, "The same 'generator_id' is used more than once."))
            continue
        seen_gen.add(gid)
        if gen["bus_id"] not in known:
            errors.append(Issue(where, f"'bus_id' {gen['bus_id']} is not a bus of this network."))
            continue
        if gen["x_pu"] <= 0 or gen["r_pu"] < 0:
            errors.append(
                Issue(where, "'x_pu' must be greater than 0 and 'r_pu' must not be negative.")
            )
            continue
        if not 0.5 <= gen["internal_voltage_pu"] <= 2.0:
            errors.append(
                Issue(
                    where,
                    f"'internal_voltage_pu' must be between 0.5 and 2.0 pu, got {gen['internal_voltage_pu']}.",
                )
            )
            continue
        warnings.append(
            Issue(
                where,
                "Only the positive-sequence impedance is written: the engine uses it for the negative and zero sequence too.",
            )
        )
        engine_generators.append(
            {
                "generator_id": gid,
                "bus_id": gen["bus_id"],
                "r1": gen["r_pu"],
                "x1": gen["x_pu"],
                "internal_voltage_mag": gen["internal_voltage_pu"],
                **({"name": gen["name"]} if gen.get("name") is not None else {}),
            }
        )

    engine_loads: list[dict[str, Any]] = []
    seen_load: set[int] = set()
    bus_load = {b["bus_id"]: b for b in buses}
    for load in loads:
        where = f"load {load.get('load_id')}"
        lid = load["load_id"]
        if lid in seen_load:
            errors.append(Issue(where, "The same 'load_id' is used more than once."))
            continue
        seen_load.add(lid)
        if load["bus_id"] not in known:
            errors.append(Issue(where, f"'bus_id' {load['bus_id']} is not a bus of this network."))
            continue
        if load["bus_id"] in bus_load and (
            bus_load[load["bus_id"]].get("load_mw") or bus_load[load["bus_id"]].get("load_mvar")
        ):
            errors.append(
                Issue(
                    where,
                    f"Bus {load['bus_id']} already has a load in its 'load_mw' / 'load_mvar'; define the load once.",
                )
            )
            continue
        engine_loads.append(
            {
                "load_id": lid,
                "bus_id": load["bus_id"],
                "p_mw": load["p_mw"],
                "q_mvar": load["q_mvar"],
            }
        )

    summary = {
        "name": system.get("name"),
        "base_mva": base_mva,
        "bus_count": len(engine_buses),
        "line_count": len(engine_lines),
        "transformer_count": len(engine_transformers),
        "generator_count": len(engine_generators),
        "load_count": len(engine_loads)
        + sum(1 for b in engine_buses if b["load_power_real"] or b["load_power_imag"]),
        "slack_bus_ids": [b["bus_id"] for b in slack],
        "voltage_levels_kv": sorted({b["base_kv"] for b in engine_buses}),
        "total_load_mw": round(sum(b["load_power_real"] for b in engine_buses) * base_mva, 3),
        "total_generation_mw": round(
            sum(b["generation_power_real"] for b in engine_buses) * base_mva, 3
        ),
        "buses": [
            {
                "bus_id": b["bus_id"],
                "name": b["name"],
                "base_kv": b["base_kv"],
                "bus_type": b["bus_type"],
                "voltage_magnitude": b["voltage_magnitude"],
                "load_mw": round(b["load_power_real"] * base_mva, 3),
                "load_mvar": round(b["load_power_imag"] * base_mva, 3),
                "generation_mw": round(b["generation_power_real"] * base_mva, 3),
            }
            for b in engine_buses
        ][:50],
    }
    if errors:
        return ImportResult(None, errors, warnings, summary)
    config: dict[str, Any] = {
        "base_mva": base_mva,
        "buses": engine_buses,
        "lines": engine_lines,
        "transformers": engine_transformers,
    }
    if engine_generators:
        config["generators"] = engine_generators
    if engine_loads:
        config["loads"] = engine_loads
    return ImportResult(config, errors, warnings, summary, import_hash(config))


def _canonical(value: Any) -> Any:
    """Numbers in one form: ``100`` (JSON integer) and ``100.0`` (CSV number) are the same value."""
    if isinstance(value, bool) or value is None or isinstance(value, str):
        return value
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, dict):
        return {str(k): _canonical(v) for k, v in sorted(value.items())}
    if isinstance(value, (list, tuple)):
        return [_canonical(v) for v in value]
    return str(value)


def import_hash(system_config: dict[str, Any]) -> str:
    """The fingerprint of what was previewed; the save refuses anything else."""
    canonical = json.dumps(
        _canonical(system_config), sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


# ── JSON ──────────────────────────────────────────────────────────────────────


def parse_network_json(text: str, warnings: list[Issue] | None = None) -> ImportResult:
    warnings = warnings if warnings is not None else []
    errors: list[Issue] = []
    if len(text) > MAX_FILE_CHARS:
        return ImportResult(
            None, [Issue("file", f"The file is larger than {MAX_FILE_CHARS} characters.")], warnings
        )
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        return ImportResult(
            None,
            [Issue("file", f"Invalid JSON: {exc.msg} at line {exc.lineno}, column {exc.colno}.")],
            warnings,
        )
    if not isinstance(data, dict):
        return ImportResult(
            None, [Issue("file", "The JSON file must be one object with the network.")], warnings
        )
    if data.get("format") != FORMAT:
        return ImportResult(
            None,
            [
                Issue(
                    "file",
                    f"'format' must be \"{FORMAT}\" — this is not a network import file.",
                    "format",
                )
            ],
            warnings,
        )
    allowed_top = {
        "format",
        "name",
        "base_mva",
        "buses",
        "lines",
        "transformers",
        "generators",
        "loads",
    }
    for key in data:
        if key not in allowed_top:
            errors.append(Issue("file", f"Unknown field '{key}' at the top level of the file."))
    system: dict[str, Any] = {"name": data.get("name"), "base_mva": data.get("base_mva")}
    for key, required in SYSTEM_FIELDS.items():
        if required and system.get(key) is None:
            errors.append(
                Issue("system", f"Missing required field '{key}' (nothing is assumed).", key)
            )
    if not isinstance(system.get("name"), str) or not (system.get("name") or "").strip():
        errors.append(Issue("system", "'name' must be a non-empty text."))
    if not _is_number(system.get("base_mva")):
        errors.append(Issue("system", "'base_mva' must be a plain number in MVA."))
    else:
        system["base_mva"] = float(system["base_mva"])
        if system["base_mva"] <= 0:
            errors.append(Issue("system", "'base_mva' must be greater than 0."))

    collections: dict[str, list[dict[str, Any]]] = {}
    for record_type in ("bus", "line", "transformer", "generator", "load"):
        rows = data.get("buses" if record_type == "bus" else record_type + "s")
        if rows is None:
            rows = []
        if not isinstance(rows, list):
            errors.append(Issue(record_type + "s", f"'{record_type}s' must be a list."))
            rows = []
        checked: list[dict[str, Any]] = []
        for index, row in enumerate(rows, start=1):
            if not isinstance(row, dict):
                errors.append(
                    Issue(f"{record_type} #{index}", f"Each {record_type} must be an object.")
                )
                continue
            # the location names the id the user wrote; the position is the fallback
            record_id = row.get(ID_FIELD[record_type])
            where = (
                f"{record_type} {record_id}" if record_id is not None else f"{record_type} #{index}"
            )
            _check_fields(record_type, where, row, errors)
            item = _typed(record_type, where, row, errors)
            item.update({k: v for k, v in row.items() if k in FIELDS[record_type] and v is None})
            checked.append(item)
        collections[record_type] = checked
    if not collections.get("bus"):
        errors.append(Issue("buses", "The network must have at least one bus.", "buses"))
    if errors:
        return ImportResult(None, errors, warnings)
    return _assemble(
        system,
        collections["bus"],
        collections["line"],
        collections["transformer"],
        collections["generator"],
        collections["load"],
        errors,
        warnings,
    )


# ── CSV ───────────────────────────────────────────────────────────────────────

CSV_COLUMNS = (
    "record_type",
    "base_mva",
    "name",
    "bus_id",
    "line_id",
    "transformer_id",
    "generator_id",
    "load_id",
    "bus_type",
    "base_kv",
    "voltage_magnitude",
    "voltage_angle",
    "load_mw",
    "load_mvar",
    "generation_mw",
    "generation_mvar",
    "q_min_mvar",
    "q_max_mvar",
    "from_bus_id",
    "to_bus_id",
    "r_pu",
    "x_pu",
    "b_pu",
    "tap_ratio",
    "rating_mva",
    "internal_voltage_pu",
)
COLUMN_FIELDS = set(CSV_COLUMNS) - {"record_type"}


def _csv_value(column: str, raw: str, where: str, errors: list[Issue]) -> Any:
    text = raw.strip()
    if text == "":
        return None
    if column in TEXT_FIELDS:
        return text
    try:
        number = float(text.replace(",", ".")) if "," in text and "." not in text else float(text)
    except ValueError:
        errors.append(Issue(where, f"Column '{column}' must be a number, got '{text}'."))
        return None
    if column in INTEGER_FIELDS:
        if not number.is_integer():
            errors.append(Issue(where, f"Column '{column}' must be a whole number, got '{text}'."))
            return None
        return int(number)
    return number


def parse_network_csv(text: str) -> ImportResult:
    errors: list[Issue] = []
    warnings: list[Issue] = []
    if len(text) > MAX_FILE_CHARS:
        return ImportResult(
            None, [Issue("file", f"The file is larger than {MAX_FILE_CHARS} characters.")], warnings
        )
    reader = csv.DictReader(io.StringIO(text))
    columns = [c.strip() for c in (reader.fieldnames or [])]
    if not columns or "record_type" not in columns:
        return ImportResult(
            None,
            [
                Issue(
                    "file",
                    "The CSV must start with a header row whose first column is 'record_type'.",
                )
            ],
            warnings,
        )
    for column in columns:
        if column != "record_type" and column not in COLUMN_FIELDS:
            _unknown("CSV header", "header", column, errors)
    rows_by_type: dict[str, list[dict[str, Any]]] = {t: [] for t in RECORD_TYPES}
    system_rows = 0
    for line_no, row in enumerate(reader, start=2):
        where = f"row {line_no}"
        record_type = (row.get("record_type") or "").strip().lower()
        if not record_type:
            errors.append(Issue(where, "'record_type' is empty."))
            continue
        if record_type not in RECORD_TYPES:
            errors.append(
                Issue(
                    where,
                    f"'record_type' must be one of {', '.join(RECORD_TYPES)}, got '{record_type}'.",
                )
            )
            continue
        record: dict[str, Any] = {}
        for column in columns:
            if column == "record_type":
                continue
            value = _csv_value(column, row.get(column) or "", where, errors)
            if value is not None:
                record[column] = value
        if record_type == "system":
            system_rows += 1
            rows_by_type["system"].append(dict(record))
            system = {k: record.get(k) for k in SYSTEM_FIELDS}
            for key, required in SYSTEM_FIELDS.items():
                if required and system.get(key) is None:
                    errors.append(
                        Issue(
                            where, f"Missing '{key}' on the system row (nothing is assumed).", key
                        )
                    )
            continue
        allowed = FIELDS[record_type]
        for key in record:
            if key not in allowed:
                _unknown(record_type, where, key, errors)
        for key, required in allowed.items():
            if required and record.get(key) is None:
                errors.append(
                    Issue(
                        where,
                        f"Missing required column '{key}' for a {record_type} record (nothing is assumed).",
                        key,
                    )
                )
        rows_by_type[record_type].append({**{k: None for k in allowed}, **record})
    if system_rows == 0:
        errors.append(
            Issue(
                "file",
                "The CSV needs exactly one row with record_type 'system' carrying 'name' and 'base_mva'.",
            )
        )
    if system_rows > 1:
        errors.append(
            Issue("file", f"{system_rows} rows with record_type 'system'; exactly one is allowed.")
        )
    if errors:
        return ImportResult(None, errors, warnings)
    first_system = rows_by_type["system"][0] if rows_by_type["system"] else {}
    system = {"name": first_system.get("name"), "base_mva": first_system.get("base_mva")}
    if not isinstance(system.get("name"), str) or not (system.get("name") or "").strip():
        errors.append(Issue("system", "'name' must be a non-empty text."))
    if not _is_number(system.get("base_mva")) or system["base_mva"] <= 0:
        errors.append(Issue("system", "'base_mva' must be a number greater than 0."))
    if errors or not rows_by_type["bus"]:
        if not rows_by_type["bus"]:
            errors.append(Issue("buses", "The network must have at least one bus."))
        return ImportResult(None, errors, warnings)
    return _assemble(
        system,
        rows_by_type["bus"],
        rows_by_type["line"],
        rows_by_type["transformer"],
        rows_by_type["generator"],
        rows_by_type["load"],
        errors,
        warnings,
    )


FORMATS: tuple[str, ...] = ("json", "csv")


def parse_network(format_name: str, content: str) -> ImportResult:
    fmt = str(format_name or "").strip().lower()
    if fmt == "json":
        return parse_network_json(content)
    if fmt == "csv":
        return parse_network_csv(content)
    return ImportResult(None, [Issue("file", f"'format' must be one of {', '.join(FORMATS)}.")])
