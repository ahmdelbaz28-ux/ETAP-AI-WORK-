"""tests/test_network_import.py — network import from the interface (launch phase 1, item 2).

JSON and CSV in the published template are parsed strictly: every missing, unknown or
unit-carrying field is reported with its location, nothing is defaulted, the preview returns
the fingerprint of what it showed, and the save needs an explicit approval of that same
content. The IEEE 9-bus example reproduces the published load-flow voltages.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from services.network_import import (
    import_hash,
    parse_network,
    parse_network_csv,
    parse_network_json,
)

TEMPLATES = Path(__file__).resolve().parents[1] / "ui" / "public" / "templates"
IEEE9_JSON = (TEMPLATES / "ieee9_bus.json").read_text(encoding="utf-8")
IEEE9_CSV = (TEMPLATES / "ieee9_bus.csv").read_text(encoding="utf-8")
TEMPLATE_JSON = (TEMPLATES / "network_template.json").read_text(encoding="utf-8")
TEMPLATE_CSV = (TEMPLATES / "network_template.csv").read_text(encoding="utf-8")


def _example() -> dict:
    return json.loads(IEEE9_JSON)


def _errors(result) -> list[str]:
    return [f"{e.where}: {e.message}" for e in result.errors]


def _single_bus_network(**overrides) -> dict:
    network = json.loads(TEMPLATE_JSON)
    network["buses"][0].update(overrides)
    return network


# ── the published files ──────────────────────────────────────────────────────


def test_the_template_files_are_valid_in_both_formats():
    for text, parser in ((TEMPLATE_JSON, parse_network_json), (TEMPLATE_CSV, parse_network_csv)):
        result = parser(text)
        assert result.valid, _errors(result)


def test_the_csv_and_json_examples_describe_the_same_network():
    from_csv = parse_network_csv(IEEE9_CSV)
    from_json = parse_network_json(IEEE9_JSON)
    assert from_csv.valid and from_json.valid
    assert from_csv.import_hash == from_json.import_hash
    assert from_csv.system_config == from_json.system_config


def test_the_ieee9_example_reproduces_the_published_voltages():
    """The example imported through the service builds the engine system whose load flow matches
    the published IEEE 9-bus voltages with the benchmark's own criterion (max error 0.05 %)."""
    from core_model.specs import SystemSpec
    from engine.benchmarks.ieee_cases import IEEE_9BUS_BENCHMARK_VOLTAGES
    from load_flow.solver import LoadFlowSolver
    from services.study_service import _build_system_from_spec

    result = parse_network_json(IEEE9_JSON)
    assert result.valid, _errors(result)
    solver = LoadFlowSolver(
        _build_system_from_spec(SystemSpec.model_validate(result.system_config))
    )
    assert solver.solve(max_iter=50, tol=1e-5) is True
    worst = 0.0
    for bus_id, expected in IEEE_9BUS_BENCHMARK_VOLTAGES.items():
        actual = round(float(abs(solver.V[solver.bus_index[bus_id]])), 4)
        worst = max(worst, abs(actual - expected) / expected * 100.0)
    assert worst <= 0.05, worst


def test_the_summary_counts_what_was_imported():
    summary = parse_network_json(IEEE9_JSON).summary
    assert (
        summary["bus_count"] == 9
        and summary["line_count"] == 6
        and summary["transformer_count"] == 3
    )
    assert summary["slack_bus_ids"] == [1]
    assert summary["total_load_mw"] == 315.0 and summary["total_generation_mw"] == 248.0
    assert summary["voltage_levels_kv"] == [13.8, 16.5, 18.0, 230.0]


# ── nothing is guessed: every problem is located and explained ───────────────


def test_a_missing_required_field_is_located():
    network = _single_bus_network()
    del network["buses"][1]["base_kv"]
    result = parse_network_json(json.dumps(network))
    assert not result.valid and result.system_config is None
    assert any(e.where == "bus 2" and "base_kv" in e.message for e in result.errors), _errors(
        result
    )


def test_an_unknown_field_is_refused_with_a_suggestion():
    network = _single_bus_network()
    network["lines"][0]["x"] = network["lines"][0].pop("x_pu")
    result = parse_network_json(json.dumps(network))
    assert not result.valid
    error = next(e for e in result.errors if e.where == "line 1")
    assert "'x'" in error.message and error.suggestion == "x_pu"


def test_a_value_with_a_unit_is_refused_not_parsed():
    network = _single_bus_network()
    network["buses"][1]["load_mw"] = "40 MW"
    result = parse_network_json(json.dumps(network))
    assert not result.valid
    assert any(e.where == "bus 2" and "plain number" in e.message for e in result.errors), _errors(
        result
    )


def test_a_boolean_is_not_a_number():
    network = _single_bus_network()
    network["lines"][0]["r_pu"] = True
    result = parse_network_json(json.dumps(network))
    assert not result.valid
    assert any(e.where == "line 1" and "r_pu" in e.message for e in result.errors)


def test_non_finite_numbers_are_refused():
    text = TEMPLATE_JSON.replace('"base_mva": 100.0', '"base_mva": NaN')
    result = parse_network_json(text)
    assert not result.valid
    assert any(e.where == "system" for e in result.errors), _errors(result)


def test_a_pq_bus_cannot_carry_generation():
    result = parse_network_json(
        json.dumps(_single_bus_network(load_mw=10, generation_mw=5, bus_type="pq"))
    )
    assert not result.valid
    assert any("pq" in e.message and e.where == "bus 1" for e in result.errors)


def test_a_pv_bus_without_generation_is_refused():
    result = parse_network_json(json.dumps(_single_bus_network(bus_type="pv", generation_mw=None)))
    assert not result.valid
    assert any(e.where == "bus 1" and "generation_mw" in e.message for e in result.errors)


def test_an_explicit_zero_generation_on_the_slack_bus_is_a_value():
    """The slack bus balances the network: generation_mw = 0 is written, not assumed."""
    network = _single_bus_network(generation_mw=0, generation_mvar=0)
    result = parse_network_json(json.dumps(network))
    assert result.valid, _errors(result)
    assert result.system_config["buses"][0]["generation_power_real"] == 0.0


def test_a_branch_to_an_unknown_bus_is_located():
    network = _example()
    network["lines"][0]["to_bus_id"] = 99
    result = parse_network_json(json.dumps(network))
    assert not result.valid
    assert any(e.where == "line 1" and "99" in e.message for e in result.errors)


def test_a_duplicate_bus_id_is_refused():
    network = _example()
    network["buses"].append({**network["buses"][3], "bus_id": 4, "name": "again"})
    result = parse_network_json(json.dumps(network))
    assert not result.valid
    assert any("bus 4" in e.where and "more than once" in e.message for e in result.errors)


def test_a_network_without_a_slack_bus_is_refused():
    network = _example()
    network["buses"][0]["bus_type"] = "pv"
    result = parse_network_json(json.dumps(network))
    assert not result.valid
    assert any("exactly one 'slack'" in e.message for e in result.errors)


def test_two_slack_buses_are_announced_as_a_warning():
    """The solver accepts several slack buses; the user is told, nothing is silently changed."""
    network = _example()
    network["buses"][1]["bus_type"] = "slack"
    result = parse_network_json(json.dumps(network))
    assert result.valid, _errors(result)
    assert any(w.where == "buses" and "2 'slack' buses" in w.message for w in result.warnings)


def test_reactive_limits_in_the_wrong_order_are_refused():
    result = parse_network_json(json.dumps(_single_bus_network(q_min_mvar=150, q_max_mvar=-50)))
    assert not result.valid
    assert any(
        e.where == "bus 1" and "q_min_mvar" in e.message and "q_max_mvar" in e.message
        for e in result.errors
    )


def test_a_non_positive_base_is_refused():
    result = parse_network_json(json.dumps(_single_bus_network(base_kv=0)))
    assert not result.valid
    assert any(e.where == "bus 1" and "base_kv" in e.message for e in result.errors)
    text = TEMPLATE_JSON.replace('"base_mva": 100.0', '"base_mva": -5')
    assert any(
        e.where == "system" and "base_mva" in e.message for e in parse_network_json(text).errors
    )


def test_megawatts_are_converted_to_per_unit_on_the_system_base():
    result = parse_network_json(json.dumps(_single_bus_network(load_mw=40, load_mvar=12)))
    bus = result.system_config["buses"][0]
    assert bus["load_power_real"] == pytest.approx(0.4) and bus["load_power_imag"] == pytest.approx(
        0.12
    )


def test_an_unknown_top_level_key_is_refused():
    result = parse_network_json(
        '{"format": "etap-network-import/1", "name": "x", "base_mva": 100, "buses": [], "switches": []}'
    )
    assert not result.valid
    assert any("switches" in e.message for e in result.errors)


def test_the_format_key_is_required():
    result = parse_network_json(json.dumps({"name": "x", "base_mva": 100, "buses": []}))
    assert not result.valid
    assert any("'format'" in e.message for e in result.errors)


def test_malformed_json_is_reported_not_raised():
    result = parse_network_json("{not json")
    assert not result.valid and result.errors and result.errors[0].where == "file"


def test_an_oversized_file_is_refused_before_parsing():
    from services.network_import import MAX_FILE_CHARS

    result = parse_network_json("{" + '"x": "' + "a" * MAX_FILE_CHARS + '"}')
    assert not result.valid
    assert "larger than" in result.errors[0].message


def test_an_unknown_format_name_is_refused():
    assert parse_network("xml", "<network/>").errors[0].where == "file"


def test_a_load_defined_twice_is_refused():
    network = _example()
    network["loads"] = [{"load_id": 1, "bus_id": 5, "p_mw": 1, "q_mvar": 0}]
    result = parse_network_json(json.dumps(network))
    assert not result.valid
    assert any(e.where == "load 1" and "Bus 5" in e.message for e in result.errors)


# ── CSV ──────────────────────────────────────────────────────────────────────


def test_a_csv_without_the_record_type_column_is_refused():
    result = parse_network_csv("bus_id,name\n1,Slack\n")
    assert not result.valid and "record_type" in result.errors[0].message


def test_a_csv_needs_exactly_one_system_row():
    header, *data = IEEE9_CSV.splitlines()
    rows = [line for line in data if not line.startswith("system,")]
    without = parse_network_csv("\n".join([header, *rows]))
    assert not without.valid and any("system" in e.message for e in without.errors)
    system_row = next(line for line in IEEE9_CSV.splitlines() if line.startswith("system,"))
    twice = parse_network_csv("\n".join([header, system_row, system_row, *rows]))
    assert not twice.valid and any("exactly one" in e.message for e in twice.errors)


def test_a_csv_column_with_text_in_a_number_field_is_located():
    lines = IEEE9_CSV.splitlines()
    header = lines[0].split(",")
    idx = header.index("x_pu")
    first_line_row = next(i for i, line in enumerate(lines) if line.startswith("line,"))
    cells = lines[first_line_row].split(",")
    cells[idx] = "0.085 ohm"
    lines[first_line_row] = ",".join(cells)
    result = parse_network_csv("\n".join(lines))
    assert not result.valid
    assert any(
        e.where == f"row {first_line_row + 1}" and "x_pu" in e.message for e in result.errors
    )


def test_a_csv_number_with_a_decimal_comma_is_a_number():
    lines = IEEE9_CSV.splitlines()
    idx = lines[0].split(",").index("base_mva")
    cells = lines[1].split(",")
    cells[idx] = '"100,0"'  # a quoted field: an unquoted comma would split the row
    lines[1] = ",".join(cells)
    result = parse_network_csv("\n".join(lines))
    assert result.valid, _errors(result)
    assert result.import_hash == parse_network_csv(IEEE9_CSV).import_hash


# ── the fingerprint ──────────────────────────────────────────────────────────


def test_the_fingerprint_ignores_key_order_and_number_spelling():
    network = _example()
    reordered = {k: network[k] for k in reversed(list(network))}
    reordered["base_mva"] = 100
    assert import_hash(reordered) == import_hash(network)


def test_the_fingerprint_changes_with_any_value():
    network = _example()
    changed = copy.deepcopy(network)
    changed["lines"][0]["x_pu"] += 0.001
    assert import_hash(changed) != import_hash(network)


# ── the API: preview, approval, save ─────────────────────────────────────────


def _project(client, headers) -> str:
    resp = client.post(
        "/api/v1/projects",
        headers=headers,
        json={"name": "import test", "description": "network import"},
    )
    assert resp.status_code == 201, resp.text
    return resp.json()["id"]


def test_preview_returns_the_network_its_summary_and_its_fingerprint(client, auth_headers):
    project_id = _project(client, auth_headers)
    resp = client.post(
        f"/api/v1/projects/{project_id}/network/preview",
        headers=auth_headers,
        json={"format": "json", "content": IEEE9_JSON},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["valid"] is True and body["errors"] == []
    assert body["summary"]["bus_count"] == 9 and len(body["system_config"]["buses"]) == 9
    assert len(body["import_hash"]) == 64
    # a preview stores nothing
    assert (
        client.get(f"/api/v1/projects/{project_id}", headers=auth_headers).json()["system_config"]
        is None
    )


def test_preview_reports_errors_without_saving(client, auth_headers):
    project_id = _project(client, auth_headers)
    broken = IEEE9_JSON.replace(
        '"base_kv": 230.0, "bus_type": "pq"', '"base_kv": "230 kV", "bus_type": "pq"', 1
    )
    resp = client.post(
        f"/api/v1/projects/{project_id}/network/preview",
        headers=auth_headers,
        json={"format": "json", "content": broken},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["valid"] is False and body["system_config"] is None
    assert any(e["where"] == "bus 4" and "base_kv" in e["message"] for e in body["errors"]), body[
        "errors"
    ]
    assert (
        client.get(f"/api/v1/projects/{project_id}", headers=auth_headers).json()["system_config"]
        is None
    )


def test_an_unknown_format_is_a_request_error(client, auth_headers):
    project_id = _project(client, auth_headers)
    resp = client.post(
        f"/api/v1/projects/{project_id}/network/preview",
        headers=auth_headers,
        json={"format": "xml", "content": "<x/>"},
    )
    assert resp.status_code == 422, resp.text


def test_the_save_needs_the_approval(client, auth_headers):
    project_id = _project(client, auth_headers)
    preview = client.post(
        f"/api/v1/projects/{project_id}/network/preview",
        headers=auth_headers,
        json={"format": "csv", "content": IEEE9_CSV},
    ).json()
    resp = client.post(
        f"/api/v1/projects/{project_id}/network/commit",
        headers=auth_headers,
        json={
            "format": "csv",
            "content": IEEE9_CSV,
            "import_hash": preview["import_hash"],
            "approved": False,
        },
    )
    assert resp.status_code == 428, resp.text
    assert (
        client.get(f"/api/v1/projects/{project_id}", headers=auth_headers).json()["system_config"]
        is None
    )


def test_the_save_refuses_content_other_than_the_preview(client, auth_headers):
    project_id = _project(client, auth_headers)
    preview = client.post(
        f"/api/v1/projects/{project_id}/network/preview",
        headers=auth_headers,
        json={"format": "json", "content": IEEE9_JSON},
    ).json()
    changed = IEEE9_JSON.replace('"load_mw": 125', '"load_mw": 130')
    resp = client.post(
        f"/api/v1/projects/{project_id}/network/commit",
        headers=auth_headers,
        json={
            "format": "json",
            "content": changed,
            "import_hash": preview["import_hash"],
            "approved": True,
        },
    )
    assert resp.status_code == 409, resp.text
    assert (
        client.get(f"/api/v1/projects/{project_id}", headers=auth_headers).json()["system_config"]
        is None
    )


def test_the_save_refuses_an_invalid_network_with_its_errors(client, auth_headers):
    project_id = _project(client, auth_headers)
    broken = IEEE9_JSON.replace('"bus_type": "slack"', '"bus_type": "pv"')
    resp = client.post(
        f"/api/v1/projects/{project_id}/network/commit",
        headers=auth_headers,
        json={"format": "json", "content": broken, "import_hash": "0" * 64, "approved": True},
    )
    assert resp.status_code == 422, resp.text
    assert any("exactly one 'slack'" in e["message"] for e in resp.json()["detail"]["errors"])


def test_the_approved_save_writes_the_previewed_network(client, auth_headers):
    project_id = _project(client, auth_headers)
    preview = client.post(
        f"/api/v1/projects/{project_id}/network/preview",
        headers=auth_headers,
        json={"format": "json", "content": IEEE9_JSON},
    ).json()
    resp = client.post(
        f"/api/v1/projects/{project_id}/network/commit",
        headers=auth_headers,
        json={
            "format": "csv",
            "content": IEEE9_CSV,
            "import_hash": preview["import_hash"],
            "approved": True,
        },
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert (
        body["saved"] is True
        and body["project_id"] == project_id
        and body["import_hash"] == preview["import_hash"]
    )
    stored = client.get(f"/api/v1/projects/{project_id}", headers=auth_headers).json()[
        "system_config"
    ]
    assert stored == preview["system_config"]
    # the stored network runs a load flow through the studies API
    run = client.post(
        "/api/v1/studies/run",
        headers=auth_headers,
        json={"study_type": "load_flow", "system": stored},
    )
    assert run.status_code == 200, run.text


def test_another_user_cannot_preview_or_save_into_the_project(client, auth_headers, viewer_headers):
    project_id = _project(client, auth_headers)
    preview = client.post(
        f"/api/v1/projects/{project_id}/network/preview",
        headers=auth_headers,
        json={"format": "json", "content": IEEE9_JSON},
    ).json()
    resp = client.post(
        f"/api/v1/projects/{project_id}/network/preview",
        headers=viewer_headers,
        json={"format": "json", "content": IEEE9_JSON},
    )
    assert resp.status_code == 404, resp.text
    resp = client.post(
        f"/api/v1/projects/{project_id}/network/commit",
        headers=viewer_headers,
        json={
            "format": "json",
            "content": IEEE9_JSON,
            "import_hash": preview["import_hash"],
            "approved": True,
        },
    )
    assert resp.status_code == 404, resp.text
    assert (
        client.get(f"/api/v1/projects/{project_id}", headers=auth_headers).json()["system_config"]
        is None
    )


def test_an_unauthenticated_call_is_refused(client):
    resp = client.post(
        "/api/v1/projects/x/network/preview", json={"format": "json", "content": IEEE9_JSON}
    )
    assert resp.status_code in (401, 403), resp.text


# ── machine data and separately defined loads ───────────────────────────────


def _network_with_machines() -> dict:
    network = json.loads(TEMPLATE_JSON)
    # the load of bus 2 is defined once, in the loads block instead of the bus row
    network["buses"][1]["load_mw"] = 0
    network["buses"][1]["load_mvar"] = 0
    network["generators"] = [
        {
            "generator_id": 1,
            "name": "G1",
            "bus_id": 1,
            "r_pu": 0.0,
            "x_pu": 0.12,
            "internal_voltage_pu": 1.0,
        }
    ]
    network["loads"] = [{"load_id": 1, "name": "L2", "bus_id": 2, "p_mw": 5, "q_mvar": 1}]
    return network


def test_machine_data_and_a_separate_load_are_imported_and_announced():
    result = parse_network_json(json.dumps(_network_with_machines()))
    assert result.valid, _errors(result)
    assert result.system_config["generators"][0]["x1"] == pytest.approx(0.12)
    assert result.system_config["generators"][0]["internal_voltage_mag"] == pytest.approx(1.0)
    assert result.system_config["loads"] == [
        {"load_id": 1, "bus_id": 2, "p_mw": 5.0, "q_mvar": 1.0}
    ]
    assert result.summary["generator_count"] == 1 and result.summary["load_count"] == 1
    assert any("positive-sequence" in w.message for w in result.warnings)


def test_machine_data_with_a_duplicate_id_an_unknown_bus_or_an_impedance_out_of_range_is_refused():
    base = _network_with_machines()
    duplicate = copy.deepcopy(base)
    duplicate["generators"].append({**duplicate["generators"][0]})
    result = parse_network_json(json.dumps(duplicate))
    assert any(e.where == "generator 1" and "more than once" in e.message for e in result.errors)

    unknown_bus = copy.deepcopy(base)
    unknown_bus["generators"][0]["bus_id"] = 9
    result = parse_network_json(json.dumps(unknown_bus))
    assert any(e.where == "generator 1" and "not a bus" in e.message for e in result.errors)

    for field, value in (("x_pu", 0.0), ("r_pu", -0.1), ("internal_voltage_pu", 3.0)):
        broken = copy.deepcopy(base)
        broken["generators"][0][field] = value
        result = parse_network_json(json.dumps(broken))
        assert not result.valid and any(e.where == "generator 1" for e in result.errors), (
            field,
            value,
            _errors(result),
        )


def test_a_bus_type_or_a_voltage_out_of_range_is_refused():
    result = parse_network_json(json.dumps(_single_bus_network(bus_type="swing")))
    assert not result.valid and any("bus_type" in e.message for e in result.errors)
    result = parse_network_json(json.dumps(_single_bus_network(voltage_magnitude=5.0)))
    assert not result.valid and any(
        "voltage_magnitude" in e.message and "0.5 and 2.0" in e.message for e in result.errors
    )


def test_a_missing_voltage_angle_is_announced_not_guessed_silently():
    network = _single_bus_network()
    del network["buses"][0]["voltage_angle"]
    result = parse_network_json(json.dumps(network))
    assert result.valid
    assert any(
        w.where == "bus 1" and "voltage_angle" in w.message and w.suggestion == "voltage_angle"
        for w in result.warnings
    )
    assert result.system_config["buses"][0]["voltage_angle"] == 0.0


def test_a_csv_with_a_text_in_a_number_cell_an_unknown_column_or_a_bad_record_type_is_refused():
    lines = IEEE9_CSV.splitlines()
    header = lines[0].split(",")
    idx = header.index("base_kv")
    row = next(i for i, line in enumerate(lines) if line.startswith("bus,"))
    cells = lines[row].split(",")
    cells[idx] = "sixteen"
    lines[row] = ",".join(cells)
    result = parse_network_csv("\n".join(lines))
    assert any(e.where == f"row {row + 1}" and "base_kv" in e.message for e in result.errors)

    with_unknown_column = [lines[0] + ",switches", *lines[1:]]
    result = parse_network_csv("\n".join(with_unknown_column))
    assert any(e.where == "header" and "switches" in e.message for e in result.errors)

    bad_type = [lines[0], "switch,100.0,x", *lines[2:]]
    result = parse_network_csv("\n".join(bad_type))
    assert any(
        e.where == "row 2" and "'record_type'" in e.message and "switch" in e.message
        for e in result.errors
    )

    empty_type = [lines[0], ",100.0,x", *lines[2:]]
    result = parse_network_csv("\n".join(empty_type))
    assert any(e.where == "row 2" and "'record_type' is empty" in e.message for e in result.errors)


def test_a_csv_with_a_missing_system_name_or_base_is_refused():
    lines = IEEE9_CSV.splitlines()
    cells = lines[1].split(",")
    cells[1] = ""
    lines[1] = ",".join(cells)
    result = parse_network_csv("\n".join(lines))
    assert not result.valid and any(e.where == "row 2" for e in result.errors)


def test_a_record_that_is_not_an_object_is_refused():
    result = parse_network_json(
        '{"format": "etap-network-import/1", "name": "x", "base_mva": 100, "buses": [1, 2]}'
    )
    assert not result.valid
    assert any(e.where == "bus #1" and "must be an object" in e.message for e in result.errors)


def test_a_project_id_without_a_stored_network_is_refused_on_save(client, auth_headers):
    """The built-in benchmark ids have no project row: nothing can be saved into them."""
    preview = parse_network_json(IEEE9_JSON)
    resp = client.post(
        "/api/v1/projects/ieee-9bus/network/commit",
        headers=auth_headers,
        json={
            "format": "json",
            "content": IEEE9_JSON,
            "import_hash": preview.import_hash,
            "approved": True,
        },
    )
    assert resp.status_code == 404, resp.text
