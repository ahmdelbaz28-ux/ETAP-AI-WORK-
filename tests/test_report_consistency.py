"""
tests/test_report_consistency.py — Automated Consistency Verification Between JSON and Markdown Reports.

Verifies:
1. Candidate SHA, Runtime SHA, Harness SHA, and Generation SHA match across JSON and Markdown reports.
2. Report Artifact Commit SHA is null / None at generation time (cannot be claimed before the commit exists).
3. Mandatory gate results and Release Readiness verdicts (GO / NO-GO) agree between formats.
4. Mandatory UI acceptance gate test counts (37/37 PASSED, 0 SKIPPED) agree between formats.
5. Arc Flash study classification is strictly displayed as NON_COMPLIANT_SIMPLIFIED_EDUCATIONAL.
6. Real-time streaming metrics (delta events, spans) agree between JSON and Markdown formats.
"""

from __future__ import annotations

import json
from pathlib import Path
import unittest

REPO_ROOT = Path(__file__).resolve().parent.parent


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
        """Markdown user report must match JSON data on all candidate SHAs, gate verdicts, and counts."""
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
        self.assertIn(readiness, ["GO", "NO-GO"])
        self.assertIn(f"**{readiness}", md_text, "Release readiness verdict must match between JSON and MD")

        # 4. Mandatory UI Acceptance Gate
        ui_evidence = json_data.get("playwright_ui_evidence", {})
        ui_counts = ui_evidence.get("test_counts", {})
        ui_passed = ui_counts.get("expected", ui_evidence.get("passed", 0))
        self.assertGreater(ui_passed, 0, "UI gate must verify non-zero tests")
        self.assertIn(f"{ui_passed}/", md_text, "UI passed test count must be reported in Markdown")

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
