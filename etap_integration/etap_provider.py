from __future__ import annotations

"""
ETAP Provider Interface
=======================
Abstracts the ETAP execution layer to support both local COM (Windows)
and remote API-based (Linux) execution.
"""

import copy
import logging
import os
import sys
import time
from abc import ABC, abstractmethod
from enum import Enum
from typing import Any

import requests

from engine.resilience import CircuitBreaker, get_circuit_breaker

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------


def _is_etap_enabled() -> bool:
    """Check whether ETAP functionality is enabled via environment variable.

    All providers should use this single source of truth so that changing
    the env-var name or semantics requires only one edit.
    """
    return os.getenv("USE_ETAP", "false").lower() == "true"


def _is_production() -> bool:
    """Return True if the current environment is production or staging."""
    return os.getenv("ENV", os.getenv("APP_ENV", "development")).lower() in (
        "production",
        "prod",
        "staging",
    )


class ETAPStudyType(Enum):
    LOAD_FLOW = "LOAD_FLOW"
    SHORT_CIRCUIT = "SHORT_CIRCUIT"
    ARC_FLASH = "ARC_FLASH"
    HARMONIC_ANALYSIS = "HARMONIC_ANALYSIS"
    OPTIMAL_POWER_FLOW = "OPTIMAL_POWER_FLOW"
    MOTOR_STARTING = "MOTOR_STARTING"
    PROTECTION_COORDINATION = "PROTECTION_COORDINATION"
    TRANSIENT_STABILITY = "TRANSIENT_STABILITY"


class ETAPResult:
    def __init__(
        self,
        success: bool,
        data: dict[str, Any],
        warnings: list[str],
        errors: list[str],
        execution_time: float = 0.0,
        is_simulated: bool = False,
    ):
        self.success = success
        self.data = data
        self.warnings = warnings
        self.errors = errors
        self.execution_time = execution_time
        self.is_simulated = is_simulated


class IEtapProvider(ABC):
    @abstractmethod
    def execute_study(
        self,
        project_path: str,
        study_type: ETAPStudyType,
        visible: bool = False,
        parameters: dict[str, Any] | None = None,
    ) -> ETAPResult:
        """
        Execute a study on the configured ETAP backend.

        Concrete providers (Local, Remote, Mock, Null) must override.
        ``parameters`` carries study-specific inputs validated downstream
        against the per-study schema (see etap_com.STUDY_TYPE_PARAMETER_SCHEMAS).
        """
        ...

    def is_available(self) -> bool:
        """
        Return True if the underlying ETAP backend is reachable.

        Default returns False (no backend wired up).  Concrete providers
        override to probe their backend (COM Dispatch, /health endpoint,
        etc.).
        """
        return False

    def availability_status(self):
        """Return AvailabilityStatus 3-state enum for this provider.

        AVAILABLE   — backend confirmed reachable
        UNAVAILABLE — backend confirmed unreachable or explicitly disabled
        UNKNOWN     — probe timed out or could not determine state

        Default returns UNAVAILABLE (no backend wired up). Concrete
        providers override to use probe helpers from etap_availability.
        """
        from etap_integration.etap_availability import AvailabilityStatus

        return AvailabilityStatus.UNAVAILABLE


class LocalEtapProvider(IEtapProvider):
    """Windows-only provider using direct COM automation."""

    def __init__(self):
        self.use_etap = _is_etap_enabled()

        if not self.use_etap:
            self._available = False
            logger.info("Local ETAP provider disabled via USE_ETAP environment variable")
        else:
            self._available = sys.platform == "win32"
            if self._available:
                try:
                    from etap_integration.etap_com import ETAPAutomation  # noqa: F401
                except ImportError:
                    self._available = False
                    logger.warning("etap_com module not found or pywin32 missing")

    def is_available(self) -> bool:
        return self._available

    def availability_status(self):
        """3-state availability via COM probe.

        Uses etap_availability.probe_local_com_availability() with a 10 s
        timeout so callers get UNKNOWN (not False) when COM is reachable but
        slow to respond, rather than a spurious UNAVAILABLE.
        """
        from etap_integration.etap_availability import (
            AvailabilityStatus,
            probe_local_com_availability,
        )

        if not self.use_etap:
            return AvailabilityStatus.UNAVAILABLE
        if not self._available:
            # _available is False only when sys.platform != 'win32' or
            # ETAPAutomation import failed — both are confirmed UNAVAILABLE.
            return AvailabilityStatus.UNAVAILABLE
        # _available is True: platform is win32 and import OK — do live probe.
        return probe_local_com_availability()

    def execute_study(
        self,
        project_path: str,
        study_type: ETAPStudyType,
        visible: bool = False,
        parameters: dict[str, Any] | None = None,
    ) -> ETAPResult:
        if not self._available:
            return ETAPResult(
                False,
                {},
                [],
                ["Local ETAP automation not available or disabled"],
                0.0,
            )

        import time

        from etap_integration.etap_com import ETAPAutomation
        from etap_integration.etap_com import ETAPStudyType as ComStudyType

        # Map provider enum to COM enum
        com_study_type = ComStudyType[study_type.name]

        start_time = time.time()
        try:
            with ETAPAutomation(visible=visible) as etap:
                project = etap.open_project(project_path)
                if not project:
                    return ETAPResult(
                        False,
                        {},
                        [],
                        [f"Failed to open project: {project_path}"],
                        time.time() - start_time,
                    )

                result = project.run_study(com_study_type, **(parameters or {}))
                return ETAPResult(
                    result.success,
                    result.data,
                    result.warnings,
                    result.errors,
                    time.time() - start_time,
                )
        except Exception as e:
            return ETAPResult(False, {}, [], [str(e)], time.time() - start_time)


class RemoteEtapProvider(IEtapProvider):
    """Cross-platform provider that calls a remote Windows ETAP Worker.

    Features:
    - Retry with exponential backoff
    - Circuit breaker pattern (shared via engine.resilience)
    - Configurable timeouts
    """

    MAX_RETRIES = 3
    RETRY_DELAYS = [1, 2, 4]  # seconds - exponential backoff

    def __init__(self, worker_url: str, api_key: str):
        self.use_etap = _is_etap_enabled()

        if not self.use_etap:
            logger.info("Remote ETAP provider disabled via USE_ETAP environment variable")
            self.worker_url = ""
            self.api_key = ""
            self.circuit_breaker = get_circuit_breaker("etap_remote") or CircuitBreaker(
                "etap_remote", failure_threshold=5, recovery_timeout=60.0
            )
            return

        self.worker_url = worker_url.rstrip("/")
        self.api_key = api_key
        self.circuit_breaker = get_circuit_breaker("etap_remote") or CircuitBreaker(
            "etap_remote", failure_threshold=5, recovery_timeout=60.0
        )

    def is_available(self) -> bool:
        if not self.use_etap:
            return False
        try:
            response = requests.get(f"{self.worker_url}/health", timeout=5)
            return response.status_code == 200
        except Exception:
            return False

    def availability_status(self):
        """3-state availability via /health HTTP probe."""
        from etap_integration.etap_availability import (
            AvailabilityStatus,
            probe_remote_http_availability,
        )

        if not self.use_etap:
            return AvailabilityStatus.UNAVAILABLE
        if not self.worker_url:
            return AvailabilityStatus.UNAVAILABLE
        return probe_remote_http_availability(self.worker_url)

    def execute_study(
        self,
        project_path: str,
        study_type: ETAPStudyType,
        visible: bool = False,
        parameters: dict[str, Any] | None = None,
    ) -> ETAPResult:
        if not self.use_etap:
            return ETAPResult(
                False,
                {},
                [],
                ["Remote ETAP provider disabled via USE_ETAP environment variable"],
                0.0,
            )

        # Circuit breaker check — use shared CircuitBreaker from engine.resilience
        if self.circuit_breaker.get_state() == "OPEN":
            last_fail = self.circuit_breaker._last_failure_time or time.time()
            retry_secs = max(
                0, int(last_fail + self.circuit_breaker.recovery_timeout - time.time())
            )
            return ETAPResult(
                False,
                {},
                [],
                [
                    f"ETAP Worker circuit breaker is OPEN after {self.circuit_breaker._failure_count} consecutive failures. "
                    f"Retry after {retry_secs}s.",
                ],
                0.0,
            )

        payload = {
            "project_path": project_path,
            "study_type": study_type.name,
            "visible": visible,
            "parameters": parameters or {},
        }
        headers = {"Authorization": f"Bearer {self.api_key}"}

        last_error = None
        for attempt in range(self.MAX_RETRIES):
            try:
                response = requests.post(
                    f"{self.worker_url}/execute",
                    json=payload,
                    headers=headers,
                    timeout=300,
                )
                if response.status_code == 200:
                    data = response.json()
                    self.circuit_breaker.record_success()
                    return ETAPResult(
                        data["success"],
                        data["data"],
                        data["warnings"],
                        data["errors"],
                        data["execution_time"],
                    )
                else:
                    last_error = f"Worker returned error {response.status_code}: {response.text}"
                    logger.warning(
                        "RemoteEtapProvider attempt %d/%d failed: %s",
                        attempt + 1,
                        self.MAX_RETRIES,
                        last_error,
                    )
            except Exception as e:
                last_error = f"Failed to connect to ETAP Worker: {str(e)}"
                logger.warning(
                    "RemoteEtapProvider attempt %d/%d failed: %s",
                    attempt + 1,
                    self.MAX_RETRIES,
                    last_error,
                )

            # Apply exponential backoff between retries
            if attempt < self.MAX_RETRIES - 1:
                time.sleep(self.RETRY_DELAYS[attempt])

        # All retries exhausted
        self.circuit_breaker.record_failure()
        return ETAPResult(False, {}, [], [last_error or "All retry attempts exhausted"], 0.0)


class MockEtapProvider(IEtapProvider):
    """Mock provider for development and testing. Returns simulated ETAP results."""

    MOCK_RESULTS = {
        ETAPStudyType.LOAD_FLOW: {
            "converged": True,
            "buses": {
                "Bus1": {
                    "voltage_magnitude": 1.05,
                    "voltage_angle": 0.0,
                    "active_power": 50.0,
                    "reactive_power": 10.0,
                },
                "Bus2": {
                    "voltage_magnitude": 0.98,
                    "voltage_angle": -2.5,
                    "active_power": 0.0,
                    "reactive_power": 0.0,
                },
                "Bus3": {
                    "voltage_magnitude": 0.95,
                    "voltage_angle": -4.2,
                    "active_power": -80.0,
                    "reactive_power": -30.0,
                },
            },
            "branches": {
                "Line1-2": {
                    "active_power_from": 50.2,
                    "reactive_power_from": 10.5,
                    "current": 0.52,
                },
                "Line2-3": {"active_power_from": 30.1, "reactive_power_from": 8.2, "current": 0.31},
            },
            "iterations": 4,
        },
        ETAPStudyType.SHORT_CIRCUIT: {
            "fault_currents": {
                "Bus1": {
                    "three_phase_ka": 20.5,
                    "line_to_ground_ka": 18.2,
                    "line_to_line_ka": 17.7,
                    "double_line_to_ground_ka": 19.1,
                },
                "Bus2": {
                    "three_phase_ka": 15.3,
                    "line_to_ground_ka": 13.8,
                    "line_to_line_ka": 13.2,
                    "double_line_to_ground_ka": 14.5,
                },
            },
            "fault_type": "ThreePhase",
        },
        ETAPStudyType.ARC_FLASH: {
            "equipment_results": {
                "SWGR-1": {
                    "incident_energy_cal_cm2": 8.5,
                    "arc_flash_boundary_mm": 1200,
                    "ppe_level": "2",
                    "arc_duration_sec": 0.5,
                },
                "SWGR-2": {
                    "incident_energy_cal_cm2": 3.2,
                    "arc_flash_boundary_mm": 600,
                    "ppe_level": "1",
                    "arc_duration_sec": 0.3,
                },
            },
            "standard": "IEEE 1584-2018",
        },
        ETAPStudyType.HARMONIC_ANALYSIS: {
            "converged": True,
            "buses": {
                "Bus1": {
                    "voltage_thd_percent": 2.8,
                    "current_thd_percent": 4.5,
                    "fundamental_voltage_mag": 1.02,
                    "dominant_harmonic_order": 5,
                },
                "Bus2": {
                    "voltage_thd_percent": 3.1,
                    "current_thd_percent": 5.2,
                    "fundamental_voltage_mag": 0.98,
                    "dominant_harmonic_order": 7,
                },
            },
            "standard": "IEEE 519-2014",
            "total_harmonic_distortion_limit_percent": 5.0,
        },
        ETAPStudyType.OPTIMAL_POWER_FLOW: {
            "converged": True,
            "generators": {
                "Gen1": {
                    "active_power_mw": 47.5,
                    "reactive_power_mvar": 10.5,
                    "cost_per_hour": 135.0,
                },
                "Gen2": {
                    "active_power_mw": 95.0,
                    "reactive_power_mvar": 21.0,
                    "cost_per_hour": 270.0,
                },
            },
            "total_system_loss_mw": 2.25,
            "total_generation_cost_per_hour": 1250.50,
            "optimization_objective": "Minimize Losses",
        },
        ETAPStudyType.MOTOR_STARTING: {
            "converged": True,
            "motors": {
                "Motor1": {
                    "starting_current_multiplier": 6.0,
                    "acceleration_time_sec": 2.5,
                    "min_voltage_during_start_pu": 0.75,
                    "speed_at_end_of_start_percent": 100.0,
                },
                "Motor2": {
                    "starting_current_multiplier": 5.5,
                    "acceleration_time_sec": 3.1,
                    "min_voltage_during_start_pu": 0.82,
                    "speed_at_end_of_start_percent": 100.0,
                },
            },
            "voltage_dip_profile": {"max_dip_percent": 15.0, "recovery_time_sec": 1.2},
            "starting_method": "Across-the-Line",
        },
        ETAPStudyType.PROTECTION_COORDINATION: {
            "converged": True,
            "relay_pairs": {
                "Relay_UP_DOWN": {
                    "upstream_relay": "Relay_UP",
                    "downstream_relay": "Relay_DOWN",
                    "time_difference_sec": 0.45,
                    "coordinated": True,
                },
            },
            "settings": {
                "Relay_UP": {"pickup_amps": 100.0, "time_dial": 0.5, "curve_type": "CO-8"},
                "Relay_DOWN": {"pickup_amps": 80.0, "time_dial": 0.2, "curve_type": "CO-8"},
            },
            "fault_current_range_ka": [2.0, 5.0, 10.0, 20.0],
        },
    }

    def __init__(self):
        self.use_etap = _is_etap_enabled()
        if not self.use_etap:
            logger.info("Mock ETAP provider disabled via USE_ETAP environment variable")

        # ─── PRODUCTION GUARD ──────────────────────────────────────────────
        # Never return hardcoded mock results in production/staging.
        # Mock results contain fixed values (Bus1=1.05 pu, Bus2=0.98 pu, etc.)
        # that do NOT represent the actual power system. Using them in a real
        # deployment could lead to catastrophic engineering decisions.
        if _is_production():
            logger.critical(
                "MockEtapProvider BLOCKED in %s environment. "
                "ETAP_PROVIDER=mock must never be set in production. "
                "Use a real ETAP worker (ETAP_WORKER_URL) or native solvers.",
                os.getenv("ENV", os.getenv("APP_ENV", "development")),
            )

    def is_available(self) -> bool:
        if _is_production():
            return False
        return self.use_etap

    def availability_status(self):
        """MockEtapProvider is AVAILABLE in development, UNAVAILABLE in production."""
        from etap_integration.etap_availability import AvailabilityStatus

        if _is_production():
            return AvailabilityStatus.UNAVAILABLE
        return AvailabilityStatus.AVAILABLE if self.use_etap else AvailabilityStatus.UNAVAILABLE

    def execute_study(
        self,
        project_path: str,
        study_type: ETAPStudyType,
        visible: bool = False,
        parameters: dict[str, Any] | None = None,
    ) -> ETAPResult:
        if not self.use_etap:
            return ETAPResult(
                False,
                {},
                [],
                ["Mock ETAP provider disabled via USE_ETAP environment variable"],
                0.0,
                is_simulated=True,
            )

        # ─── Production guard — never return hardcoded mock results ─────────
        if _is_production():
            _env = os.getenv("ENV", os.getenv("APP_ENV", "development"))
            return ETAPResult(
                False,
                {},
                [],
                [
                    f"MockEtapProvider BLOCKED in {_env} environment. "
                    "ETAP_PROVIDER=mock must never be set in production."
                ],
                0.0,
                is_simulated=True,
            )

        import time

        start_time = time.time()

        mock_data: dict[str, Any] = copy.deepcopy(self.MOCK_RESULTS.get(study_type, {}))
        # Mark all mock results as simulated — warnings field alone may not be
        # surfaced in the UI. The is_simulated flag allows the frontend to show
        # a prominent red banner (see MockEtapProvider result handling).
        mock_data["is_simulated"] = True
        return ETAPResult(
            success=True,
            data=mock_data,
            warnings=["Using MockEtapProvider - results are simulated"],
            errors=[],
            execution_time=time.time() - start_time,
            is_simulated=True,
        )


class NullEtapProvider(IEtapProvider):
    """Fallback provider when no ETAP is available.

    ARCHITECTURE AUDIT FIX (F-05): Results now include sentinel markers
    so downstream agents and UI can detect that ETAP is unavailable and
    results are synthetic/empty.
    """

    # Sentinel for downstream detection
    IS_NULL_PROVIDER: bool = True

    def __init__(self):
        self.use_etap = _is_etap_enabled()
        if self.use_etap:
            logger.info("Null ETAP provider - ETAP is enabled but no provider available")

    def is_available(self) -> bool:
        return False

    def availability_status(self):
        """NullEtapProvider is always UNAVAILABLE — no backend wired."""
        from etap_integration.etap_availability import AvailabilityStatus

        return AvailabilityStatus.UNAVAILABLE

    def execute_study(
        self,
        project_path: str,
        study_type: ETAPStudyType,
        visible: bool = False,
        parameters: dict[str, Any] | None = None,
    ) -> ETAPResult:
        # F-05: Sentinel markers in result data
        _study_type_str = study_type.value if hasattr(study_type, "value") else str(study_type)
        _null_sentinel = {
            "_null_provider": True,
            "_warning": (
                "ETAP COM is not available on this platform. "
                "Results are synthetic/empty — do NOT use for engineering decisions."
            ),
            "_study_type": _study_type_str,
        }

        # F-05: CRITICAL alert in production — NullEtapProvider means no real
        # ETAP backend is available, which is a safety-critical gap for an
        # engineering platform. Every execute_study call that returns synthetic
        # results in production is logged at CRITICAL so alerting systems can page.
        if _is_production():
            logger.critical(
                "⚠️ F-05: NullEtapProvider.execute_study() called in PRODUCTION for "
                "study_type=%s. No real ETAP backend is available — results are "
                "synthetic/empty. This is a safety-critical observability gap. "
                "Configure ETAP_WORKER_URL or install ETAP COM.",
                study_type.value if hasattr(study_type, "value") else str(study_type),
            )

        if not self.use_etap:
            return ETAPResult(
                False,
                _null_sentinel,
                [],
                ["ETAP functionality is disabled via USE_ETAP environment variable"],
                0.0,
            )
        else:
            return ETAPResult(
                False,
                _null_sentinel,
                [],
                ["No ETAP provider configured or available — results are synthetic"],
                0.0,
            )


class RestEtapProvider(IEtapProvider):
    """DataHub etapAPI REST provider for server-side Auto-Build drawings.

    Surgical addition: selected ONLY via ``ETAP_PROVIDER=rest`` + configured
    ``ETAP_REST_URL``/``ETAP_REST_TOKEN``. No COM touched. Studies are NOT
    executed here — drawings flow through ``POST /api/v1/etap/draw/*``
    (dual-control). ``execute_study`` therefore fails closed with a pointer.
    """

    def __init__(self, client: Any | None = None):
        self.use_etap = _is_etap_enabled()
        self._client = client
        if self._client is None and self.use_etap:
            try:
                from etap_integration.etap_rest import get_rest_client_from_env

                self._client = get_rest_client_from_env()
            except Exception as e:
                logger.warning("RestEtapProvider unavailable: %s", e)
                self._client = None

    def is_available(self) -> bool:
        return bool(self.use_etap and self._client is not None)

    def availability_status(self):
        """Return 3-state AvailabilityStatus for DataHub REST provider."""
        from etap_integration.etap_availability import AvailabilityStatus

        if not self.use_etap or self._client is None:
            return AvailabilityStatus.UNAVAILABLE
        return AvailabilityStatus.AVAILABLE

    def execute_study(
        self,
        project_path: str,
        study_type: ETAPStudyType,
        visible: bool = False,
        parameters: dict[str, Any] | None = None,
    ) -> ETAPResult:
        return ETAPResult(
            False,
            {},
            [],
            ["RestEtapProvider serves drawings via POST /api/v1/etap/draw/*, not studies"],
            0.0,
        )


def get_etap_provider() -> IEtapProvider:
    """Factory method to get the appropriate provider based on environment.

    Priority:
    1. USE_ETAP=false -> NullEtapProvider (disabled)
    2. ETAP_PROVIDER=mock -> MockEtapProvider (for development/testing)
    3. ETAP_WORKER_URL + ETAP_WORKER_API_KEY -> RemoteEtapProvider
    4. Windows with pywin32 -> LocalEtapProvider
    5. Fallback -> NullEtapProvider
    """
    # Check if ETAP is explicitly disabled
    if os.getenv("USE_ETAP", "false").lower() == "false":
        logger.info("ETAP functionality disabled via USE_ETAP environment variable")
        return NullEtapProvider()

    provider_type = os.environ.get("ETAP_PROVIDER", "").lower()

    if provider_type == "mock":
        if _is_production():
            logger.critical(
                "MockEtapProvider BLOCKED in %s environment. "
                "ETAP_PROVIDER=mock must never be set in production. "
                "Falling back to NullEtapProvider.",
                os.getenv("ENV", os.getenv("APP_ENV", "development")),
            )
            return NullEtapProvider()
        logger.info("Using MockEtapProvider (development mode)")
        return MockEtapProvider()

    if provider_type == "rest":
        rest_provider = RestEtapProvider()
        if rest_provider.is_available():
            logger.info("Using RestEtapProvider (DataHub etapAPI drawings)")
            return rest_provider
        logger.warning(
            "RestEtapProvider requested but ETAP_REST_URL/TOKEN missing; falling through"
        )

    worker_url = os.environ.get("ETAP_WORKER_URL")
    api_key = os.environ.get("ETAP_WORKER_API_KEY")

    if worker_url and api_key:
        return RemoteEtapProvider(worker_url, api_key)

    if sys.platform == "win32":
        provider = LocalEtapProvider()
        if provider.is_available():
            return provider

    return NullEtapProvider()


# Backward-compatibility alias
ETAPProvider = get_etap_provider


# ---------------------------------------------------------------------------
# Canonical ETAP Executor (Phase 11)
# Adapts ETAP providers behind the canonical ExecutionOrchestrator contract
# ---------------------------------------------------------------------------


class ETAPExecutor:
    """Canonical ETAP Executor adapting ETAP providers behind the canonical contract.

    Target Architecture:
        ExecutionOrchestrator
               ↓
        ETAP Executor
               ↓
        ETAP Provider
               ↓
        Local / Remote / REST

    Invariants:
    - Mock ETAP ≠ production success (fails closed in production)
    - Null ETAP ≠ successful engineering result (returns explicit failure)
    - Unavailable ETAP ≠ successful execution (returns explicit error)
    - Production must fail closed. Never substitutes an ungrounded or synthetic result.
    """

    def __init__(self, provider: IEtapProvider | None = None):
        self._provider = provider or get_etap_provider()

    @property
    def provider(self) -> IEtapProvider:
        return self._provider

    def is_available(self) -> bool:
        """Probe underlying provider reachability with fail-closed production checks."""
        return self._provider.is_available()

    def availability_status(self):
        """Return 3-state AvailabilityStatus from underlying provider."""
        return self._provider.availability_status()

    def execute_study(
        self,
        project_path: str,
        study_type: ETAPStudyType | str,
        visible: bool = False,
        parameters: dict[str, Any] | None = None,
        execution_id: str | None = None,
        tenant_id: str | None = None,
    ) -> ETAPResult:
        """Execute a study on the configured ETAP provider with fail-closed safety."""
        # Normalize study type enum
        if isinstance(study_type, str):
            try:
                study_type = ETAPStudyType[study_type.upper()]
            except KeyError:
                return ETAPResult(
                    False,
                    {},
                    [],
                    [f"Unknown ETAP study type: {study_type}"],
                    0.0,
                )

        # Fail-closed: check provider availability
        if not self._provider.is_available():
            logger.warning(
                "ETAPExecutor: underlying provider %s is unavailable (execution_id=%s, tenant=%s)",
                type(self._provider).__name__,
                execution_id,
                tenant_id,
            )
            return ETAPResult(
                False,
                {"unavailable": True, "provider": type(self._provider).__name__},
                [],
                [f"ETAP backend ({type(self._provider).__name__}) is unavailable or disabled"],
                0.0,
            )

        # Fail-closed: block mock results in production
        if _is_production() and isinstance(self._provider, MockEtapProvider):
            logger.critical(
                "ETAPExecutor: MockEtapProvider strictly blocked in production for execution_id=%s",
                execution_id,
            )
            return ETAPResult(
                False,
                {"blocked": True, "mock_in_production": True},
                [],
                [
                    "MockEtapProvider blocked in production — real ETAP worker or native solvers required"
                ],
                0.0,
                is_simulated=True,
            )

        return self._provider.execute_study(
            project_path=project_path,
            study_type=study_type,
            visible=visible,
            parameters=parameters,
        )

    def run_study(
        self,
        capability_id: str,
        parameters: dict[str, Any] | None = None,
        project_path: str = "",
    ) -> dict[str, Any]:
        """Convenience method for ExecutionOrchestrator dispatch."""
        res = self.execute_study(
            project_path=project_path or (parameters.get("project_path", "") if parameters else ""),
            study_type=capability_id,
            parameters=parameters,
        )
        return {
            "success": res.success,
            "data": res.data,
            "warnings": res.warnings,
            "errors": res.errors,
            "execution_time": res.execution_time,
            "is_simulated": res.is_simulated,
        }


def get_etap_executor(provider: IEtapProvider | None = None) -> ETAPExecutor:
    """Factory returning a canonical ETAPExecutor instance."""
    return ETAPExecutor(provider=provider)
