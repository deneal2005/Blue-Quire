"""Exercise operator disclosures through the actual HTTP entry point."""
import os
import threading
import unittest
from http.server import ThreadingHTTPServer
from urllib.request import urlopen
from unittest.mock import patch

import app as server_app


class PublicLegalPagesTests(unittest.TestCase):
    def test_policy_routes_render_without_leaking_template_tokens(self):
        env = {
            "SMX_LEGAL_ENTITY": "QA <Print> & Co",
            "SMX_LEGAL_ADDRESS": "Test postal address",
            "SMX_GRIEVANCE_CONTACT": "Test support officer",
            "SMX_SUPPORT_EMAIL": "support@unit-tests.invalid",
            "SMX_POLICY_EFFECTIVE_DATE": "2025-01-01",
            "SMX_POLICY_APPROVED": "false",
        }
        with patch.dict(os.environ, env):
            with ThreadingHTTPServer(("127.0.0.1", 0), server_app.RequestHandler) as server:
                thread = threading.Thread(target=server.serve_forever, daemon=True)
                thread.start()
                base = f"http://127.0.0.1:{server.server_port}"
                try:
                    with urlopen(base + "/legal", timeout=3) as r:
                        page = r.read().decode("utf-8")
                        self.assertEqual(r.status, 200)
                        self.assertEqual(r.headers.get_content_type(), "text/html")
                        self.assertIn("QA &lt;Print&gt; &amp; Co", page)
                        self.assertIn("Draft preview", page)
                        self.assertNotIn("{{LEGAL_ENTITY}}", page)
                        self.assertIn('id="privacy"', page)
                        self.assertIn('id="terms"', page)
                        self.assertIn('id="refunds"', page)
                        self.assertIn('id="support"', page)
                    with urlopen(base + "/static/legal.css", timeout=3) as r:
                        self.assertEqual(r.status, 200)
                        self.assertEqual(r.headers.get_content_type(), "text/css")
                        self.assertTrue(r.read())
                finally:
                    server.shutdown()
                    thread.join(timeout=2)


if __name__ == "__main__":
    unittest.main()
