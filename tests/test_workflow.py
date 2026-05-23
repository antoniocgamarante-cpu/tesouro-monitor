from pathlib import Path
import unittest


WORKFLOW = Path(__file__).resolve().parents[1] / ".github" / "workflows" / "test-endpoint.yml"


class WorkflowRegressionTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.workflow = WORKFLOW.read_text(encoding="utf-8")

    def test_monitor_runs_on_schedule_and_manual_dispatch(self):
        self.assertIn("schedule:", self.workflow)
        self.assertIn('cron: "0 * * * *"', self.workflow)
        self.assertIn("workflow_dispatch:", self.workflow)

    def test_endpoint_failures_do_not_look_like_successful_no_alert_runs(self):
        self.assertIn("set -euo pipefail", self.workflow)
        self.assertIn("--fail-with-body", self.workflow)
        self.assertIn("jq -e .", self.workflow)

    def test_required_secrets_are_checked_before_curl(self):
        self.assertIn("SUPABASE_ANON_KEY: ${{ secrets.SUPABASE_ANON_KEY }}", self.workflow)
        self.assertIn("CHECK_RATES_ENDPOINT: ${{ secrets.CHECK_RATES_API_TOKEN }}", self.workflow)
        self.assertIn("SUPABASE_ANON_KEY secret is required.", self.workflow)
        self.assertIn("CHECK_RATES_API_TOKEN secret must contain", self.workflow)


if __name__ == "__main__":
    unittest.main()
