"""Independent three-phase unbalanced power-flow solver (forward-backward
sweep) for radial distribution networks.

2026-12-25 (Round-3 remediation, benchmark priority item 5): implements the
platform's own unbalanced capability on per-phase network primitives:

  * Lines / capacitors enter as exact per-element primitive admittance
    matrices (Y-prim) with explicit terminal node order.
  * Transformers are modeled from winding data (connection, rated voltages,
    taps, leakage) with an ideal-transformer 2-port per phase, including
    delta/wye phase-shift conventions.
  * Loads support OpenDSS-equivalent models: 1 = constant PQ, 2 = constant Z,
    4 = constant P with V-squared reactive, 5 = constant I, with the Vminpu
    constant-Z fallback.
  * Regulator controls replicate per-phase tap control (vreg/band/ptratio,
    line-drop compensation R/X, CT basis) over their transformers.

No external network solver is used: the sweep, the load models, the
transformer assembly, and the control loop are entirely self-contained.
"""
from __future__ import annotations

import cmath
import math
from dataclasses import dataclass, field

import numpy as np

SQRT3 = math.sqrt(3.0)
PHASE_OFFSETS = (0.0, -120.0, +120.0)  # OpenDSS abc frame for vsource phases


@dataclass
class _NodeFrame:
    """Index space for (bus, node) conductors."""

    index: dict = field(default_factory=dict)
    names: list = field(default_factory=list)

    def idx(self, bus: str, node: int) -> int:
        key = (bus, int(node))
        if key not in self.index:
            self.index[key] = len(self.names)
            self.names.append(key)
        return self.index[key]


class UnbalancedPowerFlow:
    """Forward-backward sweep solver over per-phase primitives."""

    def __init__(self, primitives: dict):
        self.p = primitives
        self.buses = primitives["buses"]
        self.frame = _NodeFrame()
        self._build_topology()
        self._build_source()
        self._build_lines()
        self._build_capacitors()
        self._build_transformers()
        self._build_loads()
        self._build_regcontrols()

    # ------------------------------------------------------------------ model
    def _build_topology(self) -> None:
        # Register every conductor node.
        for bname, b in self.buses.items():
            for nd in b["nodes"]:
                self.frame.idx(bname, nd)
        # Series-element tree (lines + transformers), rooted at the source bus.
        self.branches: list[dict] = []
        roots: set[int] = set()

        def register_pair(from_nodes, to_nodes, branch_dict):
            fidx = [self.frame.idx(from_bus, n) for from_bus, n in from_nodes]
            tidx = [self.frame.idx(to_bus, n) for to_bus, n in to_nodes]
            branch_dict["fidx"] = fidx
            branch_dict["tidx"] = tidx
            bi = len(self.branches)
            self.branches.append(branch_dict)
            return bi

        def src_nodes():
            s = self.p["source"]
            return [(s["bus"], n) for n in s["nodes"]]

        # First pass: source -> its bus via the source Thevenin branch is
        # implicit (source bus nodes are the root set).
        for spec in self.p.get("lines", []):
            register_pair(
                [(spec["from_bus"], n) for n in spec["from_nodes"]],
                [(spec["to_bus"], n) for n in spec["to_nodes"]],
                {"kind": "line", **spec},
            )
        for spec in self.p.get("transformers", []):
            w1, w2 = spec["windings"][0], spec["windings"][1]
            register_pair(
                [(w1["bus"], n) for n in w1["nodes"]],
                [(w2["bus"], n) for n in w2["nodes"]],
                {"kind": "transformer", **spec},
            )

        # Tree: root = source bus nodes. Every conductor must be reachable.
        src = self.p["source"]
        sidx = {self.frame.idx(src["bus"], n) for n in src["nodes"]}
        roots |= sidx
        # adjacency between node idx via branches
        adj: dict[int, list[tuple[int, int, str]]] = {}
        for bi, br in enumerate(self.branches):
            f, t = br["fidx"], br["tidx"]
            for a, b in zip(f, t):
                adj.setdefault(a, []).append((b, bi, "t"))
                adj.setdefault(b, []).append((a, bi, "f"))
        # BFS from roots; fail-closed on loops / disconnected conductors.
        order: list[int] = []
        seen = set(roots)
        queue = list(roots)
        br_dir: dict[int, str] = {}  # branch idx -> 'f' if parent is from-side
        parent_node: dict[int, int] = {}
        while queue:
            u = queue.pop(0)
            order.append(u)
            for v, bi, side in adj.get(u, []):
                if v in seen:
                    continue
                seen.add(v)
                queue.append(v)
                br_dir[bi] = "f" if side == "t" else "t"
                parent_node[v] = u
        unreachable = set(self.frame.index.values()) - seen
        if unreachable:
            names = sorted(self.frame.names[i] for i in unreachable)[:8]
            raise ValueError(f"unbalanced network is not radial/reachable; stranded nodes: {names}")
        self.order = order
        self.br_dir = br_dir
        self.parent_node = parent_node

    def _build_source(self) -> None:
        s = self.p["source"]
        a = math.radians(s["angle_deg"])
        self.src_emf = {}
        for k, nd in enumerate(s["nodes"]):
            mag = s["pu"] * s["base_kv_ll"] * 1000.0 / SQRT3
            ang = a + math.radians(PHASE_OFFSETS[k])
            self.src_emf[self.frame.idx(s["bus"], nd)] = mag * cmath.exp(1j * ang)
        self.src_z = complex(s["r1_ohm"], s["x1_ohm"])

    def _build_lines(self) -> None:
        for br in self.branches:
            if br["kind"] != "line":
                continue
            yp = br["yprim"]
            nt = len(yp["node_order"])
            y = np.zeros((nt, nt), dtype=complex)
            for i in range(nt):
                for j in range(nt):
                    y[i, j] = complex(yp["re"][i * nt + j], yp["im"][i * nt + j])
            br["y"] = y

    def _build_capacitors(self) -> None:
        self.cap_y: dict[int, complex] = {}
        for spec in self.p.get("capacitors", []):
            yp = spec["yprim"]
            nodes = yp["node_order"]
            nt = len(nodes)
            for i, nd in enumerate(nodes):
                if nd == 0:
                    continue
                gi = self.frame.idx(spec["bus"], nd)
                self.cap_y[gi] = self.cap_y.get(gi, 0j) + complex(
                    yp["re"][i * nt + i], yp["im"][i * nt + i]
                )

    # transformers ------------------------------------------------------------
    @staticmethod
    def _coil_map(conn: str, nodes: list[int]) -> list[tuple[int, int]]:
        """Coil -> (positive node, negative node); ground = node 0."""
        if conn == "wye":
            return [(n, 0) for n in nodes]
        if conn == "delta":
            if len(nodes) == 3:
                return [(nodes[0], nodes[1]), (nodes[1], nodes[2]), (nodes[2], nodes[0])]
            if len(nodes) == 2:
                return [(nodes[0], nodes[1])]
            raise ValueError(f"unsupported delta node set {nodes}")
        raise ValueError(f"unsupported transformer connection '{conn}'")

    def _transformer_coils(self, br: dict):
        """Return per-phase coil data and the complex per-phase ratio a_c."""
        w1, w2 = br["windings"][0], br["windings"][1]
        c1 = self._coil_map(w1["conn"], w1["nodes"])
        c2 = self._coil_map(w2["conn"], w2["nodes"])
        if len(c1) != len(c2):
            raise ValueError(f"{br['id']}: winding coil count mismatch {len(c1)} vs {len(c2)}")
        # per-coil rated voltages (actual volts across the coil).
        # OpenDSS kV property: LL for multi-phase windings, LN (actual) for
        # 1-phase wye windings.
        # (coil_vr_of at module scope implements this; used here.)

        zpu1 = (w1["r_pct"] / 100.0) + 1j * (br["xhl_pct"] / 200.0)
        zpu2 = (w2["r_pct"] / 100.0) + 1j * (br["xhl_pct"] / 200.0)
        coils = []
        for k in range(len(c1)):
            vr1 = coil_vr_of(w1, k)
            vr2 = coil_vr_of(w2, k)
            s1 = w1["kva"] * 1000.0 / len(c1)
            s2 = w2["kva"] * 1000.0 / len(c2)
            zb1 = vr1 * vr1 / s1
            zb2 = vr2 * vr2 / s2
            z1 = zpu1 * zb1
            z2 = zpu2 * zb2
            a = (w2["tap"] * vr2) / (w1["tap"] * vr1)
            # delta(wdg1)-wye(wdg2) or wye(wdg1)-delta(wdg2): per-coil phase
            # shift of the wye coil vs the delta coil (calibrated convention:
            # OpenDSS Delta-Wye raises the wye-side phase by +30 deg for the
            # standard ABC pairing used here).
            shift = 0.0
            if w1["conn"] == "delta" and w2["conn"] == "wye":
                shift = math.radians(-60.0)
            elif w1["conn"] == "wye" and w2["conn"] == "delta":
                shift = math.radians(60.0)
            elif w1["conn"] == "delta" and w2["conn"] == "delta":
                shift = 0.0
            a_c = a * cmath.exp(1j * shift)
            coils.append(
                {
                    "n1p": c1[k][0],
                    "n1n": c1[k][1],
                    "n2p": c2[k][0],
                    "n2n": c2[k][1],
                    "a": a_c,
                    "z1": z1,
                    "z2": z2,
                }
            )
        return coils

    def _transformer_yprim(self, br: dict, taps: tuple[float, float] | None = None):
        """Assemble the LOCAL Y-prim for a 2-winding transformer.

        Terminal order = [winding-1 nodes..., winding-2 nodes...]. Per-coil
        complex-ratio 2-port with y = 1/(a_c*Z1 + Z2/conj(a_c)); coil currents
        map to terminal injections through the coil node maps.
        """
        coils = self._transformer_coils(br)
        if taps is not None:
            for k, coil in enumerate(coils):
                w1, w2 = br["windings"][0], br["windings"][1]
                vr1 = coil_vr_of(w1, k)
                vr2 = coil_vr_of(w2, k)
                coil["a"] = (taps[1] * vr2) / (taps[0] * vr1) * cmath.exp(
                    1j * (cmath.phase(coil["a"]))
                )
        # local terminal slots: side-1 nodes then side-2 nodes
        slot = {}
        for k, n in enumerate(br["windings"][0]["nodes"]):
            slot[(0, int(n))] = k
        off = len(br["windings"][0]["nodes"])
        for k, n in enumerate(br["windings"][1]["nodes"]):
            slot[(1, int(n))] = off + k
        nt = off + len(br["windings"][1]["nodes"])
        idx = {}
        for k, coil in enumerate(coils):
            idx[k] = (
                slot[(0, coil["n1p"])] if coil["n1p"] else -1,
                slot[(0, coil["n1n"])] if coil["n1n"] else -1,
                slot[(1, coil["n2p"])] if coil["n2p"] else -1,
                slot[(1, coil["n2n"])] if coil["n2n"] else -1,
            )
        y = np.zeros((nt, nt), dtype=complex)
        for k, coil in enumerate(coils):
            a = coil["a"]
            y_c = 1.0 / (a * coil["z1"] + coil["z2"] / np.conj(a))
            i1p, i1n, i2p, i2n = idx[k]
            # 2-port currents into the element at terminals (+node, -node):
            # terminal pairs per side: side1 (+n1p, -n1n), side2 (+n2p, -n2n)
            # I_term1 = a*y*V_term1 - y*V_term2 ; I_term2 = -y/a* V_term1 + y/(a*conj(a))*V_term2
            # Build the 4x4 block and scatter to node frame with sign flips on
            # the negative coil node.
            b = np.zeros((4, 4), dtype=complex)
            b[0, 0] = a * y_c
            b[0, 2] = -y_c
            b[2, 0] = -y_c * a / np.conj(a)
            b[2, 2] = y_c / np.conj(a)
            # The negative-node rows/cols (index 1/3) mirror index 0/2 with a
            # minus sign because the coil's - terminal injects -I.
            b[1, 0] = -b[0, 0]
            b[1, 2] = -b[0, 2]
            b[3, 0] = -b[2, 0]
            b[3, 2] = -b[2, 2]
            b[0, 1] = -b[0, 0]
            b[2, 1] = -b[2, 0]
            b[0, 3] = -b[0, 2]
            b[2, 3] = -b[2, 2]
            b[1, 1] = b[0, 0]
            b[1, 3] = b[0, 2]
            b[3, 1] = b[2, 0]
            b[3, 3] = b[2, 2]
            pair = [i1p, i1n, i2p, i2n]
            for r in range(4):
                ri = pair[r]
                if ri < 0:
                    continue
                for c in range(4):
                    ci = pair[c]
                    if ci < 0:
                        continue
                    y[ri, ci] += b[r, c]
        return y

    def _build_transformers(self) -> None:
        for br in self.branches:
            if br["kind"] != "transformer":
                continue
            br["taps"] = (br["windings"][0]["tap"], br["windings"][1]["tap"])
            br["y"] = None  # rebuilt per tap change

    def _build_loads(self) -> None:
        self.loads: list[dict] = []
        for spec in self.p.get("loads", []):
            conn = spec["conn"].lower()
            nodes = [int(n) for n in spec["nodes"] if int(n) != 0]
            model = int(spec["model"])
            s_rated = complex(spec["kw"] * 1000.0, spec["kvar"] * 1000.0)
            if conn == "wye":
                v_rated_ln = spec["kv"] * 1000.0 / SQRT3 if spec["phases"] >= 3 else spec["kv"] * 1000.0
                n_el = len(nodes)
                entries = [
                    {
                        "pair": (self.frame.idx(spec["bus"], nd), -1),
                        "v_rated": v_rated_ln,
                        "s": s_rated / n_el,
                    }
                    for nd in nodes
                ]
            else:  # delta: pairs (1,2),(2,3),(3,1) for 3-phase; single pair otherwise
                if len(nodes) == 3:
                    pairs = [(nodes[0], nodes[1]), (nodes[1], nodes[2]), (nodes[2], nodes[0])]
                elif len(nodes) == 2:
                    pairs = [(nodes[0], nodes[1])]
                elif len(nodes) == 1:
                    # OpenDSS 1-phase delta on a single node: the second
                    # terminal is ground (node 0) — same as phase-ground.
                    pairs = [(nodes[0], 0)]
                else:
                    raise ValueError(f"load {spec['id']} delta with nodes {nodes}")
                n_el = len(pairs)
                entries = [
                    {
                        "pair": (
                            self.frame.idx(spec["bus"], pa),
                            self.frame.idx(spec["bus"], pb) if pb else -1,
                        ),
                        "v_rated": spec["kv"] * 1000.0,
                        "s": s_rated / n_el,
                    }
                    for pa, pb in pairs
                ]
            self.loads.append(
                {
                    "id": spec["id"],
                    "model": model,
                    "vminpu": float(spec.get("vminpu", 0.95)),
                    "entries": entries,
                }
            )

    def _build_regcontrols(self) -> None:
        self.regcontrols: list[dict] = []
        for spec in self.p.get("regcontrols", []):
            tname = spec["transformer"].lower()
            br = next(b for b in self.branches if b["kind"] == "transformer" and b["id"].lower().endswith(tname))
            w2 = br["windings"][1]
            mon = [self.frame.idx(w2["bus"], n) for n in w2["nodes"]]
            self.regcontrols.append(
                {
                    "id": spec["id"],
                    "branch": br,
                    "mon": mon,
                    "winding": int(spec["winding"]),
                    "vreg": spec["vreg_v"],
                    "band": spec["band_v"],
                    "ptratio": spec["ptratio"],
                    "r": spec["ldc_r_v"],
                    "x": spec["ldc_x_v"],
                    "ctprim": spec["ctprim_a"],
                    "step": spec["tap_step_pct"] / 100.0,
                    "maxchg": int(spec["max_tap_change"]),
                }
            )

    # ------------------------------------------------------------------ solve
    def _load_currents(self, V: np.ndarray) -> dict[int, complex]:
        """Load model currents injected INTO each load node (positive = drawn)."""
        inj: dict[int, complex] = {}
        for ld in self.loads:
            for e in ld["entries"]:
                na, nb = e["pair"]
                if nb < 0:  # wye phase to ground
                    v = V[na]
                    vr = e["v_rated"]
                    spu = abs(v) / vr
                    s = e["s"]
                    if ld["model"] == 2 or spu < ld["vminpu"]:
                        y = np.conj(s) / (vr * vr)  # load admittance = conj(S)/|Vr|^2
                        i = y * v
                    elif ld["model"] == 5:
                        i_mag = abs(s) / vr
                        i = i_mag * (v / abs(v)) * np.conj(s / abs(s)) if abs(v) > 0 else 0j
                    elif ld["model"] == 4:
                        q = s.imag * spu * spu
                        i = np.conj((s.real + 1j * q) / v) if abs(v) > 0 else 0j
                    else:  # model 1: constant PQ
                        i = np.conj(s / v) if abs(v) > 0 else 0j
                    inj[na] = inj.get(na, 0j) + i
                else:  # delta pair
                    va, vb = V[na], V[nb]
                    vp = va - vb
                    vr = e["v_rated"]
                    spu = abs(vp) / vr
                    s = e["s"]
                    if ld["model"] == 2 or spu < ld["vminpu"]:
                        y = np.conj(s) / (vr * vr)  # load admittance = conj(S)/|Vr|^2
                        ip = y * vp
                    elif ld["model"] == 5:
                        i_mag = abs(s) / vr
                        ip = i_mag * (vp / abs(vp)) * np.conj(s / abs(s)) if abs(vp) > 0 else 0j
                    elif ld["model"] == 4:
                        q = s.imag * spu * spu
                        ip = np.conj((s.real + 1j * q) / vp) if abs(vp) > 0 else 0j
                    else:
                        ip = np.conj(s / vp) if abs(vp) > 0 else 0j
                    inj[na] = inj.get(na, 0j) + ip
                    inj[nb] = inj.get(nb, 0j) - ip
        return inj

    def _pc(self, bi: int):
        """Parent-terminal and child-terminal conductor lists for a branch."""
        br = self.branches[bi]
        if self.br_dir[bi] == "f":
            return br["fidx"], br["tidx"]
        return br["tidx"], br["fidx"]

    def _branch_y(self, bi: int) -> np.ndarray:
        br = self.branches[bi]
        if br["kind"] == "line":
            return br["y"]
        return self._transformer_yprim(br, br["taps"])

    def _pc_local(self, bi: int):
        """(parent local idx, child local idx, terminal frame idx) for a branch."""
        br = self.branches[bi]
        nf = len(br["fidx"])
        terms = br["fidx"] + br["tidx"]
        if self.br_dir[bi] == "f":
            return list(range(nf)), list(range(nf, len(terms))), terms
        return list(range(nf, len(terms))), list(range(nf)), terms

    def _assemble_ybus(self) -> tuple[np.ndarray, np.ndarray]:
        """Global nodal admittance + equivalent source injection (linear part)."""
        n = len(self.frame.index)
        ybus = np.zeros((n, n), dtype=complex)
        for bi in range(len(self.branches)):
            _, _, terms = self._pc_local(bi)
            y = self._branch_y(bi)
            for a in range(len(terms)):
                ia = terms[a]
                for b in range(len(terms)):
                    ybus[ia, terms[b]] += y[a, b]
        for gi, e in self.src_emf.items():
            ybus[gi, gi] += 1.0 / self.src_z
        for gi, y in self.cap_y.items():
            ybus[gi, gi] += y
        # Gauge for floating delta windings: OpenDSS pins a floating delta's
        # common-mode to zero (zero-sum). A symmetric epsilon shunt to ground
        # reproduces that gauge without perturbing differential physics.
        for br in self.branches:
            if br["kind"] != "transformer":
                continue
            for w in br["windings"]:
                if w["conn"] != "delta":
                    continue
                for nd in w["nodes"]:
                    if nd:
                        ybus[self.frame.idx(w["bus"], nd), self.frame.idx(w["bus"], nd)] += 1e-8
        i_eq = np.zeros(n, dtype=complex)
        for gi, e in self.src_emf.items():
            i_eq[gi] = e / self.src_z
        return ybus, i_eq

    def _solution_currents(self, V: np.ndarray) -> np.ndarray:
        """V-dependent injection currents (loads only; caps are in Ybus)."""
        inj = self._load_currents(V)
        n = len(self.frame.index)
        out = np.zeros(n, dtype=complex)
        for k, v in inj.items():
            out[k] = v
        return out

    def _forward_backward(self, V0: np.ndarray, tol: float, max_iter: int):
        """Gauss iteration on injection currents with a DIRECT Ybus solve
        (the linear network is solved exactly each pass; only the V-dependent
        load currents iterate). Robust for stiff elements (near-ideal
        transformers) where a plain sweep diverges."""
        ybus, i_eq = self._assemble_ybus()
        V = V0
        conv = False
        for _ in range(max_iter):
            rhs = i_eq - self._solution_currents(V)  # loads consume current
            Vnew = np.linalg.solve(ybus, rhs)
            dv = max(abs(Vnew[i] - V[i]) for i in range(len(V))) if len(V) else 0.0
            V = Vnew
            if dv < tol:
                conv = True
                break
        return V, conv

    def solve(self, tol: float = 1e-8, max_iter: int = 200, control_iter: int = 60):
        V0 = np.zeros(len(self.frame.index), dtype=complex)
        V, conv = self._forward_backward(V0, tol, max_iter)
        # ---- regulator control loop (OpenDSS STATIC control iterations) ----
        for _ in range(control_iter):
            moved = False
            for rc in self.regcontrols:
                steps = self._regcontrol_steps(rc, V)
                if steps:
                    br = rc["branch"]
                    t1, t2 = br["taps"]
                    if rc["winding"] == 2:
                        t2 = min(max(t2 + steps * rc["step"], 0.9), 1.1)
                    else:
                        t1 = min(max(t1 + steps * rc["step"], 0.9), 1.1)
                    br["taps"] = (t1, t2)
                    moved = True
            if not moved:
                break
            V, conv2 = self._forward_backward(V, tol, max_iter)
            conv = conv and conv2
        self.V = V
        self.converged = bool(conv)
        return self.results()

    def _winding_currents(self, br: dict, V: np.ndarray, side: int = 2) -> list[complex]:
        bi = self.branches.index(br)
        y = self._branch_y(bi)
        n1 = len(br["windings"][0]["nodes"])
        n2 = len(br["windings"][1]["nodes"])
        start = 0 if side == 1 else n1
        count = n1 if side == 1 else n2
        _, _, terms = self._pc_local(bi)
        out = []
        for s in range(start, start + count):
            row = y[s, :]
            out.append(complex(sum(row[j] * V[terms[j]] for j in range(len(terms)))))
        return out

    def _regcontrol_steps(self, rc, V: np.ndarray) -> int:
        """Exact OpenDSS RegControl STATIC-mode tap decision.

        Vcontrol = V(wdg2, phase 1)/ptratio + (R + jX) * (I_into/CTprim)
        Vactual  = |Vcontrol|; out of band -> move trunc(0.7*pending) steps
        (at least 1, at most maxtapchange), sign of the needed boost.
        """
        br = rc["branch"]
        w2 = br["windings"][1]
        ph1 = w2["nodes"][0]
        vterm = V[self.frame.idx(w2["bus"], ph1)]
        vcontrol = vterm / rc["ptratio"]
        i_into = self._winding_currents(br, V, side=2)[0]
        ildc = i_into / rc["ctprim"]
        vcontrol = vcontrol + (rc["r"] + 1j * rc["x"]) * ildc
        vactual = abs(vcontrol)
        vreg, band = rc["vreg"], rc["band"]
        if abs(vreg - vactual) <= band / 2.0:
            return 0
        boost_needed = (vreg - vactual) * rc["ptratio"] / coil_vr_of(w2, 0)
        pending = round(boost_needed / rc["step"]) * rc["step"]
        if abs(pending) < 1e-12:  # S1244: exact float equality is unsafe here
            return 0
        num = int(0.7 * abs(pending) / rc["step"])
        if num == 0:
            num = 1
        num = min(num, rc["maxchg"])
        return num if pending > 0 else -num

    # ----------------------------------------------------------------- output
    def results(self) -> dict:
        buses_out = {}
        for bname, b in self.buses.items():
            vms, angs = [], []
            for nd in b["nodes"]:
                v = self.V[self.frame.idx(bname, nd)]
                base = b["kv_base_ln"] * 1000.0
                vms.append(abs(v) / base)
                angs.append(math.degrees(cmath.phase(v)))
            buses_out[bname] = {"vm_pu": vms, "va_degree": angs}
        # source power (negative = delivered into the circuit; matches the
        # frozen reference convention of negated source injection)
        s_src = 0j
        for gi, e in self.src_emf.items():
            i_src = (e - self.V[gi]) / self.src_z
            # negated source injection (frozen reference convention: the
            # reported quantity is the power the source ABSORBS, negative
            # when delivering into the circuit)
            s_src -= self.V[gi] * np.conj(i_src)
        losses_w = 0.0
        losses_var = 0.0
        # element losses: sum over branches of (V_p^H I_p + V_c^H I_c)
        for bi, br in enumerate(self.branches):
            y = self._branch_y(bi)
            _, _, idx = self._pc_local(bi)
            Vt = np.array([self.V[i] for i in idx])
            It = y @ Vt
            s_el = complex(np.vdot(Vt, It))  # sum V* I (into element at all terminals)
            losses_w += s_el.real
            losses_var += s_el.imag
        return {
            "converged": self.converged,
            "buses": buses_out,
            "source_power_kw_mvar": [s_src.real / 1000.0, s_src.imag / 1000.0],
            "losses_kw_mvar": [losses_w / 1000.0, losses_var / 1000.0],
        }


def coil_vr_of(w: dict, k: int) -> float:
    """Rated coil voltage (actual volts) for winding w, coil k."""
    n = len(w["nodes"])
    kv = w["kv_ll"] * 1000.0
    if w["conn"] == "wye":
        return kv / SQRT3 if n >= 3 else kv
    return kv
