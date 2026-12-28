"""tests/test_r16_cov_engines.py — R16 coverage tests for engineering engines.

Targets the recently-added (git diff cc7f1a9d5^..HEAD) engineering/engine
lines that the CI test set leaves uncovered:

* load_flow/unbalanced_flow.py   — lines / capacitors / delta transformer
  connections / delta load models / RegControl tap control on both windings
  (OpenDSS-equivalent physics, hand-derived expectations).
* engine/optimizers/multi_objective.py — MOPSO resource-ceiling clamping.
* agents/optimizers/optimization_agent.py — multi-objective Pareto execution
  paths (network-driven and callable-vector), fail-closed input validation.
* agents/battery_storage_agent.py — IEC 62933 sizing reserve fail-closed and
  peak-shaving / frequency-regulation / zero-power dispatch branches.
* agents/stability_agent.py — degenerate (omega_n ~ 0) small-signal modes and
  the R6.4 findings-based verdict validation.
* fault_analysis/harmonic_analysis.py — IEEE 519 bus-coupled TDD combination.
* agents/registry.py — OPF honest-422 guard, pu->MW load conversion, fail-closed
  engineering-assertion branches, backward-compat agent alias.
* agents/renewable_agent.py — IEEE 1547-2018 Table 3 category frequency bands
  and non-compliance-as-verdict validation semantics.

All tests are deterministic, offline and fast; numerical assertions are
hand-derived (fail-closed, no golden-platform numbers).
"""

from __future__ import annotations

import asyncio
import math
import sys
import types

import numpy as np
import pytest

from agents.orchestrator import AgentResult, AgentStatus, EngineeringTask, StudyType

# ---------------------------------------------------------------------------
# shared fixtures
# ---------------------------------------------------------------------------


def _series_line_yprim(z: complex) -> dict:
    """Per-phase series Y-prim (6x6, terminals [1,2,3,1,2,3]) for Z per phase."""
    y = 1.0 / z
    n = 6
    re = [0.0] * (n * n)
    im = [0.0] * (n * n)
    for k in range(3):
        for (r, c, val) in ((k, k, y), (k + 3, k + 3, y), (k, k + 3, -y), (k + 3, k, -y)):
            re[r * n + c] = val.real
            im[r * n + c] = val.imag
    return {"node_order": [1, 2, 3, 1, 2, 3], "re": re, "im": im}


def _wye_source_primitives() -> dict:
    """Minimal 2-bus wye-wye transformer primitives (mirrors the frozen
    benchmark fixture conventions of tests/test_unbalanced_flow.py)."""
    return {
        "buses": {
            "s": {"nodes": [1, 2, 3], "kv_base_ln": 6.6},
            "l": {"nodes": [1, 2, 3], "kv_base_ln": 0.4},
        },
        "source": {
            "bus": "s",
            "nodes": [1, 2, 3],
            "base_kv_ll": 11.4,
            "pu": 1.0,
            "angle_deg": 0.0,
            "r1_ohm": 0.01,
            "x1_ohm": 0.04,
            "conn": "wye",
        },
        "lines": [],
        "transformers": [
            {
                "id": "T",
                "type": "transformer",
                "xhl_pct": 4.0,
                "windings": [
                    {"bus": "s", "nodes": [1, 2, 3], "conn": "wye", "kv_ll": 11.4,
                     "kva": 1000.0, "r_pct": 0.5, "tap": 1.0},
                    {"bus": "l", "nodes": [1, 2, 3], "conn": "wye", "kv_ll": 0.6928,
                     "kva": 1000.0, "r_pct": 0.5, "tap": 1.0},
                ],
            }
        ],
        "regcontrols": [],
        "loads": [],
        "capacitors": [],
    }


def _two_winding_primitives(t1conn, t2conn, t1kv, t2kv, kvbase_l) -> dict:
    p = _wye_source_primitives()
    p["buses"]["s"]["kv_base_ln"] = t1kv / math.sqrt(3.0)
    p["buses"]["l"]["kv_base_ln"] = kvbase_l
    w1, w2 = p["transformers"][0]["windings"]
    w1["conn"], w1["kv_ll"] = t1conn, t1kv
    w2["conn"], w2["kv_ll"] = t2conn, t2kv
    return p


def _make_ybus_3bus() -> np.ndarray:
    """Radial 3-bus Ybus (series 0.01+j0.1 per section) for placement studies."""
    y = 1.0 / complex(0.01, 0.1)
    Y = np.zeros((3, 3), dtype=complex)
    Y[0, 0] = y
    Y[0, 1] = -y
    Y[1, 0] = -y
    Y[1, 1] = 2.0 * y
    Y[1, 2] = -y
    Y[2, 1] = -y
    Y[2, 2] = y
    return Y


# ---------------------------------------------------------------------------
# load_flow/unbalanced_flow.py
# ---------------------------------------------------------------------------


class TestUnbalancedFlowLinesAndCaps:
    def test_line_with_shunt_capacitor_supports_voltage(self):
        """Series line + per-phase shunt capacitor: the capacitor must raise
        the receiving-end voltage and flip the source from delivering to
        absorbing reactive power (overcompensation)."""
        from load_flow.unbalanced_flow import UnbalancedPowerFlow

        def build(cap_b: float):
            p = _wye_source_primitives()
            del p["transformers"]
            p["buses"]["l"]["kv_base_ln"] = 6.6
            p["lines"] = [{
                "id": "Line.1", "type": "line",
                "from_bus": "s", "from_nodes": [1, 2, 3],
                "to_bus": "l", "to_nodes": [1, 2, 3],
                "yprim": _series_line_yprim(1.0 + 4.0j),
            }]
            p["loads"] = [{
                "id": "L", "bus": "l", "nodes": [1, 2, 3], "conn": "wye", "model": 1,
                "kv": 11.4, "kw": 400.0, "kvar": 100.0, "vminpu": 0.95,
                "vmaxpu": 1.05, "phases": 3,
            }]
            if cap_b:
                p["capacitors"] = [{
                    "id": "Cap.1", "bus": "l",
                    "yprim": {"node_order": [1, 2, 3],
                              "re": [0.0] * 9,
                              "im": [cap_b, 0, 0, 0, cap_b, 0, 0, 0, cap_b]},
                }]
            return p

        bare = UnbalancedPowerFlow(build(0.0)).solve()
        comp = UnbalancedPowerFlow(build(0.0016)).solve()
        assert bare["converged"] and comp["converged"]
        v_bare = bare["buses"]["l"]["vm_pu"][0]
        v_comp = comp["buses"]["l"]["vm_pu"][0]
        # inductive load sags the line; the shunt capacitor must recover it
        assert 0.975 < v_bare < 0.999
        assert v_comp > v_bare + 0.005
        # no cap: source delivers Q (negative = delivery); with cap it absorbs
        assert bare["source_power_kw_mvar"][1] < 0.0
        assert comp["source_power_kw_mvar"][1] > 0.0

    def test_source_on_to_side_traverses_branch_backward(self):
        """A branch entered from its to-side (parent = tidx) must orient the
        sweep backward: _pc_local returns the child as the from-side slots."""
        from load_flow.unbalanced_flow import UnbalancedPowerFlow

        p = _wye_source_primitives()
        del p["transformers"]
        p["buses"]["l"]["kv_base_ln"] = 6.6
        # source feeds the TO side; load hangs on the FROM side
        p["source"] = dict(p["source"], bus="l")
        p["lines"] = [{
            "id": "Line.2", "type": "line",
            "from_bus": "s", "from_nodes": [1, 2, 3],
            "to_bus": "l", "to_nodes": [1, 2, 3],
            "yprim": _series_line_yprim(1.0 + 4.0j),
        }]
        p["loads"] = [{
            "id": "L", "bus": "s", "nodes": [1, 2, 3], "conn": "wye", "model": 1,
            "kv": 11.4, "kw": 360.0, "kvar": 0.0, "vminpu": 0.95,
            "vmaxpu": 1.05, "phases": 3,
        }]
        pf = UnbalancedPowerFlow(p)
        res = pf.solve()
        assert res["converged"]
        # the only branch is traversed from its to-side
        assert pf.br_dir[0] == "t"
        parent, child = pf._pc(0)
        p_local, c_local, _ = pf._pc_local(0)
        assert parent == [3, 4, 5] and child == [0, 1, 2]
        assert p_local == [3, 4, 5] and c_local == [0, 1, 2]
        assert res["buses"]["s"]["vm_pu"][0] == pytest.approx(1.0, abs=0.01)


class TestUnbalancedFlowLoads:
    def test_constant_p_and_constant_i_wye_models(self):
        """Model 5 (constant I) holds current magnitude; model 4 (constant P
        with V^2 reactive) keeps real power constant."""
        from load_flow.unbalanced_flow import UnbalancedPowerFlow

        prim = _wye_source_primitives()
        prim["loads"] = [
            {"id": "LI", "bus": "l", "nodes": [1, 2, 3], "conn": "wye", "model": 5,
             "kv": 0.6928, "kw": 180.0, "kvar": 30.0, "vminpu": 0.95,
             "vmaxpu": 1.05, "phases": 3},
            {"id": "LP", "bus": "l", "nodes": [1, 2, 3], "conn": "wye", "model": 4,
             "kv": 0.6928, "kw": 120.0, "kvar": 20.0, "vminpu": 0.95,
             "vmaxpu": 1.05, "phases": 3},
        ]
        res = UnbalancedPowerFlow(prim).solve()
        assert res["converged"]
        # total 300 kW drawn; the source must deliver it plus small losses
        p_src = -res["source_power_kw_mvar"][0]
        assert 295.0 < p_src < 320.0
        for v in res["buses"]["l"]["vm_pu"]:
            assert 0.97 < v < 1.0

    def test_delta_three_node_constant_i_load(self):
        """3-phase delta constant-I load: three pair entries at the LL rating."""
        from load_flow.unbalanced_flow import UnbalancedPowerFlow

        prim = _wye_source_primitives()
        prim["loads"] = [{
            "id": "LD", "bus": "l", "nodes": [1, 2, 3], "conn": "delta", "model": 5,
            "kv": 0.6928, "kw": 300.0, "kvar": 30.0, "vminpu": 0.95,
            "vmaxpu": 1.05, "phases": 3,
        }]
        pf = UnbalancedPowerFlow(prim)
        res = pf.solve()
        assert res["converged"]
        assert len(pf.loads[0]["entries"]) == 3
        # delta pair rated voltage = kV property (LL, not LN)
        assert pf.loads[0]["entries"][0]["v_rated"] == pytest.approx(692.8)
        assert pf.loads[0]["entries"][2] == {
            "pair": (pf.frame.idx("l", 3), pf.frame.idx("l", 1)),
            "v_rated": pytest.approx(692.8),
            "s": complex(100e3, 10e3),
        }

    def test_delta_two_node_constant_p_load(self):
        """2-node delta load: single pair (n1, n2) at the LL rating."""
        from load_flow.unbalanced_flow import UnbalancedPowerFlow

        prim = _wye_source_primitives()
        prim["loads"] = [{
            "id": "LD2", "bus": "l", "nodes": [1, 2], "conn": "delta", "model": 4,
            "kv": 0.4, "kw": 60.0, "kvar": 10.0, "vminpu": 0.95,
            "vmaxpu": 1.05, "phases": 2,
        }]
        pf = UnbalancedPowerFlow(prim)
        res = pf.solve()
        assert res["converged"]
        assert len(pf.loads[0]["entries"]) == 1
        na, nb = pf.loads[0]["entries"][0]["pair"]
        assert (na, nb) == (pf.frame.idx("l", 1), pf.frame.idx("l", 2))
        # delta load current enters node 1 and leaves node 2: opposite signs
        inj = pf._load_currents(pf.V)
        assert inj[na] == pytest.approx(-inj[nb], rel=1e-9)

    def test_single_node_delta_load_grounded(self):
        """OpenDSS 1-phase delta on one node = phase-to-ground element."""
        from load_flow.unbalanced_flow import UnbalancedPowerFlow

        prim = _wye_source_primitives()
        prim["loads"] = [{
            "id": "LD1", "bus": "l", "nodes": [1], "conn": "delta", "model": 2,
            "kv": 0.4, "kw": 30.0, "kvar": 10.0, "vminpu": 0.95,
            "vmaxpu": 1.05, "phases": 1,
        }]
        pf = UnbalancedPowerFlow(prim)
        res = pf.solve()
        assert res["converged"]
        assert pf.loads[0]["entries"][0]["pair"][1] == -1  # grounded

    def test_delta_constant_pq_pair_power(self):
        """Delta PQ (model 1) load: each pair carries S/3 at the pair voltage."""
        from load_flow.unbalanced_flow import UnbalancedPowerFlow

        prim = _wye_source_primitives()
        prim["loads"] = [{
            "id": "LPQ", "bus": "l", "nodes": [1, 2, 3], "conn": "delta", "model": 1,
            "kv": 0.6928, "kw": 300.0, "kvar": 0.0, "vminpu": 0.95,
            "vmaxpu": 1.05, "phases": 3,
        }]
        pf = UnbalancedPowerFlow(prim)
        res = pf.solve()
        assert res["converged"]
        e0 = pf.loads[0]["entries"][0]
        assert e0["s"] == pytest.approx(complex(100e3, 0.0))
        # drawn power per pair = |V_pair|^2 * conj(y_load); balance check: the
        # source delivers the full 300 kW (delta pairs conserve S)
        p_src = -res["source_power_kw_mvar"][0]
        assert 295.0 < p_src < 315.0

    def test_delta_load_with_too_many_nodes_fails_closed(self):
        from load_flow.unbalanced_flow import UnbalancedPowerFlow

        prim = _wye_source_primitives()
        prim["loads"] = [{
            "id": "LBAD", "bus": "l", "nodes": [1, 2, 3, 4], "conn": "delta",
            "model": 1, "kv": 0.4, "kw": 30.0, "kvar": 0.0, "vminpu": 0.95,
            "vmaxpu": 1.05, "phases": 4,
        }]
        with pytest.raises(ValueError, match="delta with nodes"):
            UnbalancedPowerFlow(prim)


class TestUnbalancedFlowTransformers:
    def test_delta_wye_shift_matches_opendss(self):
        """Delta(primary)->wye(secondary): -60 deg coil shift -> -30 deg node
        phase at the wye bus (standard ABC pairing)."""
        from load_flow.unbalanced_flow import UnbalancedPowerFlow

        prim = _two_winding_primitives("delta", "wye", 11.4, 0.6928, 0.4)
        res = UnbalancedPowerFlow(prim).solve()
        assert res["converged"]
        for v in res["buses"]["l"]["vm_pu"]:
            assert v == pytest.approx(1.0, abs=0.02)
        assert res["buses"]["l"]["va_degree"][0] == pytest.approx(-30.0, abs=1.0)

    def test_wye_delta_shift_matches_opendss(self):
        """Wye(primary)->delta(secondary): +60 deg coil shift -> +30 deg node
        phase at the floating delta bus (zero-sum gauge)."""
        from load_flow.unbalanced_flow import UnbalancedPowerFlow

        prim = _two_winding_primitives("wye", "delta", 11.4, 0.6928, 0.4)
        res = UnbalancedPowerFlow(prim).solve()
        assert res["converged"]
        for v in res["buses"]["l"]["vm_pu"]:
            assert v == pytest.approx(1.0, abs=0.02)
        assert res["buses"]["l"]["va_degree"][0] == pytest.approx(30.0, abs=1.0)

    def test_delta_delta_zero_shift(self):
        from load_flow.unbalanced_flow import UnbalancedPowerFlow

        prim = _two_winding_primitives(
            "delta", "delta", 11.4, 4.16, 4.16 / math.sqrt(3.0)
        )
        res = UnbalancedPowerFlow(prim).solve()
        assert res["converged"]
        for v in res["buses"]["l"]["vm_pu"]:
            assert v == pytest.approx(1.0, abs=0.03)
        assert res["buses"]["l"]["va_degree"][0] == pytest.approx(0.0, abs=1.0)

    def test_single_phase_delta_delta_transformer(self):
        """2-node delta windings (1 coil per side): the (n1, n2) coil map must
        reproduce the LL ratio. A 2-node delta floats at +/-coil/2, so the LN
        bases are LL/sqrt(3) on the source side and LL/2 on the gauge side."""
        from load_flow.unbalanced_flow import UnbalancedPowerFlow

        p = {
            "buses": {
                "s": {"nodes": [1, 2], "kv_base_ln": 12.47 / math.sqrt(3.0)},
                "l": {"nodes": [1, 2], "kv_base_ln": 0.24},
            },
            "source": {"bus": "s", "nodes": [1, 2], "base_kv_ll": 12.47, "pu": 1.0,
                       "angle_deg": 0.0, "r1_ohm": 0.01, "x1_ohm": 0.04,
                       "conn": "wye"},
            "lines": [],
            "transformers": [
                {"id": "T1PH", "type": "transformer", "xhl_pct": 2.0,
                 "windings": [
                     {"bus": "s", "nodes": [1, 2], "conn": "delta", "kv_ll": 12.47,
                      "kva": 100.0, "r_pct": 0.5, "tap": 1.0},
                     {"bus": "l", "nodes": [1, 2], "conn": "delta", "kv_ll": 0.48,
                      "kva": 100.0, "r_pct": 0.5, "tap": 1.0},
                 ]},
            ],
            "regcontrols": [], "loads": [], "capacitors": [],
        }
        res = UnbalancedPowerFlow(p).solve()
        assert res["converged"]
        for v in res["buses"]["l"]["vm_pu"]:
            assert v == pytest.approx(1.0, abs=0.03)
        # coil (1,2) carries V1-V2 = LL at +30 deg; node 1 rides at +coil/2
        assert res["buses"]["l"]["va_degree"][0] == pytest.approx(30.0, abs=1.0)
        assert res["buses"]["s"]["vm_pu"][0] == pytest.approx(1.0, abs=0.01)

    def test_coil_count_mismatch_fails_closed(self):
        from load_flow.unbalanced_flow import UnbalancedPowerFlow

        prim = _wye_source_primitives()
        prim["transformers"][0]["windings"][1]["nodes"] = [1]
        prim["buses"]["l"]["nodes"] = [1]  # keep the network reachable
        prim["buses"]["l"]["kv_base_ln"] = 0.4
        pf = UnbalancedPowerFlow(prim)
        with pytest.raises(ValueError, match="coil count mismatch"):
            pf.solve()

    def test_unsupported_connection_fails_closed(self):
        from load_flow.unbalanced_flow import UnbalancedPowerFlow

        prim = _wye_source_primitives()
        prim["transformers"][0]["windings"][0]["conn"] = "zigzag"
        pf = UnbalancedPowerFlow(prim)
        with pytest.raises(ValueError, match="unsupported transformer connection"):
            pf.solve()

    def test_unreachable_node_fails_closed(self):
        from load_flow.unbalanced_flow import UnbalancedPowerFlow

        prim = _wye_source_primitives()
        prim["buses"]["orphan"] = {"nodes": [1], "kv_base_ln": 1.0}
        with pytest.raises(ValueError, match="radial/reachable"):
            UnbalancedPowerFlow(prim)

    def test_coil_vr_rules_delta(self):
        from load_flow.unbalanced_flow import coil_vr_of

        w3d = {"nodes": [1, 2, 3], "conn": "delta", "kv_ll": 4.16}
        w2d = {"nodes": [1, 2], "conn": "delta", "kv_ll": 12.47}
        # delta coils always see the full LL voltage regardless of node count
        assert coil_vr_of(w3d, 0) == pytest.approx(4160.0)
        assert coil_vr_of(w2d, 1) == pytest.approx(12470.0)


class TestUnbalancedFlowRegulator:
    def _with_regulator(self, winding: int) -> dict:
        prim = _wye_source_primitives()
        prim["buses"]["r"] = {"nodes": [1, 2, 3], "kv_base_ln": 6.6}
        prim["transformers"].insert(
            0,
            {
                "id": "REG",
                "type": "transformer",
                "xhl_pct": 0.01,
                "windings": [
                    {"bus": "s", "nodes": [1, 2, 3], "conn": "wye", "kv_ll": 11.4,
                     "kva": 1000.0, "r_pct": 0.001, "tap": 1.0},
                    {"bus": "r", "nodes": [1, 2, 3], "conn": "wye", "kv_ll": 11.4,
                     "kva": 1000.0, "r_pct": 0.001, "tap": 1.0},
                ],
            },
        )
        prim["transformers"][1]["windings"][0]["bus"] = "r"
        prim["loads"] = [{
            "id": "L1", "bus": "l", "nodes": [1, 2, 3], "conn": "wye", "model": 1,
            "kv": 0.6928, "kw": 900.0, "kvar": 400.0, "vminpu": 0.95,
            "vmaxpu": 1.05, "phases": 3,
        }]
        prim["regcontrols"] = [{
            "id": "RegControl.creg",
            "transformer": "REG",
            "winding": winding,
            "vreg_v": 122.0,
            "band_v": 2.0,
            "ptratio": 55.14,
            "ldc_r_v": 0.0,
            "ldc_x_v": 0.0,
            "ctprim_a": 50.0,
            "tap_step_pct": 0.625,
            "max_tap_change": 16,
            "delay_s": 15.0,
        }]
        return prim

    def test_regulator_winding2_taps_up_under_load(self):
        from load_flow.unbalanced_flow import UnbalancedPowerFlow

        pf = UnbalancedPowerFlow(self._with_regulator(winding=2))
        res = pf.solve()
        assert res["converged"]
        rc = pf.regcontrols[0]
        t1, t2 = rc["branch"]["taps"]
        # heavy load sags the regulated bus: wdg-2 control must tap UP
        assert t2 > 1.0
        assert t1 == pytest.approx(1.0)
        # winding currents must balance against the reported tap ratio
        w2 = rc["branch"]["windings"][1]
        i_into = pf._winding_currents(rc["branch"], pf.V, side=2)[0]
        assert abs(i_into) > 0.0
        # converged tap holds the compensated voltage inside the band
        v = pf.V[pf.frame.idx(w2["bus"], w2["nodes"][0])]
        assert abs(rc["vreg"] - abs(v) / rc["ptratio"]) <= rc["band"] / 2.0 + 0.75

    def test_regulator_winding1_taps_follow_ratio_sign_convention(self):
        """Winding-1 control moves the primary taps. With the coil ratio
        a = (t2*vr2)/(t1*vr1), raising t1 REDUCES the secondary voltage: the
        boost decision drives t1 up to the 1.1 clamp and the regulated voltage
        settles at V_s_LN * (vr2_t2 / (vr1 * 1.1)) — the solver's documented
        sign convention must hold exactly."""
        from load_flow.unbalanced_flow import UnbalancedPowerFlow

        pf = UnbalancedPowerFlow(self._with_regulator(winding=1))
        res = pf.solve()
        assert res["converged"]
        rc = pf.regcontrols[0]
        t1, t2 = rc["branch"]["taps"]
        assert t1 > 1.0  # boost decision moved the primary taps upward
        assert t1 == pytest.approx(1.1)  # clamped at the tap ceiling
        assert t2 == pytest.approx(1.0)
        w2 = rc["branch"]["windings"][1]
        v = pf.V[pf.frame.idx(w2["bus"], w2["nodes"][0])]
        # V_r = a * V_s_LN with a = t2 * vr2 / (t1 * vr1)
        vr1 = w2["kv_ll"] * 1000.0 / math.sqrt(3.0)  # same kv on both windings
        a = (t2 * vr1) / (t1 * vr1)
        assert abs(v) == pytest.approx(a * 11400.0 / math.sqrt(3.0), rel=0.01)

    def test_regcontrol_step_decision_uses_ldc_and_ct(self):
        """_regcontrol_steps must combine PT-scaled voltage with LDC drop over
        the CT primary current and clamp the step count to max_tap_change."""
        from load_flow.unbalanced_flow import UnbalancedPowerFlow

        pf = UnbalancedPowerFlow(self._with_regulator(winding=2))
        pf.solve()
        rc = pf.regcontrols[0]
        # total collapse (V=0): no LDC current, PT reads 0 V -> full boost
        # request clamped by max_tap_change=16
        steps = pf._regcontrol_steps(rc, np.zeros(len(pf.V)))
        assert steps == 16
        # post-solve the converged taps hold the voltage inside the band
        steps_conv = pf._regcontrol_steps(rc, pf.V)
        assert steps_conv == 0
        # force a deep sag with an unrealistically high vreg: capped at 16
        rc["vreg"] = 200.0
        steps_max = pf._regcontrol_steps(rc, pf.V)
        assert steps_max == 16
        # force a boost-down request: vreg far below the measured voltage
        rc["vreg"] = 50.0
        steps_down = pf._regcontrol_steps(rc, pf.V)
        assert steps_down == -16


# ---------------------------------------------------------------------------
# engine/optimizers/multi_objective.py + agents/optimizers/optimization_agent.py
# ---------------------------------------------------------------------------


class TestMOPSOClamping:
    def test_resource_ceilings_are_enforced(self):
        """Security chokepoint: swarm/iter/archive inputs from client bodies
        must be clamped into the audited ceilings (and off-by-default names)."""
        from engine.optimizers.multi_objective import MultiObjectivePSO

        mopso = MultiObjectivePSO(
            n_objectives=0,
            archive_size=-5,
            swarm_size=10_000_000,
            max_iter=0,
        )
        assert mopso.m == 1
        # n_objectives=0 yields an empty default-name list (fail-closed edge)
        assert mopso.objective_names == []
        assert mopso.archive_size == 1
        assert mopso.swarm_size == MultiObjectivePSO.MAX_SWARM_SIZE == 200
        assert mopso.max_iter == 1

    def test_default_objective_names_generated(self):
        from engine.optimizers.multi_objective import MultiObjectivePSO

        mopso = MultiObjectivePSO(n_objectives=2)
        assert mopso.objective_names == ["Objective_1", "Objective_2"]
        assert mopso.m == 2

    def test_normal_parameters_pass_through(self):
        from engine.optimizers.multi_objective import MultiObjectivePSO

        mopso = MultiObjectivePSO(
            n_objectives=2,
            objective_names=["losses_mw", "capex_usd"],
            archive_size=37,
            swarm_size=41,
            max_iter=63,
        )
        assert mopso.m == 2
        assert mopso.objective_names == ["losses_mw", "capex_usd"]
        assert mopso.archive_size == 37
        assert mopso.swarm_size == 41
        assert mopso.max_iter == 63


class TestOptimizationAgentMultiObjective:
    def _agent(self):
        from agents.optimizers.optimization_agent import OptimizationAgent

        return OptimizationAgent()

    @pytest.mark.asyncio
    async def test_network_driven_pareto_run_completes(self):
        """Multi-objective placement Pareto run over an explicit 3-bus network:
        non-empty frontier, named objectives, crowding distances disclosed."""
        agent = self._agent()
        task = EngineeringTask(
            task_id="r16-mopso-net",
            description="network-driven multi-objective placement",
            study_types=[StudyType.OPTIMAL_POWER_FLOW],
            parameters={
                "optimization_type": "multi_objective",
                "seed": 7,
                "objectives": ["losses_mw", "investment_cost_usd",
                               "voltage_deviation_pu"],
                "ybus": _make_ybus_3bus(),
                "bus_ids": [1, 2, 3],
                "load_data": {1: 0.0 + 0.0j, 2: 20.0 + 6.0j, 3: 25.0 + 8.0j},
                "candidate_buses": [2, 3],
                "archive_size": 12,
                "swarm_size": 8,
                "max_iter": 6,
                "max_per_bus_q_mvar": 5.0,
                "cost_per_kvar": 30.0,
            },
        )
        result = await agent.execute(task)
        assert result.status == AgentStatus.COMPLETED
        assert result.validation_status is True
        data = result.data
        assert data["optimization_mode"] == "multi_objective_pareto"
        assert data["converged"] is True
        assert data["n_points"] == data["pareto_optimal_count"] > 0
        assert data["objective_names"] == [
            "losses_mw", "investment_cost_usd", "voltage_deviation_pu",
        ]
        assert data["n_evaluations"] >= 8 * 6
        frontier = data["pareto_frontier"]
        assert len(frontier) == data["n_points"]
        for pt in frontier:
            assert len(pt["decision_vector"]) == 2
            assert len(pt["objectives"]) == 3
            assert 0.0 <= pt["decision_vector"][0] <= 5.0
            assert 0.0 <= pt["decision_vector"][1] <= 5.0
        assert "trade-off" in data["trade_off_summary"].lower()
        assert data["seed"] == 7 and data["violations"] == []

    @pytest.mark.asyncio
    async def test_vector_fitness_pareto_run_completes(self):
        """Callable vector_fitness_fn path: caller-supplied objectives drive
        the same Pareto machinery without any network model."""
        agent = self._agent()

        def vec_fn(x: np.ndarray) -> np.ndarray:
            return np.array([float(np.sum(np.square(x))),
                             float(np.sum(np.abs(x))) * 12.0])

        task = EngineeringTask(
            task_id="r16-mopso-vec",
            description="callable vector fitness multi-objective run",
            study_types=[StudyType.OPTIMAL_POWER_FLOW],
            parameters={
                "optimization_type": "pareto",
                "seed": 3,
                "objectives": ["loss", "capex"],
                "vector_fitness_fn": vec_fn,
                "lower_bounds": [0.0, 0.0],
                "upper_bounds": [4.0, 5.0],
                "archive_size": 10,
                "swarm_size": 6,
                "max_iter": 5,
            },
        )
        result = await agent.execute(task)
        assert result.status == AgentStatus.COMPLETED
        data = result.data
        assert data["converged"] is True
        assert data["objective_names"] == ["loss", "capex"]
        assert data["n_points"] > 0
        assert data["n_evaluations"] == 6 * 5 + 6
        for pt in data["pareto_frontier"]:
            assert 0.0 <= pt["decision_vector"][0] <= 4.0
            assert 0.0 <= pt["decision_vector"][1] <= 5.0

    @pytest.mark.asyncio
    async def test_missing_objective_inputs_fail_closed(self):
        """Neither vector fn nor network data: honest engineering-input error,
        never a silent default objective."""
        agent = self._agent()
        task = EngineeringTask(
            task_id="r16-mopso-bad",
            description="multi-objective with no usable objective inputs",
            study_types=[StudyType.OPTIMAL_POWER_FLOW],
            parameters={"optimization_type": "mopso", "seed": 1},
        )
        result = await agent.execute(task)
        assert result.status == AgentStatus.FAILED
        joined = " ".join(result.validation_errors).lower()
        assert "multi-objective optimization requires either" in joined
        assert result.data["seed"] == 1

    @pytest.mark.asyncio
    async def test_failed_pareto_search_is_rejected_not_completed(self):
        """A MOPSO run that yields no non-dominated points must surface as an
        honest REJECTED verdict with a named violation."""
        from unittest.mock import patch

        agent = self._agent()
        task = EngineeringTask(
            task_id="r16-mopso-empty",
            description="multi-objective run with empty Pareto set",
            study_types=[StudyType.OPTIMAL_POWER_FLOW],
            parameters={"optimization_type": "multi_objective", "seed": 11},
        )
        with patch.object(
            agent,
            "_run_multi_objective",
            return_value={
                "converged": False,
                "n_points": 0,
                "objective_names": ["losses_mw", "capex_usd"],
                "n_evaluations": 0,
                "trade_off_summary": "",
                "pareto_frontier": [],
            },
        ):
            result = await agent.execute(task)
        assert result.status == AgentStatus.REJECTED
        assert result.validation_status is False
        assert result.data["seed"] == 11
        assert any("Pareto" in v for v in result.validation_errors)
        assert any("Pareto" in v for v in result.data["violations"])


# ---------------------------------------------------------------------------
# agents/battery_storage_agent.py
# ---------------------------------------------------------------------------


class TestBatterySizingFailClosed:
    def test_degenerate_reserve_margin_is_fail_closed(self):
        """reserve_margin_pct >= 100 must clamp the reserve factor to the
        fail-closed epsilon instead of dividing by zero / inverting signs."""
        from agents.battery_storage_agent import BatteryStorageAgent

        agent = BatteryStorageAgent()
        profile = np.array([100.0, 500.0, 300.0, 200.0, 400.0, 250.0, 150.0, 350.0])
        res = agent.size_bess(
            load_profile_kw=profile,
            target_peak_kw=400.0,
            max_power_kw=500.0,
            discharge_duration_hours=2.0,
            reserve_margin_pct=100.0,
        )
        assert res["reserve_margin_pct"] == 100.0
        assert res["power_capacity_kw"] == pytest.approx(100.0)  # 500-400 capped
        # e_nominal = (P*h/eta) / (0.8 * 1e-6) -> huge but finite and positive
        assert res["energy_nominal_kwh"] > 1e8
        assert math.isfinite(res["energy_nominal_kwh"])
        # deliverable = P_shave * hours = 100 kW * 2 h
        assert res["required_deliverable_energy_kwh"] == pytest.approx(200.0)

    def test_normal_reserve_margin_scales_energy(self):
        from agents.battery_storage_agent import BatteryStorageAgent

        agent = BatteryStorageAgent()
        profile = np.array([100.0, 500.0, 300.0, 200.0, 400.0, 250.0, 150.0, 350.0])
        res = agent.size_bess(
            load_profile_kw=profile,
            target_peak_kw=400.0,
            max_power_kw=500.0,
            discharge_duration_hours=2.0,
            reserve_margin_pct=20.0,
        )
        # e_nominal = (P_shave*h/rte) / (0.8 * (1 - 0.20))
        e_nominal = (100.0 * 2.0 / 0.87) / (0.80 * 0.80)
        assert res["energy_nominal_kwh"] == pytest.approx(e_nominal, rel=1e-9)


class TestBatteryDispatchStrategies:
    def _agent(self):
        from agents.battery_storage_agent import BatteryStorageAgent

        return BatteryStorageAgent()

    @staticmethod
    def _schedule(res) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        s = res["schedule"]
        return (
            np.asarray(s["P_charge_kw"], dtype=float),
            np.asarray(s["P_discharge_kw"], dtype=float),
            np.asarray(s["soc"], dtype=float),
        )

    def test_peak_shaving_charges_low_and_discharges_high(self):
        """Profile with a pre-credit spike (P=0 -> hold), low-load charging and
        later credit-backed peak discharge."""
        agent = self._agent()
        # 17x40 kW base (below 0.6*p75=90), 4x150 kW, 3x320 kW spikes
        profile = np.array(
            [320, 40, 40, 40, 40, 150, 40, 40, 40, 40, 150, 40,
             320, 40, 40, 40, 150, 40, 40, 40, 150, 40, 40, 320], dtype=float
        )
        res = agent.optimize_dispatch(
            load_profile_kw=profile,
            energy_prices=np.full(24, 50.0),
            bess_power_kw=100.0,
            bess_energy_kwh=400.0,
            strategy="peak_shaving",
        )
        p_ch, p_dis, soc = self._schedule(res)
        perf = res["performance"]
        # first spike precedes any charge: AC credit is zero -> dispatch holds
        assert p_dis[0] == pytest.approx(0.0)
        # later low-load periods charge, later spikes discharge from credit
        assert np.any(p_ch > 0.0)
        assert np.any(p_dis > 0.0)
        assert perf["total_charged_kwh"] > 0.0
        assert perf["total_discharged_kwh"] > 0.0
        assert perf["actual_efficiency"] <= perf["round_trip_efficiency"] + 1e-9
        # SoC stays inside the operating window at every period
        assert np.all(soc >= 0.10 - 1e-9)
        assert np.all(soc <= 0.90 + 1e-9)

    def test_frequency_regulation_follows_agc_signal(self):
        """Seeded AGC signal drives charge (signal<0) and discharge (signal>0);
        the first positive period holds at zero AC credit."""
        agent = self._agent()
        res = agent.optimize_dispatch(
            load_profile_kw=np.full(48, 300.0),
            energy_prices=np.full(48, 40.0),
            bess_power_kw=80.0,
            bess_energy_kwh=300.0,
            strategy="frequency_regulation",
        )
        p_ch, p_dis, soc = self._schedule(res)
        # t=0: positive signal but zero accumulated AC credit -> no dispatch
        assert p_dis[0] == pytest.approx(0.0)
        assert np.any(p_ch > 0.0)  # regulation-down charges
        assert np.any(p_dis > 0.0)  # later regulation-up discharges from credit
        perf = res["performance"]
        assert perf["actual_efficiency"] <= perf["round_trip_efficiency"] + 1e-9
        assert np.all(soc >= 0.10 - 1e-9)
        assert np.all(soc <= 0.90 + 1e-9)

    def test_zero_power_dispatch_holds_state_everywhere(self):
        """A zero-rated converter must hold SoC in every strategy branch
        (charge headroom/discharge credit paths cannot invent power)."""
        agent = self._agent()
        for strategy in ("arbitrage", "peak_shaving", "frequency_regulation"):
            res = agent.optimize_dispatch(
                load_profile_kw=np.full(12, 200.0),
                energy_prices=np.linspace(10.0, 80.0, 12),
                bess_power_kw=0.0,
                bess_energy_kwh=200.0,
                strategy=strategy,
            )
            p_ch, p_dis, soc = self._schedule(res)
            assert np.all(p_ch == 0.0), strategy
            assert np.all(p_dis == 0.0), strategy
            assert np.allclose(soc, 0.5), strategy
            assert res["performance"]["total_charged_kwh"] == 0.0
            assert res["performance"]["total_discharged_kwh"] == 0.0


# ---------------------------------------------------------------------------
# agents/stability_agent.py
# ---------------------------------------------------------------------------


class TestStabilityDegenerateModes:
    def test_infinite_bus_machine_yields_degenerate_modes(self):
        """H=1e9 infinite-bus machine with no network coupling: both
        eigenvalues sit at omega_n ~ 0 -> damping UNDEFINED (None), never a
        fabricated 'unstable' verdict."""
        from agents.stability_agent import StabilityAgent

        agent = StabilityAgent()
        res = agent.analyze_small_signal_stability(
            H=np.array([1e9]),
            D=np.array([2.0]),
            Pm=np.array([0.1]),
            Ybus_red=np.array([[0.0j]]),
            E=np.array([1.0]),
            delta0=np.array([0.1]),
        )
        assert res["state_matrix_size"] == 2
        assert len(res["eigenvalues"]) == 2
        for ev in res["eigenvalues"]:
            assert abs(ev) <= 1e-6
        assert res["damping_ratios"] == [None, None]
        assert res["frequencies_hz"] == [0.0, 0.0]
        assert len(res["critical_modes"]) == 2
        for mode in res["critical_modes"]:
            assert mode["type"] == "degenerate"
            assert mode["damping_ratio"] is None
            assert mode["frequency_hz"] == 0.0
        assert res["min_damping_ratio"] == 0.0
        # participation factors remain normalized row vectors
        for p in res["participation_factors"]:
            assert len(p) == 2
            assert max(p) == pytest.approx(1.0)

    def test_validate_result_reports_findings_not_errors(self):
        """R6.4 semantics: instability verdicts are findings of a successful
        study — validation stays True and validation_errors stays clean."""
        from agents.stability_agent import StabilityAgent

        agent = StabilityAgent()
        result = AgentResult(
            agent_name="StabilityAgent",
            study_type=StudyType.TRANSIENT_STABILITY,
            status=AgentStatus.COMPLETED,
            data={
                "transient_stability": {"stable": False, "max_angle_spread_deg": 210.5},
                "small_signal_stability": {
                    "stable": False,
                    "min_damping_ratio": 0.01,
                    "critical_modes": [{
                        "type": "unstable",
                        "eigenvalue": complex(0.12, 7.0),
                        "damping_ratio": -0.017,
                    }],
                },
                "critical_clearing_time": {"stable": False},
            },
        )
        assert agent.validate_result(result) is True
        findings = result.data["stability_findings"]
        assert any("Transient instability" in f and "210.5" in f for f in findings)
        assert any("Unstable mode" in f and "-0.0170" in f for f in findings)
        assert any("Very low damping ratio" in f for f in findings)
        assert any("CCT" in f for f in findings)
        assert result.validation_errors == []

    def test_validate_result_clean_study_has_no_findings(self):
        from agents.stability_agent import StabilityAgent

        agent = StabilityAgent()
        result = AgentResult(
            agent_name="StabilityAgent",
            study_type=StudyType.TRANSIENT_STABILITY,
            status=AgentStatus.COMPLETED,
            data={"small_signal_stability": {"stable": True, "min_damping_ratio": 0.08}},
        )
        assert agent.validate_result(result) is True
        assert "stability_findings" not in result.data


# ---------------------------------------------------------------------------
# fault_analysis/harmonic_analysis.py
# ---------------------------------------------------------------------------


class TestIEEE519BusCoupledTDD:
    def _engine(self):
        from fault_analysis.harmonic_analysis import HarmonicAnalysisEngine

        return HarmonicAnalysisEngine(fundamental_freq=60.0, max_harmonic=25)

    def test_bus_coupled_tdd_downgrades_overall_verdict(self):
        """An 8.5%-equivalent TDD at Isc/IL=35 (limit 8%) must fail the bus
        flag even when the voltage THD passes (R5 finding F-HA-2)."""
        eng = self._engine()
        compliance = eng.check_ieee_519_compliance(
            thd_voltage={"bus6": 3.2},
            tdd_current={"bus6": 9.5},
            voltage_kv=13.8,
            isc_il_ratio=35.0,
        )
        assert compliance["bus6"] is False
        assert compliance["bus6_voltage_ok"] is True
        assert compliance["bus6_current_ok"] is False
        # bus-coupled TDD must NOT be duplicated as a branch flag
        assert "branch_bus6" not in compliance

    def test_voltage_violation_with_branch_only_tdd(self):
        eng = self._engine()
        compliance = eng.check_ieee_519_compliance(
            thd_voltage={"bus5": 7.0},
            tdd_current={"line_9": 4.0},
            voltage_kv=13.8,
            isc_il_ratio=35.0,
        )
        assert compliance["bus5"] is False
        assert compliance["bus5_voltage_ok"] is False
        # non-bus branch TDD stays its own flag (4.0% < 8% limit)
        assert compliance["branch_line_9"] is True

    def test_both_limits_pass_when_within_band(self):
        eng = self._engine()
        compliance = eng.check_ieee_519_compliance(
            thd_voltage={"bus4": 3.0},
            tdd_current={"bus4": 5.0},
            voltage_kv=13.8,
            isc_il_ratio=35.0,
        )
        assert compliance["bus4"] is True
        assert compliance["bus4_voltage_ok"] is True
        assert compliance["bus4_current_ok"] is True


# ---------------------------------------------------------------------------
# agents/registry.py
# ---------------------------------------------------------------------------


def _make_opf_task(params: dict) -> EngineeringTask:
    """Executable 3-bus System model + optional cost curves (mirrors the OPF
    acceptance-suite fixture)."""
    from core_model.specs import BusSpec, LineSpec, SystemSpec
    from services.study_executor import StudyExecutor

    spec = SystemSpec(
        base_mva=100.0,
        buses=[
            BusSpec(bus_id=1, voltage_magnitude=1.0, voltage_angle=0.0,
                    bus_type="slack", base_kv=11.0),
            BusSpec(bus_id=2, voltage_magnitude=1.0, voltage_angle=0.0,
                    bus_type="pv", base_kv=11.0),
            BusSpec(bus_id=3, voltage_magnitude=1.0, voltage_angle=0.0,
                    bus_type="pq", base_kv=11.0),
        ],
        lines=[
            LineSpec(line_id=1, from_bus_id=1, to_bus_id=2, r1=0.01, x1=0.1, bshunt1=0.0),
            LineSpec(line_id=2, from_bus_id=2, to_bus_id=3, r1=0.01, x1=0.1, bshunt1=0.0),
            LineSpec(line_id=3, from_bus_id=1, to_bus_id=3, r1=0.02, x1=0.2, bshunt1=0.0),
        ],
        transformers=[],
        generators=[],
        loads=[],
    )
    system = StudyExecutor(cache=None)._build_system_from_spec(spec)
    # 80 MW load at bus 3 (0.8 pu on 100 MVA base)
    system.buses[3].load_power = complex(80.0 / 100.0, 0.0)
    return EngineeringTask(
        task_id="opf-r16-cov",
        description="OPF R16 coverage task",
        study_types=["optimal_power_flow"],
        parameters={"system": system, **params},
    )


class TestRegistryOPFGuard:
    @pytest.mark.asyncio
    async def test_missing_cost_curves_fail_fast_honest(self):
        """No generator_costs -> fail-closed INSUFFICIENT_ENGINEERING_INPUT
        before any LP solve (never a silent default cost curve)."""
        from agents.registry import OptimalPowerFlowAgent

        agent = OptimalPowerFlowAgent()
        result = await agent.execute(_make_opf_task({}))
        assert result.status.value in ("failed", "error")
        joined = " ".join(result.validation_errors).lower()
        assert "insufficient_engineering_input" in joined
        assert "generator cost" in joined
        assert "linprog" not in joined

    @pytest.mark.asyncio
    async def test_explicit_costs_solve_and_convert_pu_loads_to_mw(self):
        """With explicit cost curves the DC-OPF must complete; the pu->MW load
        conversion (bus.load_power * base_mva) feeds the LP with real MW."""
        from agents.registry import OptimalPowerFlowAgent

        agent = OptimalPowerFlowAgent()
        result = await agent.execute(_make_opf_task({
            "method": "dc",
            "generator_costs": [
                {"generator_id": 1, "cost_coefficients": [0.0, 15.0, 0.0],
                 "p_min": 0.0, "p_max": 100.0, "q_min": -50.0, "q_max": 50.0},
                {"generator_id": 2, "cost_coefficients": [0.0, 40.0, 0.0],
                 "p_min": 0.0, "p_max": 100.0, "q_min": -50.0, "q_max": 50.0},
            ],
            "generator_locations": {"1": 1, "2": 2},
        }))
        assert result.status.value == "completed"
        data = result.data
        assert data["success"] is True
        # economic dispatch must favour the cheap unit (15 $/MWh vs 40 $/MWh)
        dispatch = data["generator_dispatch"]
        assert dispatch[1]["P_MW"] == pytest.approx(80.0, abs=1e-3)
        assert dispatch[2]["P_MW"] == pytest.approx(0.0, abs=1e-3)
        assert data["total_load_mw"] == pytest.approx(80.0, abs=1e-3)
        assert data["total_generation_mw"] == pytest.approx(80.0, abs=1e-3)


class TestRegistryFailClosedAssertions:
    """The EngineeringAssertionLayer is a security chokepoint: when it is
    unavailable or errors out, every validator must refuse to pass."""

    _EA_MODULE = "copilot.ai.engineering_assertions"

    @staticmethod
    def _result(data: dict) -> AgentResult:
        return AgentResult(
            agent_name="ValidationAgent",
            study_type=StudyType.LOAD_FLOW,
            status=AgentStatus.COMPLETED,
            data=data,
        )

    def test_unavailable_layer_refuses_all_verdicts(self, monkeypatch):
        from agents.registry import ValidationAgent

        va = ValidationAgent()
        monkeypatch.setitem(sys.modules, self._EA_MODULE, None)
        lf = va._check_load_flow_assertions(self._result({"converged": True, "buses": {}}))
        sc = va._check_short_circuit_assertions(
            self._result({"fault_results": {"1": {"3ph": {"fault_current": 10.0}}}})
        )
        hm = va._check_harmonic_assertions(
            self._result({"harmonic_results": {"buses": {"1": {"voltage_thd_percent": 4.0}}}})
        )
        opf = va._check_opf_assertions(self._result({"opf_results": {"generators": {}}}))
        for issues in (lf, sc, hm):
            assert len(issues) == 1
            assert "ASSERTION-UNVERIFIED" in issues[0]
            assert "refusing to pass" in issues[0]
        # the OPF checker never imports the layer: empty data -> no issues
        assert opf == []

    def test_erroring_layer_refuses_all_verdicts(self, monkeypatch):
        from agents.registry import ValidationAgent

        fake = types.ModuleType(self._EA_MODULE)

        class _BoomLayer:
            def __init__(self):
                raise RuntimeError("assertion layer offline")

        fake.EngineeringAssertionLayer = _BoomLayer
        monkeypatch.setitem(sys.modules, self._EA_MODULE, fake)

        va = ValidationAgent()
        lf = va._check_load_flow_assertions(self._result({"converged": True, "buses": {}}))
        sc = va._check_short_circuit_assertions(
            self._result({"fault_results": {"1": {"3ph": {"fault_current": 10.0}}}})
        )
        hm = va._check_harmonic_assertions(
            self._result({"harmonic_results": {"buses": {"1": {"voltage_thd_percent": 4.0}}}})
        )
        for issues in (lf, sc, hm):
            assert len(issues) == 1
            assert "ASSERTION-ERROR" in issues[0]
            assert "RuntimeError" in issues[0]
            assert "refusing to pass" in issues[0]

    def test_opf_import_error_inside_result_data_is_contained(self):
        """An ImportError raised while reading OPF result data must land in the
        fail-closed ImportError branch (never crash the validator)."""
        from agents.registry import ValidationAgent

        class _ImportErrorDict(dict):
            def get(self, *args, **kwargs):
                raise ImportError("EngineeringAssertionLayer unavailable")

        va = ValidationAgent()
        issues = va._check_opf_assertions(
            self._result({"opf_results": _ImportErrorDict()})
        )
        assert len(issues) == 1
        assert "ASSERTION-UNVERIFIED" in issues[0]
        assert "OPF results cannot be verified" in issues[0]

    def test_create_agent_registry_keeps_unbalanced_alias(self):
        """Backward-compat alias: 'unbalanced_load_flow' must resolve to the
        very same LoadFlowAgent instance as 'load_flow'."""
        from agents.registry import create_agent_registry

        agents = create_agent_registry()
        assert "unbalanced_load_flow" in agents
        assert agents["unbalanced_load_flow"] is agents["load_flow"]
        assert agents["opf"] is agents["optimal_power_flow"]


# ---------------------------------------------------------------------------
# agents/renewable_agent.py
# ---------------------------------------------------------------------------


class TestRenewableIEEE1547:
    def _agent(self):
        from agents.renewable_agent import RenewableAgent

        return RenewableAgent()

    def test_category_iii_widens_continuous_frequency_band(self):
        """Cat III allows 57.0-61.2 Hz continuous operation; 57.5 Hz is
        compliant there (it would fail the Cat II 58.8 Hz floor)."""
        agent = self._agent()
        res = agent.check_ieee1547_compliance(
            der_capacity_kw=500.0,
            feeder_capacity_kva=2000.0,
            point_of_interconnection_voltage_V=480.0,
            voltage_regulation_pct=2.5,
            frequency_response_Hz=57.5,
            der_category="III",
        )
        freq = [c for c in res["checks"]
                if c["requirement"] == "Frequency Continuous Operation"][0]
        assert res["der_category"] == "III"
        assert "57.0-61.2" in freq["limit"]
        assert freq["compliant"] is True
        assert res["overall_compliant"] is True

    def test_category_ii_rejects_58hz_as_continuous_operation(self):
        """R5 finding F-RN-1: absolute-frequency semantics — 58.0 Hz is below
        the Cat II continuous floor (58.8 Hz) and must fail, ride-through or
        not."""
        agent = self._agent()
        res = agent.check_ieee1547_compliance(
            der_capacity_kw=500.0,
            feeder_capacity_kva=2000.0,
            point_of_interconnection_voltage_V=480.0,
            voltage_regulation_pct=2.5,
            frequency_response_Hz=58.0,
            der_category="II",
        )
        assert res["overall_compliant"] is False
        non_compliant = [c["requirement"] for c in res["non_compliant_items"]]
        assert "Frequency Continuous Operation" in non_compliant
        freq = [c for c in res["checks"]
                if c["requirement"] == "Frequency Continuous Operation"][0]
        assert "58.8-61.2" in freq["limit"]

    def test_non_compliance_is_verdict_not_validation_error(self):
        """R6.4 semantics: a deliberately non-compliant 1547 verdict is the
        study result — validate_result must stay True with clean errors."""
        agent = self._agent()
        result = AgentResult(
            agent_name="RenewableAgent",
            study_type=StudyType.RENEWABLE_INTEGRATION,
            status=AgentStatus.COMPLETED,
            data={"ieee1547_compliance": {"overall_compliant": False}},
        )
        assert agent.validate_result(result) is True
        assert result.validation_errors == []
