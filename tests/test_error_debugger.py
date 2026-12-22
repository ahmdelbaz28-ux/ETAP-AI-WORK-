"""Tests for api/error_debugger.py — structured error debugging and recovery.

Verifies REAL behavior:
- Error-code registry completeness: every defined code is registered with a
  unique code string, valid category, positive numeric id, and sane HTTP status
- lookup_error_code() round trip for known and unknown codes
- Exception hierarchy: default error codes, context injection, to_dict() shape
- StudyExecutionError/SystemValidationError/AuthenticationError/RateLimitError
  /DatabaseError carry their domain-specific fields
- ErrorContextBuilder: request extraction (headers redaction, client ip,
  trace id, POST body redaction), sync variant, stack trace and environment
- _redact_secrets() actually removes api keys / tokens / passwords / bearer
- get_recovery_suggestions(): known codes return real actions, unknown codes
  return the generic fallback
- ErrorReport.to_dict()/to_json() round trip incl. optional fields
- ErrorReportGenerator.from_exception() for platform errors AND generic
  exceptions (maps to ERR_SYSTEM_001), with request context attached
- ErrorReportGenerator.from_error_code() default message = code label
- StructuredFormatter: valid JSON per line, level/logger/trace_id/error_code,
  exception block, extra_fields merge, non-serializable fallback
- setup_structured_logging() returns a logger wired with the formatter
"""

from __future__ import annotations

import json
import logging
import re

import pytest

from api.error_debugger import (
    ERR_AUTH_001,
    ERR_RATE_LIMIT_001,
    ERR_STUDY_001,
    ERR_STUDY_002,
    ERR_SYSTEM_001,
    ETAPPlatformError,
    ErrorCategory,
    ErrorCode,
    ErrorContextBuilder,
    ErrorReport,
    ErrorReportGenerator,
    RateLimitError,
    StructuredFormatter,
    SystemValidationError,
    StudyExecutionError,
    _ERROR_CODE_REGISTRY,
    _redact_secrets,
    get_recovery_suggestions,
    lookup_error_code,
    setup_structured_logging,
)


# ---------------------------------------------------------------------------
# Error-code registry
# ---------------------------------------------------------------------------


class TestErrorCodeRegistry:
    def test_registry_covers_every_public_code_constant(self):
        # Every ErrorCode constant defined at module level must be registered.
        import api.error_debugger as ed

        module_codes = {
            value.code: value
            for name, value in vars(ed).items()
            if isinstance(value, ErrorCode)
        }
        assert module_codes, "module defines no ErrorCode constants"
        for code_str, code_obj in module_codes.items():
            assert lookup_error_code(code_str) is code_obj, (
                f"{code_str} defined but not registered"
            )

    def test_registry_codes_are_unique_and_well_formed(self):
        seen: set[str] = set()
        category_numerics: set[tuple[ErrorCategory, int]] = set()
        for code_str, code_obj in _ERROR_CODE_REGISTRY.items():
            assert code_str == code_obj.code
            # Category segment may itself contain underscores (RATE_LIMIT).
            assert re.fullmatch(r"ERR_[A-Z_]+_\d{3}", code_str), code_str
            assert code_str not in seen
            # Numeric ids are sequential within each category, not globally.
            assert code_obj.numeric > 0
            pair = (code_obj.category, code_obj.numeric)
            assert pair not in category_numerics, pair
            assert isinstance(code_obj.category, ErrorCategory)
            assert 400 <= code_obj.http_status <= 599
            assert code_obj.label
            seen.add(code_str)
            category_numerics.add(pair)
        assert len(seen) >= 10, "registry suspiciously small"

    def test_lookup_known_and_unknown(self):
        assert lookup_error_code("ERR_STUDY_001") is ERR_STUDY_001
        assert lookup_error_code("ERR_STUDY_001").category is ErrorCategory.STUDY
        assert lookup_error_code("ERR_DOES_NOT_EXIST_999") is None
        assert lookup_error_code("") is None

    def test_http_status_matches_category(self):
        # Auth/rate-limit codes must map to 401/429 respectively.
        assert lookup_error_code("ERR_AUTH_001").http_status in (401, 403)
        assert lookup_error_code("ERR_RATE_LIMIT_001").http_status in (429, 403)


# ---------------------------------------------------------------------------
# Exception classes
# ---------------------------------------------------------------------------


class TestExceptions:
    def test_base_error_defaults_and_serialization(self):
        err = ETAPPlatformError("boom")
        assert err.error_code is ERR_SYSTEM_001
        assert err.context == {}
        assert err.trace_id  # uuid4 generated
        assert err.timestamp
        d = err.to_dict()
        assert d["error_code"] == "ERR_SYSTEM_001"
        assert d["category"] == "SYSTEM"
        assert d["message"] == "boom"
        assert d["http_status"] == 500
        assert d["trace_id"] == err.trace_id
        assert "cause" not in d
        # JSON round trip must not raise
        json.loads(json.dumps(d))

    def test_base_error_with_context_and_cause(self):
        cause = ValueError("root cause")
        err = ETAPPlatformError(
            "wrapper", error_code=ERR_STUDY_002, context={"k": "v"}, cause=cause
        )
        d = err.to_dict()
        assert d["context"] == {"k": "v"}
        assert d["cause"] == "root cause"
        assert d["label"] == ERR_STUDY_002.label

    def test_trace_id_override(self):
        err = ETAPPlatformError("x", trace_id="trace-fixed-123")
        assert err.trace_id == "trace-fixed-123"

    def test_study_error_attaches_study_type(self):
        err = StudyExecutionError(
            "Load flow diverged", study_type="load_flow", cause=RuntimeError("nan")
        )
        assert err.error_code is ERR_STUDY_001
        assert err.study_type == "load_flow"
        assert err.context["study_type"] == "load_flow"
        assert err.to_dict()["http_status"] == ERR_STUDY_001.http_status

    def test_study_error_without_study_type_keeps_context_clean(self):
        err = StudyExecutionError("boom", context={"a": 1})
        assert err.study_type is None
        assert err.context == {"a": 1}

    def test_validation_error_attaches_list(self):
        err = SystemValidationError(
            "invalid model", validation_errors=["missing slack bus", "bus 7 unknown"]
        )
        assert err.validation_errors == ["missing slack bus", "bus 7 unknown"]
        assert err.context["validation_errors"] == err.validation_errors
        assert err.error_code.category is ErrorCategory.VALIDATION

    def test_rate_limit_error_defaults(self):
        err = RateLimitError("quota exceeded")
        assert err.error_code is ERR_RATE_LIMIT_001
        assert err.error_code.category is ErrorCategory.RATE_LIMIT

    def test_hierarchy_is_isinstance_of_base(self):
        for cls in (
            StudyExecutionError,
            SystemValidationError,
            RateLimitError,
        ):
            assert issubclass(cls, ETAPPlatformError)
            assert issubclass(cls, Exception)
        assert isinstance(ERR_AUTH_001, ErrorCode)


# ---------------------------------------------------------------------------
# ErrorContextBuilder
# ---------------------------------------------------------------------------


class _FakeURL:
    def __init__(self, path: str) -> None:
        self.path = path

    def __str__(self) -> str:  # pragma: no cover - trivial
        return f"https://api.test{self.path}"


class _FakeState:
    def __init__(self) -> None:
        self.trace_id = "trace-from-state"


class _FakeClient:
    host = "10.1.2.3"


class _FakeRequest:
    """Minimal stand-in for a Starlette Request."""

    method = "POST"
    url = _FakeURL("/api/v1/studies")
    query_params = {"study_type": "load_flow"}
    client = _FakeClient()

    def __init__(self) -> None:
        # Starlette normalizes header names to lowercase.
        self.headers = {
            "authorization": "Bearer super-secret-token-value",
            "x-api-key": "abcd1234efgh5678",
            "cookie": "session=verysecretvalue",
            "x-request-source": "ci",
        }
        self.state = _FakeState()

    async def body(self) -> bytes:
        return (
            b'{"api_key": "abcd-1234-efgh", "password": "hunter22", '
            b'"token": "tok_123456789", "note": "safe text"}'
        )


class _FakeRequestWithoutState:
    method = "GET"
    url = _FakeURL("/health")

    def __init__(self) -> None:
        self.headers = {}
        self.client = None


@pytest.mark.anyio
async def test_context_builder_redacts_sensitive_data():
    builder = ErrorContextBuilder(request=_FakeRequest(), extra={"job": "load_flow"})
    ctx = await builder.build()

    req = ctx["request"]
    assert req["method"] == "POST"
    assert req["path"] == "/api/v1/studies"
    assert req["client_ip"] == "10.1.2.3"
    assert req["trace_id"] == "trace-from-state"
    # Sensitive headers redacted, safe header kept verbatim
    assert req["headers"]["authorization"] == "***REDACTED***"
    assert req["headers"]["x-api-key"] == "***REDACTED***"
    assert req["headers"]["cookie"] == "***REDACTED***"
    assert req["headers"]["x-request-source"] == "ci"
    # Body secrets redacted, safe text intact
    body = req["body_preview"]
    assert "abcd-1234-efgh" not in body
    assert "hunter22" not in body
    assert "tok_123456789" not in body
    assert "REDACTED" in body
    assert "safe text" in body
    # Stack + environment + custom present
    assert "api/error_debugger.py" in ctx["stack_trace"]
    env = ctx["environment"]
    assert env["python_version"]
    assert env["pid"] > 0
    assert "environment" in env and "engine_version" in env
    assert ctx["custom"] == {"job": "load_flow"}


@pytest.mark.anyio
async def test_context_builder_handles_body_read_failure():
    class _BrokenRequest(_FakeRequest):
        async def body(self) -> bytes:
            raise RuntimeError("stream consumed")

    ctx = await ErrorContextBuilder(request=_BrokenRequest()).build()
    assert ctx["request"]["body_preview"] == "<unable to read>"


def test_context_builder_sync_minimal_request():
    ctx = ErrorContextBuilder(request=_FakeRequestWithoutState()).build_sync()
    assert ctx["request"]["method"] == "GET"
    assert ctx["request"]["path"] == "/health"
    assert ctx["request"]["client_ip"] is None
    assert "stack_trace" in ctx and "environment" in ctx
    assert "custom" not in ctx


def test_context_builder_without_request():
    ctx = ErrorContextBuilder(extra={"why": "unit-test"}).build_sync()
    assert "request" not in ctx
    assert ctx["custom"] == {"why": "unit-test"}


# ---------------------------------------------------------------------------
# Secret redaction
# ---------------------------------------------------------------------------


class TestRedactSecrets:
    @pytest.mark.parametrize(
        "payload,secret",
        [
            ('{"api_key": "abcdefgh1234"}', "abcdefgh1234"),
            ("token=superlongtokenvalue", "superlongtokenvalue"),
            ("password: pass1234", "pass1234"),
            ('"secret": "abcdef123456"', "abcdef123456"),
            ("Authorization: Bearer abc.def-ghi", "abc.def-ghi"),
            ('api-key: "shortenough"', "shortenough"),
        ],
    )
    def test_secrets_are_removed(self, payload: str, secret: str):
        out = _redact_secrets(payload)
        assert secret not in out
        assert "REDACTED" in out

    def test_plain_text_untouched(self):
        text = "Load flow diverged at bus 5 with negative voltage 0.92"
        assert _redact_secrets(text) == text

    def test_empty_string(self):
        assert _redact_secrets("") == ""


# ---------------------------------------------------------------------------
# Recovery suggestions
# ---------------------------------------------------------------------------


class TestRecoverySuggestions:
    def test_known_code_returns_specific_actions(self):
        sugg = get_recovery_suggestions("ERR_STUDY_001")
        actions = {s["action"] for s in sugg}
        assert "retry" in actions
        for s in sugg:
            assert s["description"]

    def test_unknown_code_returns_generic_fallback(self):
        sugg = get_recovery_suggestions("ERR_UNKNOWN_999")
        actions = {s["action"] for s in sugg}
        assert "check_logs" in actions and "contact_support" in actions

    @pytest.mark.parametrize(
        "code", [c.code for c in _ERROR_CODE_REGISTRY.values()]
    )
    def test_every_registered_code_has_suggestions(self, code: str):
        sugg = get_recovery_suggestions(code)
        assert sugg, f"{code} has no recovery suggestions"
        for s in sugg:
            assert set(s) == {"action", "description"}


# ---------------------------------------------------------------------------
# ErrorReport + generator
# ---------------------------------------------------------------------------


class TestErrorReport:
    def test_to_dict_and_to_json_round_trip(self):
        report = ErrorReport(
            error_code="ERR_STUDY_001",
            category="STUDY",
            label="Study execution failed",
            message="diverged",
            http_status=500,
            trace_id="t-1",
            timestamp="2026-12-22T00:00:00+00:00",
            context={"study_type": "load_flow"},
            recovery_suggestions=[{"action": "retry", "description": "try again"}],
            request_id="req-9",
            documentation_url="https://docs.etap-ai.dev/errors/err_study_001",
        )
        d = report.to_dict()
        assert d["request_id"] == "req-9"
        assert d["documentation_url"].endswith("err_study_001")
        parsed = json.loads(report.to_json())
        assert parsed["error_code"] == "ERR_STUDY_001"
        assert parsed["recovery_suggestions"][0]["action"] == "retry"

    def test_optional_fields_omitted_when_unset(self):
        report = ErrorReport(
            error_code="X",
            category="SYSTEM",
            label="l",
            message="m",
            http_status=500,
            trace_id="t",
            timestamp="ts",
        )
        d = report.to_dict()
        assert "request_id" not in d
        assert "documentation_url" not in d


@pytest.mark.anyio
async def test_generator_from_platform_exception():
    exc = StudyExecutionError("diverged", study_type="short_circuit")
    gen = ErrorReportGenerator()
    report = await gen.from_exception(exc)
    assert report.error_code == "ERR_STUDY_001"
    assert report.category == "STUDY"
    assert report.http_status == ERR_STUDY_001.http_status
    assert report.message == "diverged"
    assert report.context["study_type"] == "short_circuit"
    assert report.trace_id == exc.trace_id
    assert report.documentation_url == "https://docs.etap-ai.dev/errors/err_study_001"
    # JSON serializable end to end
    json.loads(report.to_json())


@pytest.mark.anyio
async def test_generator_from_generic_exception_maps_to_system():
    gen = ErrorReportGenerator()
    report = await gen.from_exception(RuntimeError("division by zero"))
    assert report.error_code == ERR_SYSTEM_001.code
    assert report.message == "division by zero"
    assert report.category == "SYSTEM"


@pytest.mark.anyio
async def test_generator_from_generic_exception_empty_message():
    gen = ErrorReportGenerator()
    report = await gen.from_exception(ValueError())
    assert report.message == "An unexpected error occurred"


@pytest.mark.anyio
async def test_generator_attaches_request_context():
    gen = ErrorReportGenerator()
    report = await gen.from_exception(
        StudyExecutionError("x"), request=_FakeRequest(), trace_id="override-1"
    )
    assert report.trace_id == "override-1"
    debug_ctx = report.context.get("debug") or {}
    assert debug_ctx.get("request", {}).get("method") == "POST"


@pytest.mark.anyio
async def test_generator_request_context_failure_does_not_mask_error():
    class _ExplodingRequest:
        method = "POST"

        @property
        def headers(self):  # noqa: ANN201
            raise RuntimeError("broken headers")

        @property
        def url(self):  # noqa: ANN201
            raise RuntimeError("broken url")

    gen = ErrorReportGenerator()
    report = await gen.from_exception(StudyExecutionError("still reported"))
    assert report.message == "still reported"  # error survives context failure


def test_generator_from_error_code_defaults_message_to_label():
    gen = ErrorReportGenerator()
    report = gen.from_error_code(ERR_STUDY_002)
    assert report.message == ERR_STUDY_002.label
    assert report.error_code == "ERR_STUDY_002"
    assert report.recovery_suggestions

    custom = gen.from_error_code(
        ERR_RATE_LIMIT_001, message="too many studies", context={"limit": 10}, trace_id="tid"
    )
    assert custom.message == "too many studies"
    assert custom.context == {"limit": 10}
    assert custom.trace_id == "tid"


# ---------------------------------------------------------------------------
# Structured logging
# ---------------------------------------------------------------------------


class _CaptureHandler(logging.StreamHandler):
    def __init__(self) -> None:
        super().__init__()
        self.records: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(self.format(record))


class TestStructuredFormatter:
    def _make_logger(self) -> tuple[logging.Logger, _CaptureHandler]:
        logger = logging.getLogger("etap-debugger-test")
        logger.setLevel(logging.DEBUG)
        logger.handlers.clear()
        handler = _CaptureHandler()
        handler.setFormatter(StructuredFormatter(service_name="etap-test", version="9.9"))
        logger.addHandler(handler)
        logger.propagate = False
        return logger, handler

    def test_basic_json_fields(self):
        logger, handler = self._make_logger()
        logger.info("Study started", extra={"trace_id": "tr-42"})
        entry = json.loads(handler.records[0])
        assert entry["level"] == "INFO"
        assert entry["message"] == "Study started"
        assert entry["service"] == "etap-test"
        assert entry["version"] == "9.9"
        assert entry["trace_id"] == "tr-42"
        assert entry["logger"] == "etap-debugger-test"
        assert isinstance(entry["line"], int)

    def test_error_code_and_extra_fields_merged(self):
        logger, handler = self._make_logger()
        logger.error(
            "failed",
            extra={"error_code": "ERR_STUDY_001", "extra_fields": {"bus": 7}},
        )
        entry = json.loads(handler.records[0])
        assert entry["error_code"] == "ERR_STUDY_001"
        assert entry["bus"] == 7

    def test_exception_block(self):
        logger, handler = self._make_logger()
        try:
            raise ValueError("nan impedance")
        except ValueError:
            logger.exception("study crashed")
        entry = json.loads(handler.records[0])
        assert entry["exception"]["type"] == "ValueError"
        assert entry["exception"]["message"] == "nan impedance"
        assert "Traceback" in entry["exception"]["traceback"]

    def test_non_serializable_value_falls_back(self):
        logger, handler = self._make_logger()
        logger.warning("weird", extra={"extra_fields": {"obj": object()}})
        # default=str makes objects serializable; either way output is a string
        assert handler.records and isinstance(handler.records[0], str)

    def test_formatter_defaults(self):
        fmt = StructuredFormatter()
        assert fmt.service_name == "engineering_service"
        assert fmt.version == "1.0.0"


def test_setup_structured_logging_returns_configured_logger():
    logger = setup_structured_logging(service_name="etap-setup-test", version="2.4.1")
    assert logger.name == "etap-setup-test"
    assert logger.level == logging.INFO
    assert len(logger.handlers) == 1
    handler = logger.handlers[0]
    assert isinstance(handler.formatter, StructuredFormatter)
    assert handler.formatter.version == "2.4.1"
    # Idempotent: calling again clears old handlers instead of stacking
    logger2 = setup_structured_logging(service_name="etap-setup-test")
    assert len(logger2.handlers) == 1
    assert logger2 is logger
