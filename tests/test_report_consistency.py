"""
tests/test_report_consistency.py — Automated Consistency Verification Between JSON and Markdown Reports.

Verifies:
1. Candidate SHA, Runtime SHA, Harness SHA, and Generation SHA match across JSON and Markdown reports.
2. Report Artifact Commit SHA is null / None at generation time (cannot be claimed before the commit exists).
3. Mandatory gate results and Release Readiness verdicts (GO / NO-GO) agree between formats.
4. Mandatory UI acceptance gate test counts and verdicts agree between formats with zero false PASS claims.
5. Arc Flash study classification is strictly displayed as NON_COMPLIANT_SIMPLIFIED_EDUCATIONAL and displays real blocked status.
6. Real-time streaming metrics (delta events, spans) agree between JSON and Markdown formats.
7. Regression cases injecting conflicting results verify faithful, fail-closed reporting.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, Optional
import unittest

from scripts.test_complete_user_experience import generate_markdown_report_from_json

REPO_ROOT = Path(__file__).resolve().parent.parent


def make_mock_results(
    candidate_sha: str = "04c04f5b83ce890257af8a67e1b2674f3d19915d",
    runtime_sha: str = "04c04f5b83ce890257af8a67e1b2674f3d19915d",
    ident_verdict: str = "VERIFIED_CANDIDATE_DEPLOYED",
    ident_passed: bool = True,
    ui_verdict: str = "VERIFIED_UI_ACCEPTANCE_PASS",
    ui_passed_gate: bool = True,
    ui_counts: Optional[Dict[str, int]] = None,
    ui_reasons: Optional[list[str]] = None,
    study_statuses: Optional[Dict[str, str]] = None,
    stage_3_status: str = "PASS",
    release_readiness: str = "GO",
    all_mandatory_gates_passed: bool = True,
    report_artifact_commit_sha: Optional[str] = None,
    include_worker: bool = True,
) -> Dict[str, Any]:
    if ui_counts is None:
        ui_counts = {"expected": 38, "unexpected": 0, "skipped": 0, "flaky": 0, "total": 38}
    if ui_reasons is None:
        ui_reasons = []

    default_studies = {
        "load_flow": {"status": "PASS", "duration_sec": 1.0, "data_summary": "verified"},
        "short_circuit": {"status": "PASS", "duration_sec": 1.0, "data_summary": "verified"},
        "arc_flash": {"status": "PASS", "duration_sec": 1.0, "data_summary": "verified"},
        "protection_coordination": {"status": "PASS", "duration_sec": 1.0, "data_summary": "verified"},
        "motor_starting": {"status": "PASS", "duration_sec": 1.0, "data_summary": "verified"},
        "harmonic_analysis": {"status": "PASS", "duration_sec": 1.0, "data_summary": "verified"},
        "optimal_power_flow": {"status": "PASS", "duration_sec": 1.0, "data_summary": "verified"},
        "transient_stability": {"status": "PASS", "duration_sec": 1.0, "data_summary": "verified"},
        "cable_sizing": {"status": "PASS", "duration_sec": 1.0, "data_summary": "verified"},
        "earth_grid": {"status": "PASS", "duration_sec": 1.0, "data_summary": "verified"},
        "renewable_integration": {"status": "PASS", "duration_sec": 1.0, "data_summary": "verified"},
        "battery_storage": {"status": "PASS", "duration_sec": 1.0, "data_summary": "verified"},
        "etap_expert": {"status": "PASS", "duration_sec": 1.0, "data_summary": "verified"},
    }
    if study_statuses:
        for sid, st in study_statuses.items():
            if sid in default_studies:
                default_studies[sid]["status"] = st

    stages_direct = {
        "1_infrastructure": {
            "status": "PASS",
            "deployed_sha": runtime_sha,
            "checks": {"readyz": {"data": {"checks": {"project_ref": "guunodspzhcxpmdwwyjv"}}}},
        },
        "2_authentication": {
            "status": "PASS",
            "user": {"email": "staging_tester@ahmedetap.internal", "role": "engineer"},
        },
        "3_engineering_studies": {
            "status": stage_3_status,
            "studies": default_studies,
        },
        "4_chat_streaming": {
            "status": "PASS",
            "delta_events": 74,
            "event_span_sec": 1.2,
            "first_chunk_sec": 1.1,
        },
        "5_security_guards": {
            "status": "PASS",
        },
    }

    endpoints = {
        "direct_origin": {
            "target_url": "https://bazahmedux-ahmedetap.hf.space",
            "stages": stages_direct,
            "defects_encountered": [],
            "overall_status": stage_3_status if stage_3_status != "PASS" else "PASS",
        }
    }
    if include_worker:
        endpoints["worker_proxy"] = {
            "target_url": "https://ahmedetap-staging-proxy.ahmedetap.workers.dev",
            "stages": stages_direct,
            "defects_encountered": [],
            "overall_status": stage_3_status if stage_3_status != "PASS" else "PASS",
        }

    return {
        "execution_timestamp": "2026-10-28T12:00:00.000Z",
        "candidate_release_sha": candidate_sha,
        "tested_runtime_sha": runtime_sha,
        "verification_harness_sha": "04c04f5b83ce890257af8a67e1b2674f3d19915d",
        "report_generation_source_sha": "04c04f5b83ce890257af8a67e1b2674f3d19915d",
        "report_artifact_commit_sha": report_artifact_commit_sha,
        "deployment_identity_verdict": ident_verdict,
        "deployment_identity_passed": ident_passed,
        "endpoints": endpoints,
        "playwright_ui_evidence": {
            "passed_gate": ui_passed_gate,
            "status": "PASS" if ui_passed_gate else "FAIL",
            "verdict": ui_verdict,
            "target_url": "https://etap-ai-work-staging.vercel.app",
            "duration_seconds": 60.0,
            "test_counts": ui_counts,
            "failure_reasons": ui_reasons,
        },
        "ui_gate_passed": ui_passed_gate,
        "ui_gate_verdict": ui_verdict,
        "all_mandatory_gates_passed": all_mandatory_gates_passed,
        "release_readiness": release_readiness,
        "exit_code": 0 if release_readiness == "GO" else 1,
    }


class TestReportConsistency(unittest.TestCase):
    """Test suite ensuring absolute consistency between JSON and Markdown acceptance reports."""

    def setUp(self):
        self.user_json_path = REPO_ROOT / "docs" / "complete_user_experience_report.json"
        self.user_md_path = REPO_ROOT / "docs" / "complete_user_experience_report.md"
        self.matrix_json_path = REPO_ROOT / "docs" / "engineering_capabilities_matrix.json"
        self.matrix_md_path = REPO_ROOT / "docs" / "engineering_capabilities_matrix_report.md"

    def test_complete_user_experience_reports_exist(self):
        """Both JSON and Markdown user experience reports must exist."""
        self.assertTrue(self.user_json_path.is_file(), f"Missing {self.user_json_path}")
        self.assertTrue(self.user_md_path.is_file(), f"Missing {self.user_md_path}")

    def test_report_artifact_commit_sha_is_null_before_commit(self):
        """Report artifact commit SHA must be null at generation time."""
        if not self.user_json_path.is_file():
            self.skipTest("User report JSON not generated yet")
        data = json.loads(self.user_json_path.read_text(encoding="utf-8"))
        self.assertIsNone(
            data.get("report_artifact_commit_sha"),
            "report_artifact_commit_sha must be null in generated report before commit is created",
        )

    def test_markdown_and_json_agree_on_key_identities_and_metrics(self):
        """Markdown user report must match JSON data on candidate SHAs, gate verdicts, and counts."""
        if not self.user_json_path.is_file() or not self.user_md_path.is_file():
            self.skipTest("Reports not generated yet")

        json_data = json.loads(self.user_json_path.read_text(encoding="utf-8"))
        md_text = self.user_md_path.read_text(encoding="utf-8")

        # 1. Candidate SHA
        cand_sha = json_data.get("candidate_release_sha")
        if cand_sha:
            self.assertIn(cand_sha, md_text, "Candidate SHA in JSON must be present in Markdown report")

        # 2. Deployed Runtime SHA
        runtime_sha = json_data.get("tested_runtime_sha") or json_data.get("tested_source_sha")
        if runtime_sha:
            self.assertIn(runtime_sha, md_text, "Tested Runtime SHA in JSON must be present in Markdown report")

        # 3. Release Readiness Verdict
        readiness = json_data.get("release_readiness")
        self.assertIn(readiness, ["GO", "NO-GO", "BLOCKED"])
        self.assertIn(f"**{readiness}", md_text, "Release readiness verdict must match between JSON and MD")

        # 4. Mandatory UI Acceptance Gate
        ui_evidence = json_data.get("playwright_ui_evidence", {})
        ui_counts = ui_evidence.get("test_counts", {})
        ui_passed = ui_counts.get("expected", ui_evidence.get("passed", 0))
        ui_verdict = json_data.get("ui_gate_verdict") or ui_evidence.get("verdict")
        if ui_evidence.get("passed_gate") and ui_passed > 0:
            self.assertIn(f"{ui_passed}/", md_text, "UI passed test count must be reported in Markdown")
            self.assertIn("PASS", md_text)
        else:
            self.assertIn(ui_verdict, md_text, "Blocked/failed UI verdict must appear in Markdown")
            self.assertNotIn("PASS (0/0 PASSED", md_text, "Must never claim 0/0 PASSED")

        # 5. Arc Flash Classification
        self.assertIn(
            "NON_COMPLIANT_SIMPLIFIED_EDUCATIONAL",
            md_text,
            "Markdown report must explicitly declare NON_COMPLIANT_SIMPLIFIED_EDUCATIONAL for Arc Flash",
        )

        # 6. Chat Streaming delta tokens match
        endpoints = json_data.get("endpoints", {})
        if "direct_origin" in endpoints:
            d_tokens = endpoints["direct_origin"].get("stages", {}).get("4_chat_streaming", {}).get("delta_events")
            if d_tokens:
                self.assertIn(f"{d_tokens} tokens", md_text, "Direct origin SSE tokens count must match in Markdown")
        if "worker_proxy" in endpoints:
            w_tokens = endpoints["worker_proxy"].get("stages", {}).get("4_chat_streaming", {}).get("delta_events")
            if w_tokens:
                self.assertIn(f"{w_tokens} tokens", md_text, "Worker proxy SSE tokens count must match in Markdown")

    def test_real_current_report_artifacts_consistency(self):
        """Real current report artifacts in docs/ must be consistent with zero false-PASS entries."""
        if not self.user_json_path.is_file() or not self.user_md_path.is_file():
            self.skipTest("Real report artifacts not present")

        json_data = json.loads(self.user_json_path.read_text(encoding="utf-8"))
        md_text = self.user_md_path.read_text(encoding="utf-8")

        # 1. SHAs
        cand_sha = json_data.get("candidate_release_sha")
        if cand_sha:
            self.assertIn(cand_sha, md_text)
        runtime_sha = json_data.get("tested_runtime_sha") or json_data.get("tested_source_sha")
        if runtime_sha:
            self.assertIn(runtime_sha, md_text)
        self.assertIsNone(json_data.get("report_artifact_commit_sha"))
        self.assertIn("(Report Artifact Commit SHA):** `null", md_text)

        # 2. Release Readiness agrees
        readiness = json_data.get("release_readiness")
        self.assertEqual(readiness, "NO-GO")
        self.assertIn(f"**{readiness}**", md_text)
        self.assertNotIn("NO-GO (مقبول لبيئة Staging)", md_text)

        # 3. Real Arc Flash status agrees
        arc_direct = (
            json_data.get("endpoints", {})
            .get("direct_origin", {})
            .get("stages", {})
            .get("3_engineering_studies", {})
            .get("studies", {})
            .get("arc_flash", {})
            .get("status")
        )
        self.assertEqual(arc_direct, "BLOCKED_ARC_FLASH_DISCLAIMER_NOT_RETURNED")
        self.assertIn("BLOCKED_ARC_FLASH_DISCLAIMER_NOT_RETURNED", md_text)
        # Must NOT report Arc Flash row as PASS
        self.assertNotIn(
            "| - الوميض القوسي (Arc Flash) | IEEE 1584 Annex D (NON_COMPLIANT_SIMPLIFIED_EDUCATIONAL) | نموذج تعليمي مبسط — غير معتمد للسلامة الصناعية | PASS | PASS | **PASS** |",
            md_text,
        )
        self.assertNotIn("PASS (جميع الدراسات الثماني)", md_text)

        # 4. Real UI gate agrees
        ui_verdict = json_data.get("ui_gate_verdict")
        self.assertEqual(ui_verdict, "BLOCKED_PLAYWRIGHT_EVIDENCE_STALE")
        self.assertIn(ui_verdict, md_text)
        self.assertNotIn("0/0 PASSED", md_text)
        self.assertNotIn("PASS (0/0", md_text)
        self.assertIn(
            "| **6. واجهة المستخدم والمسارات (UI E2E)** | Playwright (`smoke`, `navigation`, `login`, `interactive`) | قبول إلزامي لواجهة المستخدم (https://etap-ai-work-staging.vercel.app) | BLOCKED_PLAYWRIGHT_EVIDENCE_STALE (0/0 passed, 0 failed, 0 skipped over 77.74s) | N/A (Client Browser) | **BLOCKED_PLAYWRIGHT_EVIDENCE_STALE** |",
            md_text,
        )

        # 5. Full regenerated markdown matches exactly
        regenerated_md = generate_markdown_report_from_json(json_data)
        self.assertEqual(
            md_text.strip(),
            regenerated_md.strip(),
            "docs/complete_user_experience_report.md must match generate_markdown_report_from_json(json_data)",
        )

    def test_regression_arc_flash_blocked_while_other_studies_pass(self):
        """When Arc Flash is BLOCKED, markdown must show that exact status and never claim PASS for all studies."""
        data = make_mock_results(
            study_statuses={"arc_flash": "BLOCKED_ARC_FLASH_DISCLAIMER_NOT_RETURNED"},
            stage_3_status="FAIL",
            release_readiness="NO-GO",
            all_mandatory_gates_passed=False,
        )
        md = generate_markdown_report_from_json(data)

        # Arc Flash row must explicitly report the blocked status
        self.assertIn("BLOCKED_ARC_FLASH_DISCLAIMER_NOT_RETURNED", md)
        self.assertIn(
            "| - الوميض القوسي (Arc Flash) | IEEE 1584 Annex D (NON_COMPLIANT_SIMPLIFIED_EDUCATIONAL) | نموذج تعليمي مبسط — غير معتمد للسلامة الصناعية | BLOCKED_ARC_FLASH_DISCLAIMER_NOT_RETURNED | BLOCKED_ARC_FLASH_DISCLAIMER_NOT_RETURNED | **BLOCKED_ARC_FLASH_DISCLAIMER_NOT_RETURNED** |",
            md,
        )
        # Stage 3 row must show FAIL summary, not PASS (جميع الدراسات)
        self.assertIn("FAIL (12/13 Passed, 1 BLOCKED)", md)
        self.assertNotIn("PASS (13/13 Passed)", md)
        self.assertIn("| **3. دراسات القوى والشبكات** | `POST /api/v1/studies/run` | HTTP 200, `success: true` لجميع الدراسات | FAIL (12/13 Passed, 1 BLOCKED) | FAIL (12/13 Passed, 1 BLOCKED) | **FAIL** |", md)
        # Top-level readiness must be NO-GO
        self.assertIn("**NO-GO**", md)
        self.assertNotIn("مقبول لبيئة Staging", md)

    def test_regression_stale_playwright_evidence_zero_tests(self):
        """Stale UI evidence with zero test counts must display blocked status, never PASS wording."""
        data = make_mock_results(
            ui_verdict="BLOCKED_PLAYWRIGHT_EVIDENCE_STALE",
            ui_passed_gate=False,
            ui_counts={"expected": 0, "unexpected": 0, "skipped": 0, "flaky": 0, "total": 0},
            ui_reasons=["Playwright evidence is stale (9408.9s old > max allowed 1800.0s)."],
            release_readiness="NO-GO",
            all_mandatory_gates_passed=False,
        )
        md = generate_markdown_report_from_json(data)

        self.assertIn("BLOCKED_PLAYWRIGHT_EVIDENCE_STALE", md)
        self.assertNotIn("0/0 PASSED", md)
        self.assertNotIn("PASS (0/0", md)
        self.assertIn(
            "| **6. واجهة المستخدم والمسارات (UI E2E)** | Playwright (`smoke`, `navigation`, `login`, `interactive`) | قبول إلزامي لواجهة المستخدم (https://etap-ai-work-staging.vercel.app) | BLOCKED_PLAYWRIGHT_EVIDENCE_STALE (0/0 passed, 0 failed, 0 skipped over 60.0s) | N/A (Client Browser) | **BLOCKED_PLAYWRIGHT_EVIDENCE_STALE** |",
            md,
        )
        self.assertIn("**NO-GO**", md)

    def test_regression_unverified_ui_build_identity(self):
        """Unverified deployed UI build identity must report BLOCKED and never emit PASS."""
        data = make_mock_results(
            ui_verdict="BLOCKED_UI_BUILD_IDENTITY_UNVERIFIED",
            ui_passed_gate=False,
            ui_counts={"expected": 38, "unexpected": 0, "skipped": 0, "flaky": 0, "total": 38},
            ui_reasons=["Deployed UI build identity unverified: missing commit SHA."],
            release_readiness="NO-GO",
            all_mandatory_gates_passed=False,
        )
        md = generate_markdown_report_from_json(data)

        self.assertIn("BLOCKED_UI_BUILD_IDENTITY_UNVERIFIED", md)
        self.assertIn("**BLOCKED_UI_BUILD_IDENTITY_UNVERIFIED**", md)
        self.assertNotIn("PASS (38/38 PASSED", md)
        self.assertIn("**NO-GO**", md)

    def test_regression_study_returning_fail_or_blocked(self):
        """A study returning FAIL or BLOCKED must be faithfully displayed without false PASS."""
        data = make_mock_results(
            study_statuses={"short_circuit": "FAIL"},
            stage_3_status="FAIL",
            release_readiness="NO-GO",
            all_mandatory_gates_passed=False,
        )
        md = generate_markdown_report_from_json(data)

        self.assertIn(
            "| - القصر المتماثل (Short Circuit) | IEC 60909 (Ik'' & Ip) | حساب تيارات العطل بدقة | FAIL | FAIL | **FAIL** |",
            md,
        )
        self.assertIn("FAIL (12/13 Passed, 1 FAILED)", md)
        self.assertNotIn("PASS (13/13 Passed)", md)
        self.assertIn("**NO-GO**", md)

    def test_regression_mandatory_gate_no_go_while_subsystems_pass(self):
        """When mandatory gate fails (e.g. candidate SHA mismatch), overall verdict must be strictly NO-GO."""
        data = make_mock_results(
            candidate_sha="04c04f5b83ce890257af8a67e1b2674f3d19915d",
            runtime_sha="68bc5a50b221453d836ab0f4216146ab05503f29",
            ident_verdict="ACTIVE_STAGING_DEPLOYMENT_DIFFERS_FROM_CANDIDATE",
            ident_passed=False,
            release_readiness="NO-GO",
            all_mandatory_gates_passed=False,
        )
        md = generate_markdown_report_from_json(data)

        self.assertIn("ACTIVE_STAGING_DEPLOYMENT_DIFFERS_FROM_CANDIDATE", md)
        # Passing studies and passing UI are reported as passing in their rows
        self.assertIn("PASS (جميع الدراسات الـ 13)", md)
        self.assertIn("PASS (38/38 PASSED over 60.0s)", md)
        # Overall launch readiness is strictly NO-GO and not marked acceptable
        self.assertIn("**NO-GO**", md)
        self.assertNotIn("مقبول لبيئة Staging", md)

    def test_regression_all_mandatory_gates_pass_produces_clean_go(self):
        """When all gates genuinely pass, release readiness is GO with accepted wording."""
        data = make_mock_results(
            release_readiness="GO",
            all_mandatory_gates_passed=True,
        )
        md = generate_markdown_report_from_json(data)

        self.assertIn("**GO** (مقبول لبيئة Staging / مشروط بعدم الدمج بدون أمر المالك)", md)
        self.assertIn("PASS (جميع الدراسات الـ 13)", md)
        self.assertIn("PASS (38/38 PASSED over 60.0s)", md)
        self.assertNotIn("BLOCKED", md)
        self.assertNotIn("FAIL", md)

    def test_regression_provenance_commit_sha_remains_null_before_commit(self):
        """report_artifact_commit_sha must remain null before containing commit exists."""
        data = make_mock_results(report_artifact_commit_sha=None)
        md = generate_markdown_report_from_json(data)
        self.assertIn("null (N/A — containing commit recorded upon commit)", md)
        self.assertNotIn(f"Report Artifact Commit SHA): `{data['candidate_release_sha']}`", md)

    def test_capabilities_matrix_reports_consistency(self):
        """Engineering capabilities matrix JSON and Markdown must be consistent."""
        if not self.matrix_json_path.is_file() or not self.matrix_md_path.is_file():
            self.skipTest("Matrix reports not generated yet")

        m_data = json.loads(self.matrix_json_path.read_text(encoding="utf-8"))
        m_md = self.matrix_md_path.read_text(encoding="utf-8")

        # Check candidate SHA
        cand_sha = m_data.get("audit_metadata", {}).get("candidate_release_sha")
        if cand_sha:
            self.assertIn(cand_sha, m_md)

        # Check report artifact commit sha is null
        self.assertIsNone(m_data.get("audit_metadata", {}).get("report_artifact_commit_sha"))

        # Check Arc Flash classification
        self.assertIn("NON_COMPLIANT_SIMPLIFIED_EDUCATIONAL", m_md)


if __name__ == "__main__":
    unittest.main()
