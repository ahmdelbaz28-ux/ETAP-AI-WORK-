"""
etap_availability.py — AvailabilityStatus 3-state enum for ETAP providers
==========================================================================
Replaces binary is_available() bool with a 3-state contract that distinguishes
between confirmed AVAILABLE, confirmed UNAVAILABLE, and UNKNOWN (probe timed
out or not yet completed).

Branch: meta/honesty-metadata
Track C.1 — Round 13 Master Closure
"""

from __future__ import annotations

import concurrent.futures
import logging
import sys
import threading
from enum import Enum
from typing import Any

logger = logging.getLogger(__name__)

# AvailabilityStatus timeout for COM probe (seconds)
COM_PROBE_TIMEOUT_SECS: int = 10


class AvailabilityStatus(Enum):
    """3-state availability status for ETAP providers.

    AVAILABLE   — backend confirmed reachable via actual probe
    UNAVAILABLE — backend confirmed unreachable or explicitly disabled
    UNKNOWN     — probe timed out, import failed without clear error,
                  or provider has not been probed yet
    """

    AVAILABLE = "available"
    UNAVAILABLE = "unavailable"
    UNKNOWN = "unknown"


# ---------------------------------------------------------------------------
# COM probe helper (runs in a worker thread to enforce timeout)
# ---------------------------------------------------------------------------


def _probe_com_etap_application() -> AvailabilityStatus:
    """Attempt to dispatch ETAP.Application COM object.

    Returns AvailabilityStatus without raising — catches all exceptions.
    Must be called from a thread to enforce a timeout via concurrent.futures.
    """
    try:
        import win32com.client  # type: ignore[import]

        win32com.client.Dispatch("ETAP.Application")
        return AvailabilityStatus.AVAILABLE
    except ImportError:
        # pywin32 not installed — cannot perform COM probe
        return AvailabilityStatus.UNAVAILABLE
    except Exception as exc:
        logger.debug("COM probe for ETAP.Application raised %s: %s", type(exc).__name__, exc)
        # Exception from COM (e.g., ETAP not installed, server busy) →
        # treat as UNAVAILABLE (we know the platform; it's not reachable)
        return AvailabilityStatus.UNAVAILABLE


def probe_local_com_availability(timeout_secs: int = COM_PROBE_TIMEOUT_SECS) -> AvailabilityStatus:
    """Probe local ETAP COM availability with a strict timeout.

    Parameters
    ----------
    timeout_secs:
        Maximum seconds to wait for the COM Dispatch call before returning
        AvailabilityStatus.UNKNOWN.

    Returns
    -------
    AvailabilityStatus.AVAILABLE    — COM dispatched successfully
    AvailabilityStatus.UNAVAILABLE  — platform not Windows or pywin32 missing
    AvailabilityStatus.UNKNOWN      — probe timed out
    """
    if sys.platform != "win32":
        return AvailabilityStatus.UNAVAILABLE

    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(_probe_com_etap_application)
        try:
            return future.result(timeout=timeout_secs)
        except concurrent.futures.TimeoutError:
            logger.warning(
                "ETAP COM probe timed out after %ds — returning UNKNOWN", timeout_secs
            )
            return AvailabilityStatus.UNKNOWN
        except Exception as exc:
            logger.warning("ETAP COM probe raised unexpected error: %s", exc)
            return AvailabilityStatus.UNKNOWN


def probe_remote_http_availability(
    worker_url: str,
    timeout_secs: int = 5,
) -> AvailabilityStatus:
    """Probe a remote ETAP worker's /health endpoint.

    Parameters
    ----------
    worker_url:
        Base URL of the remote worker (e.g. http://etap-worker:8080).
    timeout_secs:
        HTTP request timeout.

    Returns
    -------
    AvailabilityStatus.AVAILABLE    — /health returned HTTP 200
    AvailabilityStatus.UNAVAILABLE  — HTTP non-200 response
    AvailabilityStatus.UNKNOWN      — network error or timeout
    """
    try:
        import requests  # type: ignore[import]

        resp = requests.get(f"{worker_url.rstrip('/')}/health", timeout=timeout_secs)
        if resp.status_code == 200:
            return AvailabilityStatus.AVAILABLE
        logger.debug("Remote ETAP /health returned %d", resp.status_code)
        return AvailabilityStatus.UNAVAILABLE
    except ImportError:
        return AvailabilityStatus.UNKNOWN
    except Exception as exc:
        logger.debug("Remote ETAP /health probe failed: %s", exc)
        return AvailabilityStatus.UNKNOWN
