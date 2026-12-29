"""
test_capability_flag_registry_alignment.py
===========================================
Regression tests that enforce the intentional design contract between
engine/capability_registry.py (schema-level lifecycle) and
api/feature_flags.py (runtime execution gate):

Design contract (Track C.2 — Round 13):
- is_production_eligible() is SCHEMA-LEVEL only (registry contract).
  It answers: "Has this capability been validated to production standards?"
- Feature flags are RUNTIME gates: "Is this capability enabled for execution now?"
- These are intentionally independent. A PRODUCTION-lifecycle capability can be
  flag-gated (rollout control) without changing is_production_eligible().
- Callers that need "can I execute this NOW?" must check feature flags.
- Acceptance tests (test_harmonic_analysis_acceptance.py etc.) correctly assert
  is_production_eligible() is True for the 8 beta-flagged capabilities.

This test suite:
1. Verifies the schema-level contract is stable.
2. Detects any future accidental mis-classification (new capability added with
   wrong lifecycle vs flag state).
3. Documents which capabilities are PRODUCTION-lifecycle but flag-gated.
"""

from __future__ import annotations

import pytest

# ---------------------------------------------------------------------------
# Canonical sets: capabilities promoted to GA vs PRODUCTION-lifecycle
# capabilities that remain fail-closed beta flag-gated (rollout_percentage=0).
# GA Phase 1 activation (commit 68e6ef77b): harmonic_analysis, motor_starting,
# cable_sizing — enforced by tests/test_release_package_gates.py.
# GA Phase 2 activation (Round 14, owner-authorized via directive chain
# R16-D2/R17-D4): transient_stability, optimal_power_flow, earth_grid,
# renewable_integration, battery_storage.
# GA Phase 3 activation (owner-authorized 2026-12-23): arc_flash — WITHDRAWN on
# 2026-12-29 (AI-layer review round 2, item 2): the platform's arc flash engine is
# the simplified educational model, so the capability is quarantined at the
# lifecycle level (DISABLED, not production-eligible, blocked_reason set) until
# the certified IEEE 1584-2018 model exists. See QUARANTINED_CAPABILITIES below
# and tests/test_arc_flash_simplified_block.py.
# ---------------------------------------------------------------------------
PRODUCTION_LIFECYCLE_GA_PROMOTED = frozenset(
    {
        "harmonic_analysis",
        "motor_starting",
        "cable_sizing",
        "transient_stability",
        "optimal_power_flow",
        "earth_grid",
        "renewable_integration",
        "battery_storage",
    }
)

# Capabilities intentionally quarantined: lifecycle DISABLED, production_supported
# False, never production-eligible — no flag or pilot grant can override it.
QUARANTINED_CAPABILITIES = frozenset({"arc_flash"})

# Empty since GA Phase 2: no PRODUCTION-lifecycle capability remains
# beta flag-gated by default. Keep the set as the living placeholder for
# any future flag-gated PRODUCTION-lifecycle capability.
PRODUCTION_LIFECYCLE_FLAG_GATED = frozenset()


class TestCapabilityRegistrySchemaLevel:
    """Verify is_production_eligible() is stable for all known capabilities."""

    def test_registry_importable(self):
        try:
            from engine.capability_registry import get_capability_registry
        except ImportError:
            pytest.skip("engine.capability_registry not importable in this env")

    def test_production_eligible_stable_for_core_caps(self):
        """Core PRODUCTION capabilities (load_flow, short_circuit,
        protection_coordination) must be is_production_eligible() == True.
        arc_flash left this set on 2026-12-29: it is quarantined (see
        test_quarantined_capabilities_cannot_be_production_eligible)."""
        try:
            from engine.capability_registry import LifecycleStatus, get_capability_registry
        except ImportError:
            pytest.skip("engine.capability_registry not importable in this env")

        reg = get_capability_registry()
        core = ["load_flow", "short_circuit", "protection_coordination"]
        for cap_id in core:
            cap = reg.get(cap_id)
            if cap is None:
                continue  # may not be registered in all envs
            assert cap.is_production_eligible(), (
                f"Core capability '{cap_id}' unexpectedly not production-eligible. "
                "Schema regression — check lifecycle_status in capability_registry.py."
            )

        assert reg.get("arc_flash") is not None, (
            "arc_flash must stay registered (quarantined, not removed)"
        )

    def test_quarantined_capabilities_cannot_be_production_eligible(self):
        """A quarantined capability is DISABLED with a stated reason and can never be
        production-eligible — lifting the quarantine is a deliberate code change that
        must also remove the capability from QUARANTINED_CAPABILITIES."""
        from engine.capability_registry import LifecycleStatus, get_capability_registry

        reg = get_capability_registry()
        assert QUARANTINED_CAPABILITIES, "the quarantine set must not be emptied silently"
        for cap_id in QUARANTINED_CAPABILITIES:
            cap = reg.get(cap_id)
            assert cap is not None, f"quarantined capability '{cap_id}' must stay registered"
            assert cap.lifecycle_status == LifecycleStatus.DISABLED
            assert cap.production_supported is False
            assert not cap.is_production_eligible()
            assert str(getattr(cap, "blocked_reason", "") or "").strip(), (
                f"quarantined capability '{cap_id}' must state why it is blocked"
            )

    def test_production_lifecycle_flag_gated_caps_are_production_eligible(self):
        """The 5 beta-flagged and 3 GA-promoted PRODUCTION-lifecycle capabilities
        must remain is_production_eligible() == True (schema-level)."""
        try:
            from engine.capability_registry import get_capability_registry
        except ImportError:
            pytest.skip("engine.capability_registry not importable in this env")

        reg = get_capability_registry()
        for cap_id in PRODUCTION_LIFECYCLE_FLAG_GATED | PRODUCTION_LIFECYCLE_GA_PROMOTED:
            cap = reg.get(cap_id)
            if cap is None:
                continue
            assert cap.is_production_eligible(), (
                f"Capability '{cap_id}' is in the PRODUCTION-lifecycle set "
                "but is_production_eligible() returned False. "
                "If the lifecycle was intentionally downgraded, update these sets."
            )

    def test_no_non_production_cap_is_production_eligible(self):
        """Any capability NOT in the production set should not be production-eligible,
        unless intentionally promoted — this test catches accidental flag flips."""
        try:
            from engine.capability_registry import LifecycleStatus, get_capability_registry
        except ImportError:
            pytest.skip("engine.capability_registry not importable in this env")

        reg = get_capability_registry()
        all_caps = reg.list_all() if hasattr(reg, "list_all") else []
        for cap in all_caps:
            if cap.lifecycle_status not in (
                getattr(LifecycleStatus, "PRODUCTION", None),
                "PRODUCTION",
            ):
                assert not cap.is_production_eligible(), (
                    f"Capability '{cap.capability_id}' has non-PRODUCTION lifecycle "
                    f"({cap.lifecycle_status}) but is_production_eligible() returned True. "
                    "This is a schema regression."
                )


class TestFeatureFlagRuntimeGate:
    """Verify runtime execution is correctly gated by feature flags.

    These tests document the runtime behavior (feature flag → 403) separately
    from the schema-level eligibility. They are ENV-DEPENDENT (require the
    full FastAPI app stack) and are marked accordingly.
    """

    @pytest.fixture(autouse=True)
    def _isolated_flag_defaults(self, monkeypatch: pytest.MonkeyPatch, tmp_path):
        import api.feature_flags as ff

        monkeypatch.setenv("FEATURE_FLAGS_PATH", str(tmp_path / ".feature-flags.json"))
        monkeypatch.setattr(ff, "_FLAGS_INITIALIZED_FROM_DB", False)
        monkeypatch.setattr(ff, "_RUNTIME_FLAGS_SNAPSHOT", {})

    @pytest.mark.parametrize(
        "cap_id",
        sorted(PRODUCTION_LIFECYCLE_FLAG_GATED),
    )
    def test_flag_gated_caps_documented(self, cap_id):
        """Document that these capabilities are intentionally flag-gated.

        This test always passes — it serves as living documentation that the
        403 from these capabilities is by design, not a defect.
        """
        # The runtime gate returns 403 for these capabilities when
        # their feature flag is disabled (rollout_percentage=0).
        # See api/feature_flags.py and engine/execution_orchestrator.py.
        # The test_engineering_service.py assertions were updated to accept
        # 403 for these capabilities (Track D stale-test fix).
        assert cap_id in PRODUCTION_LIFECYCLE_FLAG_GATED  # trivially true; living doc

    @pytest.mark.parametrize(
        "cap_id",
        sorted(PRODUCTION_LIFECYCLE_GA_PROMOTED),
    )
    def test_ga_promoted_caps_enabled_by_default(self, cap_id):
        """GA-promoted capabilities (Phase 1 + Phase 2/Round 14) must have
        enabled=True and status='ga'."""
        try:
            from api.feature_flags import DEFAULT_FEATURE_FLAGS
        except ImportError:
            pytest.skip("api.feature_flags not importable in this env")

        meta = DEFAULT_FEATURE_FLAGS[cap_id]
        assert meta["enabled"] is True
        assert meta["status"] == "ga"
        assert meta["rollout_percentage"] == 100

    def test_feature_flags_importable(self):
        try:
            from api.feature_flags import get_flag_metadata, is_strict_feature_enabled
        except ImportError:
            pytest.skip("api.feature_flags not importable in this env")

    def test_flag_gated_caps_are_disabled_by_default(self):
        """PRODUCTION-lifecycle capabilities remaining beta flag-gated must have
        enabled=False and rollout_percentage=0 by default.

        Empty since GA Phase 2 (Round 14): the 5 formerly gated capabilities were
        promoted. This loop is kept as the living guard for future gating."""
        try:
            from api.feature_flags import DEFAULT_FEATURE_FLAGS, get_flag_metadata
        except ImportError:
            pytest.skip("api.feature_flags not importable in this env")

        for cap_id in PRODUCTION_LIFECYCLE_FLAG_GATED:
            default_meta = DEFAULT_FEATURE_FLAGS.get(cap_id)
            if default_meta is not None:
                assert default_meta.get("enabled") is False, (
                    f"DEFAULT_FEATURE_FLAGS['{cap_id}']['enabled'] must be False"
                )
            meta = get_flag_metadata(cap_id)
            if meta is None:
                # Flag not registered — skip this cap
                continue
            assert not meta.get("enabled", True), (
                f"Feature flag for '{cap_id}' has enabled=True but should default to False "
                "(rollout-controlled). If this was intentionally enabled, update "
                "PRODUCTION_LIFECYCLE_FLAG_GATED or remove from this set."
            )
