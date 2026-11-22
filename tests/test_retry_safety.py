"""Unit tests for _request_with_retry in scripts/test_all_engineering_capabilities.py.

Verifies:
1. Idempotent GET operations retry on transient transport/socket errors and succeed.
2. Exhausted retries raise the underlying error.
3. Non-idempotent POST operations retry on pre-transmission connection failures (ConnectError, ConnectTimeout, PoolTimeout).
4. Non-idempotent POST operations do NOT retry on ReadTimeout or mid-flight disconnects when idempotent=False,
   preventing duplicate execution and side-effect risks.
5. Non-idempotent POST operations retry on ReadTimeout ONLY when idempotent=True is explicitly confirmed by the caller.
6. Non-transport exceptions are not retried.
"""

import time
from typing import Any
from unittest.mock import MagicMock

import httpx
import pytest

from scripts.test_all_engineering_capabilities import _request_with_retry


@pytest.fixture(autouse=True)
def fast_sleep(monkeypatch):
    """Avoid real sleep delays during retry tests."""
    monkeypatch.setattr(time, "sleep", lambda s: None)


def test_get_retries_on_connect_error_and_succeeds():
    """Idempotent GET retries after transient ConnectError and succeeds on second attempt."""
    mock_client = MagicMock()
    mock_response = MagicMock(spec=httpx.Response)
    mock_response.status_code = 200

    # First attempt raises ConnectError, second attempt succeeds
    mock_client.request.side_effect = [
        httpx.ConnectError("Connection refused by peer"),
        mock_response,
    ]

    resp = _request_with_retry(
        mock_client,
        "GET",
        "https://example.com/api/test",
        max_retries=2,
    )

    assert resp.status_code == 200
    assert mock_client.request.call_count == 2


def test_get_exhausts_retries_and_raises():
    """Idempotent GET raises after exhausting max_retries."""
    mock_client = MagicMock()
    mock_client.request.side_effect = httpx.ConnectError("Connection timed out")

    with pytest.raises(httpx.ConnectError):
        _request_with_retry(
            mock_client,
            "GET",
            "https://example.com/api/test",
            max_retries=2,
        )

    assert mock_client.request.call_count == 3  # initial + 2 retries


def test_post_retries_on_pre_transmission_connect_error():
    """Non-idempotent POST retries on ConnectError because request bytes were never transmitted."""
    mock_client = MagicMock()
    mock_response = MagicMock(spec=httpx.Response)
    mock_response.status_code = 200

    mock_client.request.side_effect = [
        httpx.ConnectError("Failed to establish socket connection"),
        mock_response,
    ]

    resp = _request_with_retry(
        mock_client,
        "POST",
        "https://example.com/api/test",
        max_retries=2,
        idempotent=False,
        json={"data": 123},
    )

    assert resp.status_code == 200
    assert mock_client.request.call_count == 2


def test_post_does_not_retry_on_read_timeout_when_not_idempotent():
    """Safety: Non-idempotent POST does NOT retry on ReadTimeout to prevent duplicate operations."""
    mock_client = MagicMock()
    mock_client.request.side_effect = httpx.ReadTimeout("Server took too long to respond")

    with pytest.raises(httpx.ReadTimeout):
        _request_with_retry(
            mock_client,
            "POST",
            "https://example.com/api/order",
            max_retries=2,
            idempotent=False,
            json={"action": "mutate"},
        )

    # Crucial: Exactly 1 call was made! No retries were executed.
    assert mock_client.request.call_count == 1


def test_post_retries_on_read_timeout_when_idempotent_confirmed():
    """Stateless calculations: POST retries on ReadTimeout when idempotent=True is explicitly confirmed."""
    mock_client = MagicMock()
    mock_response = MagicMock(spec=httpx.Response)
    mock_response.status_code = 200

    mock_client.request.side_effect = [
        httpx.ReadTimeout("Simulation timed out on first attempt"),
        mock_response,
    ]

    resp = _request_with_retry(
        mock_client,
        "POST",
        "https://example.com/api/v1/studies/run",
        max_retries=2,
        idempotent=True,
        json={"study_type": "motor_starting"},
    )

    assert resp.status_code == 200
    assert mock_client.request.call_count == 2


def test_non_transport_error_not_retried():
    """Non-transport errors (e.g. ValueError or syntax error) are never retried."""
    mock_client = MagicMock()
    mock_client.request.side_effect = ValueError("Invalid serialization parameter")

    with pytest.raises(ValueError):
        _request_with_retry(
            mock_client,
            "GET",
            "https://example.com/api/test",
            max_retries=2,
        )

    assert mock_client.request.call_count == 1
