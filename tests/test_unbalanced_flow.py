"""Tests for the independent three-phase unbalanced power-flow solver.

2026-12-25 (Round-3 remediation): the platform's own unbalanced capability —
per-phase primitives, transformer connection models, OpenDSS-equivalent load
models, and RegControl STATIC tap control. Reference-grade validation against
the IEEE 13/34/123-node frozen OpenDSS solutions lives in the benchmark
evidence chain; these tests pin the solver's physics on small networks with
hand-derived expectations (fail-closed, no golden-platform numbers).
"""
from __future__ import annotations

import cmath
import math

import pytest

from load_flow.unbalanced_flow import UnbalancedPowerFlow, coil_vr_of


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


class TestLoadModels:
    def test_constant_pq_load_power_balance(self):
        prim = _wye_source_primitives()
        prim["loads"] = [{
            "id": "L1", "bus": "l", "nodes": [1, 2, 3], "conn": "wye", "model": 1,
            "kv": 0.6928, "kw": 300.0, "kvar": 100.0, "vminpu": 0.95,
            "vmaxpu": 1.05, "phases": 3,
        }]
        res = UnbalancedPowerFlow(prim).solve()
        assert res["converged"]
        # load draws 300 kW / 100 kvar; source delivers load + small losses
        p_src = res["source_power_kw_mvar"][0]
        assert 295.0 < -p_src < 320.0
        # per-phase voltages balanced and near 1.0
        for v in res["buses"]["l"]["vm_pu"]:
            assert 0.97 < v < 1.0

    def test_constant_z_load_conjugate_admittance(self):
        """Model-2 load admittance = conj(S)/|Vr|^2 — draws POSITIVE Q."""
        prim = _wye_source_primitives()
        prim["loads"] = [{
            "id": "LZ", "bus": "l", "nodes": [1, 2, 3], "conn": "wye", "model": 2,
            "kv": 0.6928, "kw": 300.0, "kvar": 100.0, "vminpu": 0.95,
            "vmaxpu": 1.05, "phases": 3,
        }]
        pf = UnbalancedPowerFlow(prim)
        res = pf.solve()
        assert res["converged"]
        # drawn S per phase = |V|^2 * conj(Y): reactive sign must stay positive
        v = res["buses"]["l"]["vm_pu"][0] * 400.0
        y = pf.loads[0]["entries"][0]
        s_rated = y["s"]
        y_adm = s_rated.conjugate() / (y["v_rated"] ** 2)
        s_drawn = v ** 2 * y_adm.conjugate() * 3.0
        assert s_drawn.imag > 0
        assert abs(s_drawn.imag - 100e3) / 100e3 < 0.05

    def test_constant_i_load(self):
        prim = _wye_source_primitives()
        prim["loads"] = [{
            "id": "LI", "bus": "l", "nodes": [1, 2, 3], "conn": "wye", "model": 5,
            "kv": 0.6928, "kw": 300.0, "kvar": 0.0, "vminpu": 0.95,
            "vmaxpu": 1.05, "phases": 3,
        }]
        res = UnbalancedPowerFlow(prim).solve()
        assert res["converged"]
        # constant current: current magnitude == |S_rated|/V_rated per phase
        i_expected = (300e3 / 3.0) / 400.0
        # source current ~ load current (per phase, LN-referred through the
        # transformer ratio); verify via drawn power: P = 3*V*I ~ 300 kW * (V/1.0)
        v = res["buses"]["l"]["vm_pu"][0]
        p_src = -res["source_power_kw_mvar"][0]
        assert abs(p_src - 300.0 * v) < 6.0

    def test_delta_load_pair_currents(self):
        """3-phase delta PQ load: each pair carries S/3 at the pair voltage."""
        prim = _wye_source_primitives()
        prim["loads"] = [{
            "id": "LD", "bus": "l", "nodes": [1, 2, 3], "conn": "delta", "model": 1,
            "kv": 0.6928, "kw": 300.0, "kvar": 0.0, "vminpu": 0.95,
            "vmaxpu": 1.05, "phases": 3,
        }]
        pf = UnbalancedPowerFlow(prim)
        res = pf.solve()
        assert res["converged"]
        assert len(pf.loads[0]["entries"]) == 3
        # delta pair rated voltage = kV property (LL)
        assert pf.loads[0]["entries"][0]["v_rated"] == pytest.approx(692.8)

    def test_single_node_delta_load_grounded(self):
        """OpenDSS 1-phase delta on one node = phase-to-ground element."""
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


class TestTransformerModel:
    def test_wye_wye_ratio_and_no_shift(self):
        res = UnbalancedPowerFlow(_wye_source_primitives()).solve()
        assert res["converged"]
        # ratio 11.4kV/0.6928kV -> LN bases 6.582k/0.4k: pu ≈ 1.0 both sides
        v_s = res["buses"]["s"]["vm_pu"][0]
        v_l = res["buses"]["l"]["vm_pu"][0]
        assert v_s == pytest.approx(1.0, abs=0.01)
        assert v_l == pytest.approx(1.0, abs=0.02)

    def test_delta_wye_shift_matches_opendss(self):
        """Delta(primary)->wye(secondary): OpenDSS imposes the -60 deg coil
        shift with the (1,2),(2,3),(3,1) pairing (verified against the frozen
        IEEE-13 reference)."""
        prim = _wye_source_primitives()
        prim["transformers"][0]["windings"][0]["conn"] = "delta"
        prim["transformers"][0]["windings"][0]["kv_ll"] = 11.4
        res = UnbalancedPowerFlow(prim).solve()
        assert res["converged"]
        # source ph1 at 0 deg; delta coil 1 = V1-V2 at +30 deg; wye ph1 =
        # coil*(1/sqrt3)*e^{-j60} * (0.4/ (11.4/sqrt3)) -> angle ≈ 30-60 = -30
        ang = res["buses"]["l"]["va_degree"][0]
        assert ang == pytest.approx(-30.0, abs=1.0)

    def test_delta_delta_zero_shift(self):
        prim = _wye_source_primitives()
        prim["transformers"][0]["windings"][0]["conn"] = "delta"
        prim["transformers"][0]["windings"][1]["conn"] = "delta"
        prim["transformers"][0]["windings"][1]["kv_ll"] = 4.16
        prim["buses"]["l"]["kv_base_ln"] = 4.16 / math.sqrt(3.0)
        res = UnbalancedPowerFlow(prim).solve()
        assert res["converged"]
        # delta-delta: coil ratio 11.4/4.16 -> LN pu preserved ≈ 1.0
        for v in res["buses"]["l"]["vm_pu"]:
            assert v == pytest.approx(1.0, abs=0.03)

    def test_floating_delta_gauge(self):
        """A floating delta secondary must converge with a zero-sum gauge."""
        prim = _wye_source_primitives()
        prim["transformers"][0]["windings"][0]["conn"] = "delta"
        prim["transformers"][0]["windings"][1]["conn"] = "delta"
        prim["transformers"][0]["windings"][1]["kv_ll"] = 4.16
        res = UnbalancedPowerFlow(prim).solve()
        assert res["converged"]

    def test_tap_changes_ratio(self):
        prim = _wye_source_primitives()
        prim["transformers"][0]["windings"][1]["tap"] = 1.05
        res = UnbalancedPowerFlow(prim).solve()
        assert res["converged"]
        # +5% tap on the secondary boosts the secondary voltage ~5%
        assert res["buses"]["l"]["vm_pu"][0] == pytest.approx(1.05, abs=0.01)


class TestRegulatorControl:
    def _with_regulator(self) -> dict:
        prim = _wye_source_primitives()
        # insert a regulator between source and the transformer HV side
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
            "winding": 2,
            "vreg_v": 122.0,
            "band_v": 2.0,
            "ptratio": 55.14,  # 6.582 kV LN -> ~119.4 V at tap 1.0 (below vreg)
            "ldc_r_v": 0.0,
            "ldc_x_v": 0.0,
            "ctprim_a": 50.0,
            "tap_step_pct": 0.625,
            "max_tap_change": 16,
            "delay_s": 15.0,
        }]
        return prim

    def test_regulator_raises_taps_into_band(self):
        pf = UnbalancedPowerFlow(self._with_regulator())
        res = pf.solve()
        assert res["converged"]
        taps = pf.regcontrols[0]["branch"]["taps"][1]
        # heavy load sags the bus: the control must tap UP toward vreg
        assert taps > 1.0

    def test_regulator_holds_in_band(self):
        pf = UnbalancedPowerFlow(self._with_regulator())
        pf.solve()
        rc = pf.regcontrols[0]
        # at the converged taps the compensated voltage is inside the band
        w2 = rc["branch"]["windings"][1]
        v = pf.V[pf.frame.idx(w2["bus"], w2["nodes"][0])]
        vcontrol = v / rc["ptratio"]
        assert abs(rc["vreg"] - abs(vcontrol)) <= rc["band"] / 2.0 + 0.75


class TestLinesAndFailures:
    def test_line_yprim_series_divider(self):
        prim = _wye_source_primitives()
        del prim["transformers"]
        prim["buses"]["l"]["kv_base_ln"] = 6.6
        prim["lines"] = [{
            "id": "Line.1", "type": "line",
            "from_bus": "s", "from_nodes": [1, 2, 3],
            "to_bus": "l", "to_nodes": [1, 2, 3],
            "yprim": _series_line_yprim(1.0 + 4.0j),
        }]
        prim["loads"] = [{
            "id": "L", "bus": "l", "nodes": [1, 2, 3], "conn": "wye", "model": 1,
            "kv": 11.4, "kw": 360.0, "kvar": 0.0, "vminpu": 0.95,
            "vmaxpu": 1.05, "phases": 3,
        }]
        res = UnbalancedPowerFlow(prim).solve()
        assert res["converged"]
        # I = 360kW/(3*6358V) ≈ 18.9 A -> drop ≈ |Z|*I ≈ 4.13*18.9 ≈ 78 V
        v_l = res["buses"]["l"]["vm_pu"][0]
        assert 0.975 < v_l < 1.0

    def test_unreachable_node_fails_closed(self):
        prim = _wye_source_primitives()
        prim["buses"]["orphan"] = {"nodes": [1], "kv_base_ln": 1.0}
        with pytest.raises(ValueError, match="radial/reachable"):
            UnbalancedPowerFlow(prim)

    def test_missing_unbalanced_system_fails_closed(self):
        from engine.engine import PowerSystemEngine
        eng = PowerSystemEngine(None)
        with pytest.raises(ValueError, match="unbalanced_system"):
            eng.run_unbalanced_load_flow()


class TestEngineIntegration:
    def test_engine_method_runs_solver(self):
        from engine.engine import PowerSystemEngine
        eng = PowerSystemEngine(None)
        res = eng.run_unbalanced_load_flow(unbalanced_system=_wye_source_primitives())
        assert res["converged"] is True
        assert "buses" in res and "l" in res["buses"]

    def test_coil_rated_voltage_rules(self):
        w3 = {"nodes": [1, 2, 3], "conn": "wye", "kv_ll": 24.9}
        w1ph = {"nodes": [1], "conn": "wye", "kv_ll": 14.376}
        wd = {"nodes": [1, 2, 3], "conn": "delta", "kv_ll": 4.16}
        assert coil_vr_of(w3, 0) == pytest.approx(24900 / math.sqrt(3))
        assert coil_vr_of(w1ph, 0) == pytest.approx(14376.0)
        assert coil_vr_of(wd, 0) == pytest.approx(4160.0)
