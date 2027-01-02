# Network import (JSON / CSV)

Launch phase 1, item 2. A network is imported into a project from the interface
(`/advanced/projects/<project id>/import`, also reachable from the **Import network** button on
the Projects page) in three steps:

1. **Source** — choose a `.json` or `.csv` file written in the template below, load the
   template or the IEEE 9-bus example, or paste the content and select its format.
2. **Preview** — the service parses the file strictly and answers with the network summary
   (buses, lines, transformers, slack bus, voltage levels, load and generation), every
   **error** with its record and a suggestion, every **warning**, and the fingerprint of the
   network it showed.
3. **Approval and save** — the approval checkbox names the project; **Save the approved
   network** sends the content together with the preview's fingerprint. The server refuses
   a save without the approval (428), content other than the previewed one (409) and an
   invalid network (422). Only the project owner or an administrator can reach the endpoints.

Nothing is filled in on the user's behalf: a missing field is reported, never defaulted.

## Template files

| File | Use |
|---|---|
| `ui/public/templates/network_template.json` | Two-bus template (JSON) |
| `ui/public/templates/network_template.csv` | The same template (CSV) |
| `ui/public/templates/ieee9_bus.json` | IEEE 9-bus WSCC benchmark (Anderson & Fouad data) |
| `ui/public/templates/ieee9_bus.csv` | The same example (CSV) — identical network, identical fingerprint |

The example reproduces the published load-flow voltages of the IEEE 9-bus system with the
benchmark's own criterion (`tests/test_network_import.py`, maximum error 0.04 % ≤ 0.05 %).

## Format `etap-network-import/1`

Every field carries its unit in its name. A number is a plain number (`10.5`, never
`10.5 kV`); a boolean, `NaN` or `Infinity` is refused. Unknown fields are refused with a
suggestion when a close name exists (`x` → `x_pu`, `pd` → `load_mw`, `kv` → `base_kv`).

### Top level (JSON)

| Key | Required | Meaning |
|---|---|---|
| `format` | yes | Must be `etap-network-import/1` |
| `name` | yes | Network name |
| `base_mva` | yes | System base (MVA), > 0 |
| `buses` | yes | At least one bus, exactly one `slack` bus (more is announced as a warning) |
| `lines` | no | Lines |
| `transformers` | no | Two-winding transformers |
| `generators` | no | Machine data (see below) |
| `loads` | no | Loads defined separately from the bus (a bus whose `load_mw`/`load_mvar` is written must not appear again here) |

### Records

| Record | Required fields | Optional fields |
|---|---|---|
| bus | `bus_id`, `name`, `base_kv`, `bus_type` (`slack`, `pv`, `pq`), `voltage_magnitude` (pu, initial value / setpoint), `load_mw`, `load_mvar`; `generation_mw`, `generation_mvar` for a `pv` or `slack` bus | `voltage_angle` (degrees; a missing angle is announced), `q_min_mvar`, `q_max_mvar` (a `slack`/`pv` bus without limits is announced) |
| line | `line_id`, `from_bus_id`, `to_bus_id`, `r_pu`, `x_pu`, `b_pu` | `name`, `rating_mva` (a missing rating is announced) |
| transformer | `transformer_id`, `from_bus_id`, `to_bus_id`, `r_pu`, `x_pu`, `tap_ratio` | `name`, `rating_mva` |
| generator | `generator_id`, `bus_id`, `r_pu`, `x_pu`, `internal_voltage_pu` | `name` |
| load | `load_id`, `bus_id`, `p_mw`, `q_mvar` | `name` |

Rules checked before anything is saved: a `pq` bus cannot carry generation (use `pv` or
`slack`, or write `generation_mw: 0`); a `pv`/`slack` bus needs `generation_mw` written
(`0` is an explicit value — the slack bus balances the network); a branch must reference
buses of the network; ids are unique; `q_min_mvar ≤ q_max_mvar`; `base_kv > 0`.

### Units and conversion

`load_mw`, `load_mvar`, `generation_mw`, `generation_mvar`, `q_min_mvar`, `q_max_mvar`,
`p_mw`, `q_mvar` are MW / Mvar and are divided by `base_mva` when saved; `r_pu`, `x_pu`,
`b_pu`, `tap_ratio`, `voltage_magnitude`, `voltage_angle`, `internal_voltage_pu` are used as
written; `base_kv` is kV; `rating_mva` is MVA.

### Saved form

The saved `Project.system_config` uses the engine's own keys (`load_power_real`,
`generation_power_real`, `voltage_setpoint`, `q_min`, `q_max`, `bshunt1`, …) in per unit, so
the studies the chat and the Studies page run on the project read it unchanged.

### CSV

One header row with the columns of the template files (`record_type` first), then one row per
record: exactly one `system` row (`name`, `base_mva`), `bus` rows, `line` rows,
`transformer`, `generator` and `load` rows. Empty cells mean "not written" (the same
announcements as the JSON). A quoted decimal comma (`"100,0"`) is a number; an unquoted comma
splits the row.

## API

| Endpoint | Body | Answer |
|---|---|---|
| `POST /api/v1/projects/{id}/network/preview` | `{"format": "json" \| "csv", "content": "..."}` | `valid`, `errors[]` (`where`, `message`, `suggestion`), `warnings[]`, `summary`, `import_hash`, `system_config` |
| `POST /api/v1/projects/{id}/network/commit` | the same plus `import_hash` and `approved: true` | `saved`, `project_id`, `import_hash`, `summary`; 428 / 409 / 422 as described above |

`import_hash` is the SHA-256 of the canonical saved form (key order and number spelling do
not matter), so the JSON and CSV files of one network share it.

## Machine data and the studies

The `generators` block carries machine impedances (`r_pu`, `x_pu` on the system base,
`internal_voltage_pu`) as written by the user. The IEEE 9-bus example does not include them:
the published benchmark voltages do not depend on them, and the repository holds no
published machine reactances for this system — none are invented. The load-flow and
short-circuit studies treat the network as written (the slack bus as the source).
