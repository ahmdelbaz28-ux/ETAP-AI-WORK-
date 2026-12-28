"""Launch-audit R16: ABAC resolve_action coverage for the kill-switch surface.

Pins the exact action mapping the CUA kill-switch RBAC gate relies on: the
admin status route reads (any method on the status path, GET/HEAD on the
prefix), activate vs deactivate separation, and the agent-read fallback.
"""

from __future__ import annotations

import pytest

from security.abac import resolve_action


@pytest.mark.parametrize(
    ("method", "path", "expected"),
    (
        ("GET", "/api/v1/admin/cua/kill-switch/status", "kill_switch_read"),
        ("POST", "/api/v1/admin/cua/kill-switch/status", "kill_switch_read"),
        # Exact-path match returns kill_switch_read for ANY method (including
        # POST) — the RBAC gate then rejects writes at the role layer.
        ("POST", "/api/v1/admin/cua/kill-switch", "kill_switch_read"),
        ("GET", "/api/v1/admin/cua/kill-switch", "kill_switch_read"),
        ("GET", "/admin/cua/kill-switch", "kill_switch_read"),
        ("HEAD", "/admin/cua/kill-switch", "kill_switch_read"),
        # A POST to a NON-exact path under the prefix is not a read — activate.
        ("POST", "/admin/cua/kill-switch/activate", "kill_switch_activate"),
        # Deactivate must never be classified as a read or a bare activate.
        ("POST", "/api/v1/admin/cua/kill-switch/deactivate", "kill_switch_deactivate"),
        ("POST", "/api/v1/safety/kill-switch/deactivate", "kill_switch_deactivate"),
        ("POST", "/api/v1/safety/kill-switch", "kill_switch_activate"),
        # The surfaces added to _HUMAN_ONLY_PREFIXES fall through to their
        # standard action mapping (human-only enforcement happens at the
        # ABAC layer via the prefix tuple, not via resolve_action).
        ("GET", "/api/v1/agents/health", "read"),
        ("GET", "/api/v1/etap/draw", "dual_control_read"),
    ),
)
def test_resolve_action_kill_switch_surface(method: str, path: str, expected: str | None):
    assert resolve_action(method, path) == expected


def test_resolve_action_agent_read_fallback():
    assert resolve_action("GET", "/api/v1/agents") == "read"
    assert resolve_action("GET", "/api/v1/agents/registry") == "read"
    assert resolve_action("POST", "/api/v1/agents/registry") == "execute"


@pytest.mark.parametrize(
    ("method", "path", "expected"),
    (
        # DEP-5 voice / audio surfaces.
        ("POST", "/api/v1/audio/sanitize", "audio_sanitize"),
        ("GET", "/api/v1/audio/transcribe/status", "read"),
        ("POST", "/api/v1/audio/transcribe", "audio_transcribe"),
        # U-02 diagnostics build parity.
        ("GET", "/api/v1/diagnostics/ui-build", "read"),
        # Draw dual-control creation sub-paths.
        ("POST", "/api/v1/etap/draw/propose", "dual_control_create"),
        ("POST", "/api/v1/etap/draw/from-project", "dual_control_create"),
        ("PUT", "/api/v1/etap/draw/other", "dual_control_approve"),
        # Read-only provider catalog & auxiliary status probes.
        ("GET", "/api/v1/providers/catalog", "read"),
        ("GET", "/api/v1/etap-gui/health", "read"),
        ("GET", "/api/v1/gis/status", "read"),
        # Templates & data import.
        ("GET", "/api/v1/templates", "read"),
        ("POST", "/api/v1/data-import", "execute"),
    ),
)
def test_resolve_action_auxiliary_surfaces(method: str, path: str, expected: str):
    assert resolve_action(method, path) == expected


def test_resolve_action_machine_observability_allowlist_constants():
    """The engineering API-key allowlist must include the ops probe surfaces."""
    from security.abac import ENGINEERING_API_KEY_ALLOWLIST

    for surface in ("/metrics", "/api/v1/providers/catalog", "/api/v1/feature-flags"):
        assert surface in ENGINEERING_API_KEY_ALLOWLIST
