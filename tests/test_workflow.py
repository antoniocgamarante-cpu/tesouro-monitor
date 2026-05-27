import unittest
from pathlib import Path


WORKFLOW_PATH = Path(__file__).resolve().parents[1] / ".github" / "workflows" / "test-endpoint.yml"
WORKFLOW = WORKFLOW_PATH.read_text()


class WorkflowTest(unittest.TestCase):
    def test_workflow_runs_on_hourly_schedule_and_manual_dispatch(self):
        self.assertRegex(WORKFLOW, r"(?m)^  schedule:\n    - cron: \"0 \* \* \* \*\"$")
        self.assertRegex(WORKFLOW, r"(?m)^  workflow_dispatch:$")

    def test_workflow_uses_endpoint_url_not_api_token_as_curl_url(self):
        self.assertIn(
            "CHECK_RATES_ENDPOINT_URL:-https://xxwjzvlfotkkzntkicpk.supabase.co/functions/v1/check-alerts",
            WORKFLOW,
        )
        self.assertIn('curl -fsS -X POST "$ENDPOINT_URL"', WORKFLOW)
        self.assertNotIn("${{ secrets.CHECK_RATES_API_TOKEN }}", WORKFLOW)

    def test_workflow_fails_fast_for_missing_secret_http_errors_and_bad_json(self):
        self.assertIn("set -euo pipefail", WORKFLOW)
        self.assertIn("SUPABASE_ANON_KEY secret is required.", WORKFLOW)
        self.assertIn("curl -fsS", WORKFLOW)
        self.assertIn("jq -r '.triggered // false'", WORKFLOW)


if __name__ == "__main__":
    unittest.main()
