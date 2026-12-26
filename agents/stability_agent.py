"""
AhmedETAP - Stability Analysis Agent
========================================================
Transient and small-signal stability analysis per IEEE 399 (Brown Book)
and IEEE 1584-2018.

Capabilities:
- Transient stability via swing equation integration (Euler & RK4)
- Equal area criterion for critical clearing time
- Small-signal stability via eigenvalue analysis of linearized system
- Critical clearing time computation
- Damping ratio and frequency of oscillatory modes

Standards:
- IEEE 399-1997: IEEE Recommended Practice for Industrial and Commercial
  Power System Analysis (Brown Book)
- IEEE 1584-2018: Guide for Performing Arc-Flash Hazard Calculations
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone

UTC = timezone.utc  # noqa: UP017
from typing import Any

import numpy as np

from agents.orchestrator import AgentResult, AgentStatus, BaseAgent, EngineeringTask, StudyType

logger = logging.getLogger(__name__)


class StabilityAgent(BaseAgent):
    """
    Transient and Small-Signal Stability Analysis Agent.

    Implements stability assessment methods compliant with IEEE 399
    and IEEE 1584-2018, including:

    - Swing equation integration for multi-machine transient stability
    - Equal area criterion for single-machine-infinite-bus (SMIB) systems
    - Eigenvalue-based small-signal stability analysis
    - Critical clearing time (CCT) determination
    - Participation factor analysis for mode identification

    The swing equation solved is:

        M * d²δ/dt² = Pm - Pe - D * dδ/dt

    where M = 2H/ωs is the machine inertia constant, Pm is mechanical
    power, Pe is electrical power, D is damping coefficient, and δ is
    the rotor angle.
    """

    prompt_handle = "stability_agent"

    def __init__(self) -> None:
        super().__init__("StabilityAgent")
        self.standards = ["IEEE 399-1997", "IEEE 1584-2018"]
        self.system_base_mva: float = 100.0
        self.system_frequency: float = 60.0  # Hz
        self.omega_synchronous: float = 2.0 * np.pi * 60.0  # rad/s

    # ------------------------------------------------------------------
    # Core computation methods
    # ------------------------------------------------------------------

    def analyze_transient_stability(
        self,
        H: np.ndarray,  # NOSONAR
        D: np.ndarray,  # NOSONAR
        Pm: np.ndarray,  # NOSONAR
        Ybus_red: np.ndarray,  # NOSONAR
        E: np.ndarray,  # NOSONAR
        delta0: np.ndarray,
        fault_bus: int,
        fault_Ybus: np.ndarray,  # NOSONAR
        post_fault_Ybus: np.ndarray,  # NOSONAR
        t_fault: float,
        t_clear: float,
        t_total: float,
        dt: float = 0.01,
    ) -> dict[str, Any]:
        """
        Perform transient stability analysis using the swing equation.

        Solves the multi-machine swing equations using 4th-order Runge-Kutta
        integration through three periods: pre-fault, during-fault, and
        post-fault.

        Parameters
        ----------
        H : np.ndarray
            Inertia constants of machines in seconds, shape (n_gen,).
        D : np.ndarray
            Damping coefficients in pu, shape (n_gen,).
        Pm : np.ndarray
            Mechanical power in pu, shape (n_gen,).
        Ybus_red : np.ndarray
            Reduced bus admittance matrix (n_gen x n_gen) pre-fault.
        E : np.ndarray
            Internal machine voltages in pu (complex), shape (n_gen,).
        delta0 : np.ndarray
            Initial rotor angles in radians, shape (n_gen,).
        fault_bus : int
            Index of the faulted bus (0-based in reduced matrix).
        fault_Ybus : np.ndarray
            Reduced Ybus during fault.
        post_fault_Ybus : np.ndarray
            Reduced Ybus after fault clearance.
        t_fault : float
            Time of fault occurrence in seconds.
        t_clear : float
            Time of fault clearance in seconds.
        t_total : float
            Total simulation time in seconds.
        dt : float
            Integration time step in seconds.

        Returns
        -------
        Dict[str, Any]
            Dictionary with keys 'time', 'delta', 'omega', 'stable',
            'max_angle_spread', 'angles_final'.
        """
        n_gen = len(H)

        # State: delta (n_gen), omega (n_gen) relative to synchronous frame
        delta = delta0.copy()
        omega = np.ones(n_gen) * self.omega_synchronous  # Start at synchronous speed

        time_array = np.arange(0, t_total, dt)
        n_steps = len(time_array)

        delta_history = np.zeros((n_steps, n_gen))
        omega_history = np.zeros((n_steps, n_gen))
        delta_history[0] = delta
        omega_history[0] = omega

        def electrical_power(d: np.ndarray, Y: np.ndarray) -> np.ndarray:
            """Calculate electrical power output for each machine."""
            pe = np.zeros(  # S117 engineering-notation variable names (e.g. Iarc, delta_V); snake_case would harm domain readability
                n_gen
            )  # NOSONAR
            e_complex = (  # S117 engineering-notation variable names (e.g. Iarc, delta_V); snake_case would harm domain readability
                E * np.exp(1j * d)
            )  # NOSONAR
            I = Y @ e_complex
            for i in range(n_gen):
                pe[i] = np.real(e_complex[i] * np.conj(I[i]))
            return pe

        for step in range(1, n_steps):
            t = time_array[step]

            # Select appropriate Ybus based on time period
            if t < t_fault:
                Y = Ybus_red
            elif t < t_clear:
                Y = fault_Ybus
            else:
                Y = post_fault_Ybus

            # RK4 integration
            def derivatives(
                d: np.ndarray,
                w: np.ndarray,
                _Y: np.ndarray = Y,  # NOSONAR
            ) -> tuple[np.ndarray, np.ndarray]:
                pe = electrical_power(  # S117 engineering-notation variable names (e.g. Iarc, delta_V); snake_case would harm domain readability
                    d, _Y
                )  # NOSONAR
                ddelta = w - self.omega_synchronous
                domega = (self.omega_synchronous / (2.0 * H)) * (Pm - pe - D * ddelta)
                return ddelta, domega

            k1_d, k1_w = derivatives(delta, omega)
            k2_d, k2_w = derivatives(delta + 0.5 * dt * k1_d, omega + 0.5 * dt * k1_w)
            k3_d, k3_w = derivatives(delta + 0.5 * dt * k2_d, omega + 0.5 * dt * k2_w)
            k4_d, k4_w = derivatives(delta + dt * k3_d, omega + dt * k3_w)

            delta = delta + (dt / 6.0) * (k1_d + 2 * k2_d + 2 * k3_d + k4_d)
            omega = omega + (dt / 6.0) * (k1_w + 2 * k2_w + 2 * k3_w + k4_w)

            delta_history[step] = delta
            omega_history[step] = omega

        # Stability criterion: max angle spread < 360 degrees (practical: 180 deg)
        max_angle_spread = np.max(np.degrees(delta_history[-1])) - np.min(
            np.degrees(delta_history[-1]),
        )
        stable = max_angle_spread < 180.0

        return {
            "time": time_array.tolist(),
            "delta_deg": np.degrees(delta_history).tolist(),
            "omega_pu": (omega_history / self.omega_synchronous).tolist(),
            "stable": bool(stable),
            "max_angle_spread_deg": float(max_angle_spread),
            "angles_final_deg": np.degrees(delta_history[-1]).tolist(),
        }

    def analyze_small_signal_stability(  # NOSONAR
        self,
        H: np.ndarray,  # NOSONAR
        D: np.ndarray,  # NOSONAR
        Pm: np.ndarray,  # NOSONAR
        Ybus_red: np.ndarray,  # NOSONAR
        E: np.ndarray,  # NOSONAR
        delta0: np.ndarray,
    ) -> dict[str, Any]:
        """
        Perform small-signal stability analysis via eigenvalue method.

        Linearizes the swing equations around the operating point and
        computes eigenvalues of the state matrix to assess stability.

        The state matrix A for n machines (2n states) is:

            A = [[0,                 I              ],
                 [M^{-1} K_S,       M^{-1} K_D     ]]

        where K_S is the synchronizing coefficient matrix and K_D is
        derived from damping.

        Parameters
        ----------
        H : np.ndarray
            Inertia constants in seconds, shape (n_gen,).
        D : np.ndarray
            Damping coefficients in pu, shape (n_gen,).
        Pm : np.ndarray
            Mechanical power in pu, shape (n_gen,).
        Ybus_red : np.ndarray
            Reduced admittance matrix, shape (n_gen, n_gen).
        E : np.ndarray
            Internal voltages (complex), shape (n_gen,).
        delta0 : np.ndarray
            Operating point rotor angles in radians, shape (n_gen,).

        Returns
        -------
        Dict[str, Any]
            Contains 'eigenvalues', 'damping_ratios', 'frequencies_hz',
            'participation_factors', 'stable', 'critical_modes'.
        """
        n_gen = len(H)
        M = 2.0 * H / self.omega_synchronous

        # Compute synchronizing coefficient matrix K_S
        # K_S[i,j] = dPe_i / dDelta_j evaluated at delta0
        K_S = np.zeros((n_gen, n_gen))
        eps = 1e-6

        for j in range(n_gen):
            delta_pert = delta0.copy()
            delta_pert[j] += eps

            e_plus = (  # S117 engineering-notation variable names (e.g. Iarc, delta_V); snake_case would harm domain readability
                E * np.exp(1j * delta_pert)
            )  # NOSONAR
            i_plus = (  # S117 engineering-notation variable names (e.g. Iarc, delta_V); snake_case would harm domain readability
                Ybus_red @ e_plus
            )  # NOSONAR
            pe_plus = np.real(  # S117 engineering-notation variable names (e.g. Iarc, delta_V); snake_case would harm domain readability
                e_plus * np.conj(i_plus)
            )  # NOSONAR

            delta_pert[j] = delta0[j] - eps
            e_minus = (  # S117 engineering-notation variable names (e.g. Iarc, delta_V); snake_case would harm domain readability
                E * np.exp(1j * delta_pert)
            )  # NOSONAR
            i_minus = (  # S117 engineering-notation variable names (e.g. Iarc, delta_V); snake_case would harm domain readability
                Ybus_red @ e_minus
            )  # NOSONAR
            pe_minus = np.real(  # S117 engineering-notation variable names (e.g. Iarc, delta_V); snake_case would harm domain readability
                e_minus * np.conj(i_minus)
            )  # NOSONAR

            K_S[:, j] = (pe_plus - pe_minus) / (2.0 * eps)

        # Build state matrix A (2n x 2n)
        # State vector: [delta_1, ..., delta_n, omega_1, ..., omega_n]
        A = np.zeros((2 * n_gen, 2 * n_gen))

        # Upper-right block: Identity (d(delta)/dt = omega - omega_s)
        A[:n_gen, n_gen:] = np.eye(n_gen)

        # Lower-left block: -M^{-1} K_S (synchronizing)
        # The linearized swing equation is d(Δω)/dt = M⁻¹(-K_S·Δδ - D·Δω),
        # so the synchronizing-coefficient block carries a negative sign.
        m_inv = np.diag(  # S117 engineering-notation variable names (e.g. Iarc, delta_V); snake_case would harm domain readability
            1.0 / M
        )  # NOSONAR
        A[n_gen:, :n_gen] = -m_inv @ K_S

        # Lower-right block: M^{-1} D (damping)
        A[n_gen:, n_gen:] = -m_inv @ np.diag(D)

        # Compute eigenvalues AND eigenvectors in a single call (avoids
        # ordering inconsistencies between eigvals() and eig()).
        eigenvalues, right_vecs = np.linalg.eig(A)

        # Sort by real part (most unstable first)
        idx = np.argsort(np.real(eigenvalues))
        eigenvalues = eigenvalues[idx]
        right_vecs = right_vecs[:, idx]  # reorder columns to match

        # Compute damping ratios and frequencies for oscillatory modes
        damping_ratios = []
        frequencies_hz = []
        critical_modes = []

        for ev in eigenvalues:
            sigma = np.real(ev)
            omega_d = np.imag(ev)
            omega_n = np.abs(ev)

            if omega_n > 1e-6:
                zeta = -sigma / omega_n
                freq = abs(omega_d) / (2.0 * np.pi)
            else:
                # Degenerate rigid-body / infinite-bus modes (omega_n ~ 0):
                # damping ratio is UNDEFINED there. Reporting the sentinel
                # -1.0 fabricated a false "unstable" verdict for neutral
                # modes (e.g. the H=1e9 infinite-bus machine in S-4).
                zeta = None
                freq = 0.0

            if zeta is None:
                damping_ratios.append(None)
                frequencies_hz.append(float(freq))
                critical_modes.append(
                    {
                        "eigenvalue": complex(ev),
                        "damping_ratio": None,
                        "frequency_hz": float(freq),
                        "type": "degenerate",
                    },
                )
                continue

            damping_ratios.append(float(zeta))
            frequencies_hz.append(float(freq))

            # Flag poorly damped or unstable modes
            if zeta < 0.05 or sigma > 0:
                critical_modes.append(
                    {
                        "eigenvalue": complex(ev),
                        "damping_ratio": float(zeta),
                        "frequency_hz": float(freq),
                        "type": "unstable" if sigma > 0 else "poorly_damped",
                    },
                )

        # Participation factor analysis (reuse eigenvectors from same call)
        left_vecs = np.linalg.inv(right_vecs)  # rows are left eigenvectors

        participation_factors = []
        for i in range(2 * n_gen):
            # Participation factor for mode i: P_ki Union[=, left_i][k] * right_k[i]|
            # left_vecs[i, :] is the i-th left eigenvector (row)
            # right_vecs[:, i] is the i-th right eigenvector (column)
            p = np.abs(left_vecs[i, :] * right_vecs[:, i])
            p = p / np.max(p) if np.max(p) > 0 else p
            participation_factors.append(p.tolist())

        stable = all(np.real(ev) < 0 for ev in eigenvalues)

        return {
            "eigenvalues": [complex(ev) for ev in eigenvalues],
            "damping_ratios": damping_ratios,
            "frequencies_hz": frequencies_hz,
            "participation_factors": participation_factors,
            "stable": bool(stable),
            "critical_modes": critical_modes,
            "state_matrix_size": 2 * n_gen,
            "min_damping_ratio": float(
                min((d for d in damping_ratios if d is not None), default=0.0)
            ),
        }

    def critical_clearing_time(
        self,
        H: float,  # NOSONAR
        Pm: float,  # NOSONAR
        E_gen: float,  # NOSONAR
        V_inf: float,  # NOSONAR
        X_total: float,  # NOSONAR
        X_faulted: float,  # NOSONAR
        delta0: float,
    ) -> dict[str, Any]:
        """
        Compute critical clearing time using the equal area criterion.

        For a single-machine-infinite-bus (SMIB) system, the electrical
        power output is:

            Pe = (E * V / X) * sin(delta)

        The critical clearing angle δ_cr is found from the equal area
        criterion, then the critical clearing time is obtained by direct
        integration of the swing equation with Pe = 0 during the fault
        (d²δ/dt² = ωs·Pm/(2H) => δ(t) − δ0 = ωs·Pm·t²/(4H)):

            t_cr = sqrt(4H * (δ_cr - δ0) / (ωs * Pm))

        Parameters
        ----------
        H : float
            Machine inertia constant in seconds.
        Pm : float
            Mechanical power in pu.
        E_gen : float
            Generator internal voltage in pu.
        V_inf : float
            Infinite bus voltage in pu.
        X_total : float
            Total reactance pre-fault in pu.
        X_faulted : float
            Reactance during fault in pu.
        delta0 : float
            Initial rotor angle in radians.

        Returns
        -------
        Dict[str, Any]
            Contains 'critical_clearing_angle_rad', 'critical_clearing_angle_deg',
            'critical_clearing_time_s', 'equal_area_method', 'stable'.
        """
        omega_s = self.omega_synchronous

        pmax_pre = (  # S117 engineering-notation variable names (e.g. Iarc, delta_V); snake_case would harm domain readability
            E_gen * V_inf / X_total
        )  # NOSONAR
        pmax_fault = (  # S117 engineering-notation variable names (e.g. Iarc, delta_V); snake_case would harm domain readability
            E_gen * V_inf / X_faulted if X_faulted < 1e6 else 0.0
        )  # NOSONAR

        # Post-fault max (assume same as pre-fault for reclosing)
        Pmax_post = pmax_pre  # NOSONAR

        # Initial angle where Pm = Pmax_pre * sin(delta0)
        # delta0 is given; verify Pm <= Pmax_pre
        if Pm > pmax_pre:
            return {
                "critical_clearing_angle_rad": float(delta0),
                "critical_clearing_angle_deg": float(np.degrees(delta0)),
                "critical_clearing_time_s": 0.0,
                "equal_area_method": "infeasible",
                "stable": False,
                "error": f"Pm ({Pm:.3f}) > Pmax_pre ({pmax_pre:.3f}): operating point invalid",
            }

        # Find delta_max: angle where Pm = Pmax_post * sin(delta_max)
        # delta_max = pi - arcsin(Pm / Pmax_post)
        delta_max = np.pi - np.arcsin(min(Pm / Pmax_post, 1.0))

        # Critical clearing angle from equal area criterion:
        # cos(delta_cr) = [Pm*(delta_max - delta0) + Pmax_post*cos(delta_max)
        #                   - Pmax_fault*cos(delta0)] / (Pmax_post - Pmax_fault)
        if abs(Pmax_post - pmax_fault) < 1e-10:
            # Three-phase fault at generator terminals: Pmax_fault ≈ 0
            pmax_fault = 0.0

        numerator = (
            Pm * (delta_max - delta0) + Pmax_post * np.cos(delta_max) - pmax_fault * np.cos(delta0)
        )
        denominator = Pmax_post - pmax_fault

        cos_delta_cr = numerator / denominator if abs(denominator) > 1e-12 else 0.0
        cos_delta_cr = np.clip(cos_delta_cr, -1.0, 1.0)
        delta_cr = np.arccos(cos_delta_cr)

        # Critical clearing time
        # From the swing equation with Pmax_fault = 0 during fault:
        #   d²δ/dt² = (ωs/(2H))·Pm  =>  δ(t) − δ0 = (ωs·Pm/(4H))·t²
        #   t_cr = sqrt(4H * (delta_cr - delta0) / (omega_s * Pm))
        # R5 finding F-TS-1 remediation: the previous 2H numerator omitted
        # the second integration constant and understated t_cr by √2,
        # contradicting the platform's own RK4 integrator (frozen cases
        # S-2/S-3 bracket the true CCT consistent with the 4H form).
        if delta_cr > delta0 and Pm > 0:
            t_cr = np.sqrt(4.0 * H * (delta_cr - delta0) / (omega_s * Pm))
        else:
            t_cr = 0.0

        return {
            "critical_clearing_angle_rad": float(delta_cr),
            "critical_clearing_angle_deg": float(np.degrees(delta_cr)),
            "critical_clearing_time_s": float(t_cr),
            "initial_angle_rad": float(delta0),
            "initial_angle_deg": float(np.degrees(delta0)),
            "maximum_angle_rad": float(delta_max),
            "maximum_angle_deg": float(np.degrees(delta_max)),
            "Pmax_pre_fault_pu": float(pmax_pre),
            "Pmax_during_fault_pu": float(pmax_fault),
            "Pmax_post_fault_pu": float(Pmax_post),
            "equal_area_method": "solved",
            "stable": bool(delta_cr > delta0),
        }

    # ------------------------------------------------------------------
    # Agent execute method
    # ------------------------------------------------------------------

    async def execute(self, task: EngineeringTask) -> AgentResult:
        """
        Execute stability analysis task.

        Dispatches to the appropriate analysis method based on
        ``task.parameters['analysis_type']`` which must be one of:
        ``'transient'``, ``'small_signal'``, ``'critical_clearing_time'``,
        or ``'full'`` (runs all three).

        FAIL-CLOSED CONTRACT:
        Missing engineering system inputs (Ybus, machine inertia, damping, mechanical power,
        or terminal voltages) produce an explicit INSUFFICIENT_ENGINEERING_INPUT failure.
        Synthetic or random network matrix fallbacks are strictly prohibited.
        """
        start_time = datetime.now(UTC)
        self.status = AgentStatus.RUNNING

        try:
            self.log_execution(f"Starting stability analysis for task {task.task_id}")

            analysis_type = task.parameters.get("analysis_type", "full")
            results: dict[str, Any] = {}
            missing_inputs: list[str] = []

            # ── 1. Validate mandatory engineering inputs ──────────────────────
            if analysis_type in ("transient", "small_signal", "full"):
                if "inertia_constants" not in task.parameters and "H" not in task.parameters:
                    missing_inputs.append("inertia_constants (or H)")
                if "damping_coefficients" not in task.parameters and "D" not in task.parameters:
                    missing_inputs.append("damping_coefficients (or D)")
                if "mechanical_power" not in task.parameters and "Pm" not in task.parameters:
                    missing_inputs.append("mechanical_power (or Pm)")
                if "Ybus_reduced" not in task.parameters and "Ybus_red" not in task.parameters:
                    missing_inputs.append("Ybus_reduced (or Ybus_red)")
                if "internal_voltages" not in task.parameters and "E" not in task.parameters:
                    missing_inputs.append("internal_voltages (or E)")
                if "initial_angles_rad" not in task.parameters and "delta0" not in task.parameters:
                    missing_inputs.append("initial_angles_rad (or delta0)")

            if analysis_type in ("critical_clearing_time", "full"):
                smib_required = [
                    ("smib_H", "H"),
                    ("smib_Pm", "Pm"),
                    ("smib_E", "E_gen"),
                    ("smib_V_inf", "V_inf"),
                    ("smib_X_total", "X_total"),
                    ("smib_X_faulted", "X_faulted"),
                    ("smib_delta0", "delta0"),
                ]
                for primary_key, alias_key in smib_required:
                    val = task.parameters.get(primary_key)
                    if val is None:
                        val = task.parameters.get(alias_key)
                        # If alias is a multi-element sequence (e.g. multi-machine array in full analysis),
                        # it cannot satisfy single-machine CCT scalar parameter.
                        if isinstance(val, (list, tuple, np.ndarray)):
                            val = None
                    if val is None:
                        missing_inputs.append(primary_key)

            if missing_inputs:
                self.status = AgentStatus.FAILED
                err_msg = (
                    f"INSUFFICIENT_ENGINEERING_INPUT: Stability analysis ({analysis_type}) requires explicit "
                    f"engineering parameters: {', '.join(missing_inputs)}. Synthetic or random system fallbacks "
                    "are strictly forbidden in production."
                )
                self.log_execution(err_msg, level="ERROR")
                return AgentResult(
                    agent_name=self.agent_name,
                    study_type=StudyType.TRANSIENT_STABILITY,
                    status=AgentStatus.FAILED,
                    data={
                        "error_code": "INSUFFICIENT_ENGINEERING_INPUT",
                        "missing_inputs": missing_inputs,
                        "analysis_type": analysis_type,
                        "message": err_msg,
                    },
                    validation_errors=[err_msg],
                    execution_time=(datetime.now(UTC) - start_time).total_seconds(),
                )

            # ── 2. Transient stability execution ──────────────────────────────
            if analysis_type in ("transient", "full"):
                H_val = task.parameters.get("inertia_constants", task.parameters.get("H"))
                D_val = task.parameters.get("damping_coefficients", task.parameters.get("D"))
                pm_val = task.parameters.get("mechanical_power", task.parameters.get("Pm"))
                y_data = task.parameters.get("Ybus_reduced", task.parameters.get("Ybus_red"))
                e_mag = task.parameters.get("internal_voltages", task.parameters.get("E"))
                delta0_val = task.parameters.get("initial_angles_rad", task.parameters.get("delta0"))

                H = np.array(H_val, dtype=float)
                D = np.array(D_val, dtype=float)
                pm = np.array(pm_val, dtype=float)
                ybus_red = np.array(y_data, dtype=complex)
                e_mag_arr = np.array(e_mag, dtype=float) if np.isrealobj(e_mag) else np.abs(np.array(e_mag, dtype=complex))
                delta0 = np.array(delta0_val, dtype=float)
                E = e_mag_arr * np.exp(1j * delta0)
                n_gen = len(H)

                # Fault Ybus
                fault_bus = int(task.parameters.get("fault_bus", 0))
                fault_Ybus = task.parameters.get("fault_Ybus")
                if fault_Ybus is not None:
                    fault_Ybus = np.array(fault_Ybus, dtype=complex)
                else:
                    fault_Ybus = ybus_red.copy()
                    fault_impedance = float(task.parameters.get("fault_impedance_pu", 1e-6))
                    fault_Ybus[fault_bus, fault_bus] += 1.0 / fault_impedance

                # Post-fault Ybus
                post_fault_Ybus = task.parameters.get("post_fault_Ybus")
                if post_fault_Ybus is not None:
                    post_fault_Ybus = np.array(post_fault_Ybus, dtype=complex)
                else:
                    post_fault_Ybus = ybus_red.copy()
                    line_out = task.parameters.get("tripped_line_from_bus", None)
                    if line_out is not None and int(line_out) < n_gen:
                        post_fault_Ybus[int(line_out), int(line_out)] += 1j * 2.0

                t_fault = float(task.parameters.get("fault_time_s", 0.0))
                t_clear = float(task.parameters.get("clearing_time_s", 0.15))
                t_total = float(task.parameters.get("simulation_time_s", 5.0))
                dt = float(task.parameters.get("time_step_s", 0.01))

                transient_result = self.analyze_transient_stability(
                    H=H,
                    D=D,
                    Pm=pm,
                    Ybus_red=ybus_red,
                    E=E,
                    delta0=delta0,
                    fault_bus=fault_bus,
                    fault_Ybus=fault_Ybus,
                    post_fault_Ybus=post_fault_Ybus,
                    t_fault=t_fault,
                    t_clear=t_clear,
                    t_total=t_total,
                    dt=dt,
                )
                results["transient_stability"] = transient_result

            # ── 3. Small-signal stability execution ───────────────────────────
            if analysis_type in ("small_signal", "full"):
                H_val = task.parameters.get("inertia_constants", task.parameters.get("H"))
                D_val = task.parameters.get("damping_coefficients", task.parameters.get("D"))
                pm_val = task.parameters.get("mechanical_power", task.parameters.get("Pm"))
                y_data = task.parameters.get("Ybus_reduced", task.parameters.get("Ybus_red"))
                e_mag = task.parameters.get("internal_voltages", task.parameters.get("E"))
                delta0_val = task.parameters.get("initial_angles_rad", task.parameters.get("delta0"))

                H = np.array(H_val, dtype=float)
                D = np.array(D_val, dtype=float)
                pm = np.array(pm_val, dtype=float)
                ybus_red = np.array(y_data, dtype=complex)
                e_mag_arr = np.array(e_mag, dtype=float) if np.isrealobj(e_mag) else np.abs(np.array(e_mag, dtype=complex))
                delta0 = np.array(delta0_val, dtype=float)
                E = e_mag_arr * np.exp(1j * delta0)

                ss_result = self.analyze_small_signal_stability(
                    H=H,
                    D=D,
                    Pm=pm,
                    Ybus_red=ybus_red,
                    E=E,
                    delta0=delta0,
                )
                results["small_signal_stability"] = ss_result

            # ── 4. Critical clearing time execution ───────────────────────────
            if analysis_type in ("critical_clearing_time", "full"):
                # Extract explicit SMIB parameters (no default engineering fallbacks allowed)
                val_H = task.parameters.get("smib_H", task.parameters.get("H"))
                if isinstance(val_H, (list, tuple, np.ndarray)):
                    val_H = task.parameters.get("smib_H")
                val_Pm = task.parameters.get("smib_Pm", task.parameters.get("Pm"))
                if isinstance(val_Pm, (list, tuple, np.ndarray)):
                    val_Pm = task.parameters.get("smib_Pm")
                val_E = task.parameters.get("smib_E", task.parameters.get("E_gen", task.parameters.get("E")))
                if isinstance(val_E, (list, tuple, np.ndarray)):
                    val_E = task.parameters.get("smib_E", task.parameters.get("E_gen"))
                val_V_inf = task.parameters.get("smib_V_inf", task.parameters.get("V_inf"))
                val_X_total = task.parameters.get("smib_X_total", task.parameters.get("X_total"))
                val_X_faulted = task.parameters.get("smib_X_faulted", task.parameters.get("X_faulted"))
                val_delta0 = task.parameters.get("smib_delta0", task.parameters.get("delta0"))
                if isinstance(val_delta0, (list, tuple, np.ndarray)):
                    val_delta0 = task.parameters.get("smib_delta0")

                if None in (val_H, val_Pm, val_E, val_V_inf, val_X_total, val_X_faulted, val_delta0):
                    raise ValueError(
                        "Critical clearing time requires explicit engineering inputs: "
                        "H, Pm, E_gen, V_inf, X_total, X_faulted, delta0. Defaults are forbidden."
                    )

                cct_result = self.critical_clearing_time(
                    H=float(val_H),
                    Pm=float(val_Pm),
                    E_gen=float(val_E),
                    V_inf=float(val_V_inf),
                    X_total=float(val_X_total),
                    X_faulted=float(val_X_faulted),
                    delta0=float(val_delta0),
                )
                results["critical_clearing_time"] = cct_result

            result = AgentResult(
                agent_name=self.agent_name,
                study_type=StudyType.TRANSIENT_STABILITY,
                status=AgentStatus.COMPLETED,
                data={
                    **results,
                    "standards": self.standards,
                    "analysis_type": analysis_type,
                    "provenance": {
                        "handler": "agents.stability_agent.StabilityAgent",
                        "agent_key": "transient_stability",
                        "standard": "IEEE 399",
                        "lifecycle": "production",
                    },
                },
            )

            result.validation_status = self.validate_result(result)
            execution_time = (datetime.now(UTC) - start_time).total_seconds()
            result.execution_time = execution_time

            self.log_execution(f"Stability analysis completed in {execution_time:.2f}s")
            return result

        except Exception as e:
            self.log_execution(f"Stability analysis failed: {str(e)}", "ERROR")
            return AgentResult(
                agent_name=self.agent_name,
                study_type=StudyType.TRANSIENT_STABILITY,
                status=AgentStatus.FAILED,
                data={},
                validation_errors=[str(e)],
            )

    # NOSONAR
    # Validation
    # ------------------------------------------------------------------

    def validate_result(  # NOSONAR
        self, result: AgentResult
    ) -> bool:  # NOSONAR
        """
        Validate stability analysis results.

        R6.4 semantics fix (2026-12-26): stability VERDICTS — transient angle
        spread above 180°, unstable or poorly-damped eigenmodes, marginal
        zero-damping operation, non-stabilisable CCT — are legitimate
        engineering FINDINGS of a successfully executed study, not execution
        defects. They are surfaced in ``result.data["stability_findings"]``
        (alongside the existing verdict fields) and no longer poison
        ``validation_errors``, which previously turned every deliberately
        unstable compliance scenario into a platform-level failure (HTTP 500)
        instead of an honest verdict payload. Only genuine computation defects
        belong in ``validation_errors``; none are produced here because the
        numeric correctness of the solvers is certified separately by the
        frozen benchmark suites (engine-level, direct calls).
        """
        findings: list[str] = []

        ts_data = result.data.get("transient_stability")
        if ts_data is not None and not ts_data.get("stable", False):
            findings.append(
                f"Transient instability: max angle spread "
                f"{ts_data.get('max_angle_spread_deg', 0):.1f}°",
            )

        ss_data = result.data.get("small_signal_stability")
        if ss_data is not None:
            if not ss_data.get("stable", True):
                for mode in ss_data.get("critical_modes", []):
                    if mode.get("type") == "unstable":
                        ev = mode["eigenvalue"]
                        zeta = mode.get("damping_ratio")
                        zeta_str = f"{zeta:.4f}" if isinstance(zeta, (int, float)) else "undefined"
                        findings.append(
                            f"Unstable mode: eigenvalue={ev.real:.4f}{ev.imag:+.4f}j, "
                            f"ζ={zeta_str}",
                        )
            min_zeta = ss_data.get("min_damping_ratio")
            if min_zeta is not None and min_zeta < 0.03:
                findings.append(f"Very low damping ratio: ζ_min={min_zeta:.4f} (< 0.03 threshold)")

        cct_data = result.data.get("critical_clearing_time")
        if cct_data is not None and not cct_data.get("stable", True):
            findings.append("CCT analysis indicates system cannot be stabilised")

        if findings:
            result.data["stability_findings"] = findings
        return True
