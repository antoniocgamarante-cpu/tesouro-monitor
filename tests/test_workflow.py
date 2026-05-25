import re
from pathlib import Path


WORKFLOW_PATH = Path(__file__).resolve().parents[1] / ".github" / "workflows" / "test-endpoint.yml"
WORKFLOW = WORKFLOW_PATH.read_text()


def test_workflow_runs_on_hourly_schedule_and_manual_dispatch():
    assert re.search(r"(?m)^  schedule:\n    - cron: \"0 \* \* \* \*\"$", WORKFLOW)
    assert re.search(r"(?m)^  workflow_dispatch:$", WORKFLOW)


def test_workflow_uses_supabase_endpoint_url_not_api_token_as_url():
    assert "CHECK_RATES_ENDPOINT_URL:-https://xxwjzvlfotkkzntkicpk.supabase.co/functions/v1/check-alerts" in WORKFLOW
    assert 'curl -fsS -X POST "$ENDPOINT_URL"' in WORKFLOW
    assert "${{ secrets.CHECK_RATES_API_TOKEN }}" not in WORKFLOW


def test_workflow_fails_fast_for_missing_secret_http_errors_and_bad_json():
    assert "set -euo pipefail" in WORKFLOW
    assert "SUPABASE_ANON_KEY secret is required." in WORKFLOW
    assert "curl -fsS" in WORKFLOW
    assert "jq -r '.triggered // false'" in WORKFLOW
