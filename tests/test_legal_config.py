import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from smarth_xerox import config
from smarth_xerox.legal import render_legal_html, validate_legal_launch


class LegalLaunchTests(unittest.TestCase):
    ENV = {
        "SMX_LEGAL_ENTITY": "Test Print Operator",
        "SMX_LEGAL_ADDRESS": "Test postal address",
        "SMX_GRIEVANCE_CONTACT": "Designated support officer",
        "SMX_SUPPORT_EMAIL": "support@unit-tests.invalid",
        "SMX_POLICY_EFFECTIVE_DATE": "2025-01-01",
        "SMX_POLICY_APPROVED": "true",
    }

    def test_unconfigured_dev_preview_and_prod_guard(self):
        with patch.dict(os.environ, {}, clear=True), patch.object(config, "ENV", "development"):
            page = render_legal_html(b"{{LEGAL_ENTITY}} {{POLICY_STATUS}}").decode()
            self.assertIn("Not configured", page)
            self.assertIn("Draft preview", page)
            validate_legal_launch()
        with patch.dict(os.environ, {}, clear=True), patch.object(config, "ENV", "production"):
            with self.assertRaisesRegex(ValueError, "SMX_LEGAL_ENTITY"):
                validate_legal_launch()

    def test_approved_and_safely_escaped(self):
        with TemporaryDirectory() as directory:
            policy = Path(directory) / "legal-policy.html"
            policy.write_text('<main data-policy-status="reviewed"><section id="privacy">{{LEGAL_ENTITY}} {{LEGAL_ADDRESS}}</section><section id="terms">{{POLICY_EFFECTIVE_DATE}}</section><section id="refunds">{{GRIEVANCE_CONTACT}}</section><section id="support">{{SUPPORT_EMAIL}} {{POLICY_STATUS}}</section></main>', encoding="utf-8")
            with patch.dict(os.environ, {**self.ENV, "SMX_LEGAL_ENTITY": 'Test & <script>alert("x")</script>', "SMX_APPROVED_LEGAL_HTML": str(policy)}, clear=True), patch.object(config, "ENV", "production"):
                validate_legal_launch()
                page = render_legal_html(b"ignored draft").decode()
            self.assertNotIn("<script>", page)
            self.assertIn("&lt;script&gt;", page)
            self.assertIn("Operator approval recorded", page)

    def test_production_rejects_missing_or_draft_policy_artifact(self):
        with TemporaryDirectory() as directory:
            policy = Path(directory) / "legal-policy.html"
            with patch.dict(os.environ, self.ENV, clear=True), patch.object(config, "ENV", "production"):
                with self.assertRaisesRegex(ValueError, "SMX_APPROVED_LEGAL_HTML"):
                    validate_legal_launch()
            policy.write_text('<main data-policy-status="reviewed"><section id="privacy">{{LEGAL_ENTITY}} {{LEGAL_ADDRESS}}</section><section id="terms">{{POLICY_EFFECTIVE_DATE}}</section><section id="refunds">{{GRIEVANCE_CONTACT}}</section><section id="support">{{SUPPORT_EMAIL}} {{POLICY_STATUS}} Draft for review</section></main>', encoding="utf-8")
            with patch.dict(os.environ, {**self.ENV, "SMX_APPROVED_LEGAL_HTML": str(policy)}, clear=True), patch.object(config, "ENV", "production"):
                with self.assertRaisesRegex(ValueError, "draft-only"):
                    validate_legal_launch()

    def test_reject_unreviewed_invalid_contact_or_future_date(self):
        for changes in ({"SMX_POLICY_APPROVED": "false"}, {"SMX_SUPPORT_EMAIL": "not-a-real-email"}, {"SMX_POLICY_EFFECTIVE_DATE": "2999-01-01"}, {"SMX_LEGAL_ENTITY": "TODO"}):
            with self.subTest(changes=changes), patch.dict(os.environ, {**self.ENV, **changes}, clear=True), patch.object(config, "ENV", "production"):
                with self.assertRaises(ValueError):
                    validate_legal_launch()


if __name__ == "__main__":
    unittest.main()
