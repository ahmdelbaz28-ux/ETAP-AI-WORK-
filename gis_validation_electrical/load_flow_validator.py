from __future__ import annotations

from dataclasses import dataclass

from gis_validation_electrical.electrical_model import ElectricalModel


@dataclass(frozen=True)
class LoadFlowIssue:
    issue_type: str  # e.g. "voltage_propagation_inconsistent"
    affected_assets: list[str]
    details: dict[str, object]


def _init_node_voltage(nid: str) -> float:
    """Compute a deterministic initial voltage within [0.9, 1.0] pu from node id."""
    h = 0
    for ch in nid:
        h = (h * 17 + ord(ch)) & 0xFFFFFFFF
    return 0.9 + (h % 2000) / 20000.0


def _propagate_component_voltages(
    model: ElectricalModel, start_nid: str, volt: dict[str, float]
) -> None:
    """Propagate simplified resistive voltage drops across a connected component via BFS."""
    volt[start_nid] = _init_node_voltage(start_nid)
    frontier: list[str] = [start_nid]
    while frontier:
        cur = frontier.pop(0)
        cur_v = volt[cur]
        for e in model.edges.values():
            if e.from_node != cur and e.to_node != cur:
                continue
            nb = e.to_node if e.from_node == cur else e.from_node
            if nb not in volt:
                drop_pu = min(0.2, e.impedance_ohm / 50.0)
                volt[nb] = max(0.0, cur_v - drop_pu)
                frontier.append(nb)


def _compute_deterministic_voltages(model: ElectricalModel) -> dict[str, float]:
    """
    Simplified deterministic "voltage propagation" model:
    - Substation node voltage initialized deterministically (based on node_id)
    - Each edge drops voltage proportional to impedance_ohm
    - This is NOT a power-flow solver; it's an invariant checker.
    """
    if not model.nodes:
        return {}

    volt: dict[str, float] = {}
    for nid in model.nodes:
        if nid not in volt:
            _propagate_component_voltages(model, nid, volt)
    return volt


def validate_load_flow(model: ElectricalModel) -> tuple[bool, list[LoadFlowIssue]]:
    """
    Deterministic simplified load-flow validation:
    - Voltage propagation consistency: edge endpoints must not violate bounded drop constraints.
    - Feeder continuity under electrical rules: nodes connected by edges must remain within
      plausible voltage range.
    """
    if not model.edges or not model.nodes:
        return True, []

    volt = _compute_deterministic_voltages(model)

    issues: list[LoadFlowIssue] = []

    for e in model.edges.values():
        v_from = volt.get(e.from_node)
        v_to = volt.get(e.to_node)
        if v_from is None or v_to is None:
            continue

        # Bound drop - since deterministic, a too-large impedance causes inconsistent propagation.
        drop = v_from - v_to
        if drop < 0:
            # Voltage increase along a purely resistive drop model is invalid.
            issues.append(
                LoadFlowIssue(
                    issue_type="voltage_propagation_direction_inconsistent",
                    affected_assets=list(e.asset_ids),
                    details={"edge_id": e.edge_id, "v_from": v_from, "v_to": v_to},
                ),
            )
            continue

        if drop > 0.25:
            issues.append(
                LoadFlowIssue(
                    issue_type="voltage_propagation_inconsistent",
                    affected_assets=list(e.asset_ids),
                    details={
                        "edge_id": e.edge_id,
                        "impedance_ohm": e.impedance_ohm,
                        "drop_pu": drop,
                    },
                ),
            )

        # Voltage plausibility bounds
        if v_to < 0.7 or v_to > 1.3:
            issues.append(
                LoadFlowIssue(
                    issue_type="voltage_out_of_bounds",
                    affected_assets=list(e.asset_ids),
                    details={"node_id": e.to_node, "v_pu": v_to},
                ),
            )

    ok = len(issues) == 0
    return ok, issues
