"""Stage 3 C-05 audit test confirming dedicated guard suites across all 6 critical areas."""

from __future__ import annotations

from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent

CRITICAL_GUARD_SUITES: dict[str, tuple[str, ...]] = {
    "cua_kill_switch_isolation": (
        "tests/test_cua_kill_switch_v02_v03_v04.py",
        "tests/test_life_safety.py",
    ),
    "voice_permissions_and_asr_security": (
        "tests/test_security_headers.py",
        "tests/test_audio_routes.py",
        "tests/test_vg03_audio_transcribe.py",
        "tests/engine/test_arabic_text.py",
        "tests/engine/test_voice_gold_set.py",
    ),
    "chat_stream_retry_failover": (
        "tests/test_a03_chat_stream_retry_failover.py",
    ),
    "study_semantic_cache_and_metrics": (
        "tests/test_a06_study_semantic_cache.py",
        "tests/test_semantic_cache.py",
    ),
    "sse_heartbeat_streaming": (
        "tests/test_c03_sse_heartbeat.py",
    ),
    "zero_guessing_fail_closed": (
        "tests/test_zero_guessing_guard.py",
        "tests/test_a05_engineering_assertions_metric.py",
    ),
}


def test_c05_all_six_critical_guard_suites_exist_and_contain_tests() -> None:
    """Every critical regression area has active pytest coverage inside tests/."""
    assert len(CRITICAL_GUARD_SUITES) == 6
    for area, paths in CRITICAL_GUARD_SUITES.items():
        for rel in paths:
            file_path = REPO_ROOT / rel
            assert file_path.exists(), f"Missing guard test for {area}: {rel}"
            text = file_path.read_text(encoding="utf-8")
            assert "def test_" in text, f"No test functions found in {rel}"


def test_c04_readme_snapshot_comparison_and_paths() -> None:
    """README Deploy Snapshot vs Source Repository table and verifier script pass cleanly."""
    from scripts.verify_readme_paths import verify_readme_paths

    errors = verify_readme_paths(REPO_ROOT)
    assert errors == [], f"README path verification errors: {errors}"
