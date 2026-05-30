import re
import unittest
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[1]
WORKFLOW_PATH = REPO_ROOT / ".github" / "workflows" / "test-endpoint.yml"


class TestEndpointWorkflow(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.workflow = WORKFLOW_PATH.read_text(encoding="utf-8")

    def test_workflow_is_in_github_actions_directory(self):
        self.assertTrue(WORKFLOW_PATH.exists())
        self.assertFalse((REPO_ROOT / "github" / "workflows" / "test-endpoint.yml").exists())

    def test_monitor_runs_on_hourly_schedule_and_manual_dispatch(self):
        self.assertIn("schedule:", self.workflow)
        self.assertIn('cron: "0 * * * *"', self.workflow)
        self.assertIn("workflow_dispatch:", self.workflow)

    def test_endpoint_uses_supabase_url_not_api_token_secret(self):
        self.assertIn("vars.CHECK_RATES_ENDPOINT_URL", self.workflow)
        self.assertIn(
            "https://xxwjzvlfotkkzntkicpk.supabase.co/functions/v1/check-alerts",
            self.workflow,
        )
        self.assertNotIn("secrets.CHECK_RATES_API_TOKEN", self.workflow)

    def test_curl_and_json_parsing_fail_fast(self):
        self.assertIn("set -euo pipefail", self.workflow)
        self.assertIn("--fail-with-body", self.workflow)
        self.assertIn("--show-error", self.workflow)
        self.assertRegex(self.workflow, re.compile(r"jq\s+-e\s+\."))


if __name__ == "__main__":
    unittest.main()
