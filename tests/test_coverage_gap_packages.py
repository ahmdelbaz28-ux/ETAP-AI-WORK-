"""
tests/test_coverage_gap_packages.py

Unit tests for the ``skills/``, ``services/``, ``worker/`` and ``ml/`` packages
that are listed in ``pyproject.toml``'s curated ``[tool.coverage.run] source``
list but were previously under-exercised by the regression suite.

Scope (deliberately narrow — these are unit-level contracts, not integration
tests, so they stay fast and hermetic):

* ``skills.skill_validator`` — manifest validation, version compatibility,
  trigger-word extraction and the ``ExecutionResult`` exclusivity invariant.
* ``services.agent_safety`` — SIEM event tail-reader (malformed-line
  tolerance, clamping, missing-file handling).
* ``services.scada_simulator`` — synthetic telemetry shape guarantees and
  the real-bridge fallback contract.
* ``worker.celery_app`` — queue/priority configuration, autoscale ordering,
  pickle-deserialization ban and credential masking in ``conf.table``.
* ``ml.predictive`` — the dependency-free linear fallback of ``LoadForecaster``
  (train / predict / evaluate) and the always-available statistical anomaly
  detector.
"""

from __future__ import annotations

import json
from typing import Any

import numpy as np
import pytest

# ═══════════════════════════════════════════════════════════════════════════
# skills/ — skills.skill_validator
# ═══════════════════════════════════════════════════════════════════════════
from skills.skill_validator import (  # noqa: E402
    ExecutionError,
    ExecutionResult,
    SkillDescription,
    SkillManifest,
    SkillMetadata,
    SkillPermissions,
    SkillRequirements,
    validate_skill_manifest,
    validate_version_compatibility,
)


def _valid_manifest_payload() -> dict[str, Any]:
    """Build a minimal manifest payload that passes validation."""
    return {
        "metadata": {
            "name": "etap-expert",
            "version": "1.0.0",
            "author": "AhmedETAP Team",
        },
        "description": {
            "short_description": "Power system simulation expert skill",
            "trigger_words": ["Simulate", "load flow", "ArcFlash"],
        },
    }


class TestSkillMetadata:
    def test_version_must_be_semver_three_part(self) -> None:
        # Pydantic rejects the malformed version at the field-pattern layer
        # (the `pattern` constraint) before the custom validator runs.
        with pytest.raises(ValueError, match="pattern"):
            SkillMetadata(name="s", version="1.0", author="a")

    def test_version_parts_must_be_numeric(self) -> None:
        with pytest.raises(ValueError, match="pattern"):
            SkillMetadata(name="s", version="1.x.0", author="a")

    def test_name_is_lowercased_and_charset_restricted(self) -> None:
        meta = SkillMetadata(name="ETAP-Expert_01", version="1.0.0", author="a")
        assert meta.name == "etap-expert_01"

    def test_name_rejects_invalid_characters(self) -> None:
        with pytest.raises(ValueError, match="lowercase"):
            SkillMetadata(name="etap expert", version="1.0.0", author="a")

    def test_extra_fields_are_forbidden(self) -> None:
        with pytest.raises(ValueError):
            SkillMetadata(name="s", version="1.0.0", author="a", unexpected="x")


class TestSkillDescription:
    def test_trigger_words_are_normalised_and_deduplicated(self) -> None:
        desc = SkillDescription(
            short_description="A sufficiently long description",
            trigger_words=["LoadFlow", "loadflow", "  Arc Flash  "],
        )
        assert sorted(desc.trigger_words) == ["arc flash", "loadflow"]

    def test_empty_trigger_word_list_is_rejected(self) -> None:
        with pytest.raises(ValueError):
            SkillDescription(short_description="A sufficiently long description", trigger_words=[])

    def test_short_description_minimum_length_is_enforced(self) -> None:
        with pytest.raises(ValueError):
            SkillDescription(short_description="short", trigger_words=["x"])


class TestSkillPermissionsAndRequirements:
    def test_env_vars_accept_comma_separated_string(self) -> None:
        perms = SkillPermissions(env_vars="ALPHA, BETA ,")
        assert perms.env_vars == ["ALPHA", "BETA"]

    def test_env_vars_ignore_unsupported_types(self) -> None:
        assert SkillPermissions(env_vars=123).env_vars == []  # type: ignore[arg-type]

    def test_requirements_bounds_max_execution_time(self) -> None:
        assert SkillRequirements().max_execution_time == 300
        with pytest.raises(ValueError):
            SkillRequirements(max_execution_time=0)
        with pytest.raises(ValueError):
            SkillRequirements(max_execution_time=3601)

    def test_requirements_python_version_pattern(self) -> None:
        assert SkillRequirements(python_version="3.13").python_version == "3.13"
        with pytest.raises(ValueError):
            SkillRequirements(python_version="3")


class TestExecutionResult:
    def test_success_result_rejects_error_payload(self) -> None:
        with pytest.raises(ValueError, match="Cannot have error on successful execution"):
            ExecutionResult(success=True, error=ExecutionError(type="E", message="m"))

    def test_failure_result_rejects_data_payload(self) -> None:
        with pytest.raises(ValueError, match="Cannot have data on failed execution"):
            ExecutionResult(success=False, data={"k": "v"})

    def test_to_dict_is_json_serialisable(self) -> None:
        result = ExecutionResult(success=True, data={"k": "v"})
        payload = result.to_dict()
        assert payload["success"] is True
        assert payload["data"] == {"k": "v"}
        # Must round-trip through JSON without raising.
        assert json.loads(json.dumps(payload))["success"] is True


class TestSkillManifest:
    def test_manifest_builds_from_valid_payload(self) -> None:
        manifest = SkillManifest(**_valid_manifest_payload())
        assert manifest.metadata.name == "etap-expert"
        assert manifest.version_compatibility == "1.0"

    def test_tags_accept_comma_separated_string_and_filter_short_tags(self) -> None:
        manifest = SkillManifest(
            **_valid_manifest_payload(),
            tags="Power, a, Systems",
        )
        assert sorted(manifest.tags) == ["power", "systems"]

    def test_get_trigger_pattern_escapes_regex_metacharacters(self) -> None:
        manifest = SkillManifest(**_valid_manifest_payload())
        pattern = manifest.get_trigger_pattern()
        # Trigger words are re.escape()d, so a word containing a space or a
        # regex metacharacter must not be able to alter the pattern's meaning.
        assert "load\\ flow" in pattern
        assert "simulate" in pattern
        # A bare "(" would mean an unescaped capture group.
        assert "(" not in pattern
        # The escaped pattern must still match the literal trigger word.
        import re

        assert re.search(pattern, "please run load flow now") is not None


class TestValidateSkillManifest:
    def test_valid_payload_returns_true(self) -> None:
        valid, error = validate_skill_manifest(_valid_manifest_payload())
        assert valid is True
        assert error is None

    def test_invalid_payload_returns_false_with_message(self) -> None:
        valid, error = validate_skill_manifest({"metadata": {}})
        assert valid is False
        assert error


class TestValidateVersionCompatibility:
    @pytest.mark.parametrize(
        ("skill_version", "system_version", "expected"),
        [
            ("1.0", "1.0", True),
            ("1.0", "1.5", True),
            ("1.6", "1.5", False),
            ("2.0", "1.5", False),
            ("0.9", "0.10", True),
        ],
    )
    def test_compatibility_matrix(
        self, skill_version: str, system_version: str, expected: bool
    ) -> None:
        assert validate_version_compatibility(skill_version, system_version) is expected


# ═══════════════════════════════════════════════════════════════════════════
# services/ — services.agent_safety
# ═══════════════════════════════════════════════════════════════════════════

# ``services.agent_safety`` re-exports the life-safety guard, which pulls in
# the full ``agents`` package graph (structlog / redis / ...). Those are
# installed in CI (requirements-ci.txt) but not in every lightweight local
# environment, so degrade gracefully instead of failing collection for the
# whole module.
try:
    from services.agent_safety import read_recent_siem_events
except ImportError:  # pragma: no cover - depends on optional dependency graph
    read_recent_siem_events = None  # type: ignore[assignment]


@pytest.mark.skipif(
    read_recent_siem_events is None,
    reason="services.agent_safety requires the optional agents dependency graph",
)
class TestReadRecentSiemEvents:
    @pytest.mark.asyncio
    async def test_missing_file_returns_empty_list(self, tmp_path) -> None:
        missing = tmp_path / "absent.jsonl"
        assert await read_recent_siem_events(str(missing)) == []

    @pytest.mark.asyncio
    async def test_malformed_lines_are_skipped(self, tmp_path) -> None:
        log = tmp_path / "siem.jsonl"
        log.write_text(
            "\n".join(
                [
                    json.dumps({"id": 1}),
                    "{not-json",
                    "   ",
                    json.dumps({"id": 2}),
                ]
            ),
            encoding="utf-8",
        )
        events = await read_recent_siem_events(str(log))
        assert events == [{"id": 1}, {"id": 2}]

    @pytest.mark.asyncio
    async def test_limit_returns_most_recent_entries(self, tmp_path) -> None:
        log = tmp_path / "siem.jsonl"
        log.write_text("\n".join(json.dumps({"id": i}) for i in range(10)), encoding="utf-8")
        events = await read_recent_siem_events(str(log), limit=3)
        assert [e["id"] for e in events] == [7, 8, 9]

    @pytest.mark.asyncio
    async def test_limit_is_clamped_into_safe_range(self, tmp_path) -> None:
        log = tmp_path / "siem.jsonl"
        log.write_text("\n".join(json.dumps({"id": i}) for i in range(5)), encoding="utf-8")
        # limit=0 clamps up to 1 -> the single newest event.
        assert len(await read_recent_siem_events(str(log), limit=0)) == 1
        # limit=10_000 clamps down to 200 -> all 5 events still returned.
        assert len(await read_recent_siem_events(str(log), limit=10_000)) == 5


# ═══════════════════════════════════════════════════════════════════════════
# services/ — services.scada_simulator
# ═══════════════════════════════════════════════════════════════════════════

from services.scada_simulator import (  # noqa: E402
    generate_simulated_scada,
    get_scada_telemetry,
)


class TestScadaSimulator:
    def test_simulated_payload_has_expected_shape(self) -> None:
        data = generate_simulated_scada()
        assert data["is_simulated"] is True
        assert data["system_status"] == "NORMAL"
        measurements = data["measurements"]
        assert len(measurements["bus_voltages"]) == 3
        assert len(measurements["line_flows"]) == 2
        assert len(measurements["generator_outputs"]) == 2
        assert len(measurements["load_values"]) == 2
        assert isinstance(data["alarms"], list)

    def test_bus_voltages_stay_within_generation_bounds(self) -> None:
        data = generate_simulated_scada()
        for bus in data["measurements"]["bus_voltages"]:
            assert 11.0 <= bus["voltage_kV"] <= 12.5
            assert -5.0 <= bus["angle_deg"] <= 5.0

    def test_alarm_entries_are_well_formed(self) -> None:
        # Alarm generation is probabilistic (10%); assert the invariant rather
        # than relying on a specific random outcome.
        for _ in range(50):
            for alarm in generate_simulated_scada()["alarms"]:
                assert alarm["severity"] in ("WARNING", "CRITICAL")
                assert alarm["alarm_id"].startswith("ALARM_")
                assert alarm["location"] in ("SUBSTATION_A", "SUBSTATION_B", "FEEDER_C")

    def test_telemetry_falls_back_to_simulation_without_bridge(self, monkeypatch) -> None:
        import services.scada_simulator as sim

        monkeypatch.setattr(sim, "_bridge_instance", None)
        monkeypatch.setattr(sim, "_bridge_checked", True)
        telemetry = get_scada_telemetry()
        assert telemetry["is_simulated"] is True

    def test_telemetry_uses_connected_bridge_when_available(self, monkeypatch) -> None:
        import services.scada_simulator as sim

        class _FakeBridge:
            def is_connected(self) -> bool:
                return True

            def read_telemetry(self) -> dict[str, Any]:
                return {"bus_voltages": [{"bus_id": "BUS_9", "voltage_kV": 11.0}]}

        monkeypatch.setattr(sim, "_bridge_instance", _FakeBridge())
        monkeypatch.setattr(sim, "_bridge_checked", True)
        telemetry = get_scada_telemetry()
        assert telemetry["is_simulated"] is False
        assert telemetry["measurements"]["bus_voltages"][0]["bus_id"] == "BUS_9"

    def test_telemetry_falls_back_when_bridge_raises(self, monkeypatch) -> None:
        import services.scada_simulator as sim

        class _BrokenBridge:
            def is_connected(self) -> bool:
                raise RuntimeError("bridge exploded")

        monkeypatch.setattr(sim, "_bridge_instance", _BrokenBridge())
        monkeypatch.setattr(sim, "_bridge_checked", True)
        assert get_scada_telemetry()["is_simulated"] is True


# ═══════════════════════════════════════════════════════════════════════════
# worker/ — worker.celery_app
# ═══════════════════════════════════════════════════════════════════════════

celery_app_mod = pytest.importorskip("worker.celery_app")


class TestCeleryAppConfiguration:
    def test_pickle_deserialization_is_forbidden(self) -> None:
        accept = celery_app_mod.app.conf.accept_content
        assert "pickle" not in accept
        assert "application/x-python-serialize" not in accept

    def test_broker_credentials_are_masked_in_conf_table(self) -> None:
        table = celery_app_mod.app.conf.table()
        broker = str(table.get("broker_url", ""))
        # kombu's sanitize_url must redact any embedded password.
        assert "://user:pass@" not in broker
        assert "***" in broker or "@" not in broker

    def test_autoscale_bounds_are_min_before_max(self) -> None:
        scale = str(celery_app_mod.app.conf.worker_autoscale)
        min_part, max_part = scale.split(",")
        assert int(min_part) <= int(max_part)
        assert int(min_part) >= 1
        assert int(max_part) >= int(min_part)

    def test_priority_queues_are_registered(self) -> None:
        queue_names = {q.name for q in celery_app_mod.app.conf.task_queues}
        assert {"high", "default", "low"} <= queue_names
        assert celery_app_mod.app.conf.task_default_queue == "default"

    def test_reliability_settings_are_fail_safe(self) -> None:
        conf = celery_app_mod.app.conf
        assert conf.task_acks_late is True
        assert conf.task_reject_on_worker_lost is True
        assert conf.worker_prefetch_multiplier == 1
        assert conf.broker_connection_retry_on_startup is True

    def test_heartbeat_beat_schedule_is_registered(self) -> None:
        beat = celery_app_mod.app.conf.beat_schedule
        assert "heartbeat-every-60s" in beat
        assert beat["heartbeat-every-60s"]["task"] == "worker.tasks.celery_heartbeat"


# ═══════════════════════════════════════════════════════════════════════════
# ml/ — ml.predictive
# ═══════════════════════════════════════════════════════════════════════════

from ml.predictive import AnomalyDetector, LoadForecaster  # noqa: E402


class TestLoadForecasterLinearFallback:
    def test_window_size_must_be_positive(self) -> None:
        with pytest.raises(ValueError, match="window_size must be positive"):
            LoadForecaster(window_size=0)

    def test_predict_before_training_raises(self) -> None:
        forecaster = LoadForecaster(method="linear")
        assert forecaster.is_trained is False
        assert forecaster.forecast_status() == "untrained"
        with pytest.raises(RuntimeError, match="not been trained"):
            forecaster.predict(horizon_hours=3)

    def test_train_requires_at_least_four_points(self) -> None:
        forecaster = LoadForecaster(method="linear")
        with pytest.raises(ValueError, match="at least 4 data points"):
            forecaster.train(np.array([1.0, 2.0, 3.0]))

    def test_train_rejects_non_1d_input(self) -> None:
        forecaster = LoadForecaster(method="linear")
        with pytest.raises(ValueError, match="1-D array"):
            forecaster.train(np.array([[1.0], [2.0], [3.0], [4.0]]))

    def test_train_then_predict_returns_expected_horizon(self) -> None:
        forecaster = LoadForecaster(method="linear", window_size=4)
        data = np.linspace(10.0, 20.0, 24)
        summary = forecaster.train(data)
        assert summary["method"] == "linear_regression"
        assert summary["samples"] == 24
        assert forecaster.is_trained is True
        assert forecaster.forecast_status() == "trained"
        prediction = forecaster.predict(horizon_hours=6)
        assert prediction.shape == (6,)
        assert np.all(np.isfinite(prediction))

    def test_short_sample_shrinks_window_and_forces_linear(self) -> None:
        forecaster = LoadForecaster(method="auto", window_size=24)
        summary = forecaster.train(np.array([5.0, 6.0, 7.0, 8.0]))
        assert summary["method"] == "linear_regression"
        assert forecaster._trained_window_size == 2
        # The default window must NOT be mutated by the short-sample path.
        assert forecaster._window_size == 24

    def test_evaluate_requires_enough_test_points(self) -> None:
        forecaster = LoadForecaster(method="linear", window_size=4)
        forecaster.train(np.linspace(10.0, 20.0, 24))
        with pytest.raises(ValueError, match="test data points"):
            forecaster.evaluate(np.array([1.0, 2.0]))

    def test_evaluate_returns_expected_metrics(self) -> None:
        forecaster = LoadForecaster(method="linear", window_size=4)
        data = np.linspace(10.0, 20.0, 40)
        forecaster.train(data)
        metrics = forecaster.evaluate(data)
        assert set(metrics) == {"mae", "rmse", "mape"}
        assert metrics["mae"] >= 0.0
        assert metrics["rmse"] >= 0.0
        assert metrics["mape"] >= 0.0


class TestAnomalyDetectorStatistical:
    def test_contamination_bounds_are_enforced(self) -> None:
        with pytest.raises(ValueError, match="contamination"):
            AnomalyDetector(contamination=0.0, method="statistical")
        with pytest.raises(ValueError, match="contamination"):
            AnomalyDetector(contamination=0.9, method="statistical")

    def test_unknown_method_is_rejected(self) -> None:
        with pytest.raises(ValueError, match="Unknown method"):
            AnomalyDetector(contamination=0.1, method="does-not-exist")

    def test_detect_before_training_raises(self) -> None:
        detector = AnomalyDetector(contamination=0.1, method="statistical")
        with pytest.raises(RuntimeError, match="not been trained"):
            detector.detect(np.array([[1.0, 2.0]]))

    def test_train_requires_2d_input(self) -> None:
        detector = AnomalyDetector(contamination=0.1, method="statistical")
        with pytest.raises(ValueError, match="2-D array"):
            detector.train(np.array([1.0, 2.0, 3.0]))

    def test_statistical_detector_flags_outliers(self) -> None:
        detector = AnomalyDetector(contamination=0.05, method="statistical")
        normal = np.random.default_rng(42).normal(loc=10.0, scale=1.0, size=(200, 2))
        summary = detector.train(normal)
        assert summary["method"] == "statistical"
        assert summary["n_samples"] == 200
        assert detector.get_threshold() > 0.0

        # A wild outlier must be flagged; a normal sample must not be.
        probe = np.array([[10.0, 10.0], [1000.0, 1000.0]])
        result = detector.detect(probe)
        assert result["method"] == "statistical"
        assert len(result["anomalies"]) == 2
        assert result["anomalies"][0] is False
        assert result["anomalies"][1] is True
        assert result["n_anomalies"] == 1

    def test_detect_accepts_1d_single_sample(self) -> None:
        detector = AnomalyDetector(contamination=0.1, method="statistical")
        normal = np.zeros((50, 2))
        detector.train(normal)
        result = detector.detect(np.array([0.0, 0.0]))
        assert len(result["anomalies"]) == 1
        assert len(result["scores"]) == 1
