import os
import re
import stat
import subprocess
import tempfile
import textwrap
import unittest
from pathlib import Path


WORKFLOW_PATH = Path(__file__).resolve().parents[1] / ".github" / "workflows" / "test-endpoint.yml"
WORKFLOW = WORKFLOW_PATH.read_text()
DEFAULT_ENDPOINT = "https://xxwjzvlfotkkzntkicpk.supabase.co/functions/v1/check-alerts"


def extract_run_script():
    match = re.search(r"(?ms)^        run: \|\n(?P<body>(?:          .*(?:\n|$))+)", WORKFLOW)
    if not match:
        raise AssertionError("workflow run block not found")

    return "\n".join(
        line[10:] if line.startswith("          ") else line
        for line in match.group("body").splitlines()
    )


class WorkflowTest(unittest.TestCase):
    def test_workflow_runs_on_hourly_schedule_and_manual_dispatch(self):
        self.assertRegex(WORKFLOW, r'(?m)^  schedule:\n    - cron: "0 \* \* \* \*"$')
        self.assertRegex(WORKFLOW, r"(?m)^  workflow_dispatch:$")

    def test_workflow_uses_endpoint_url_not_api_token_as_curl_url(self):
        self.assertIn(f"CHECK_RATES_ENDPOINT_URL:-{DEFAULT_ENDPOINT}", WORKFLOW)
        self.assertIn('curl -fsS -X POST "$ENDPOINT_URL"', WORKFLOW)
        self.assertNotIn("${{ secrets.CHECK_RATES_API_TOKEN }}", WORKFLOW)

    def test_workflow_fails_fast_for_missing_secret_http_errors_and_bad_json(self):
        self.assertIn("set -euo pipefail", WORKFLOW)
        self.assertIn("SUPABASE_ANON_KEY secret is required.", WORKFLOW)
        self.assertIn("curl -fsS", WORKFLOW)
        self.assertIn("jq -r '.triggered // false'", WORKFLOW)

    def test_run_script_calls_default_endpoint_with_supabase_auth(self):
        result, curl_args = self.run_script_with_mocked_tools(
            curl_response='{"triggered":true,"messages":["ok"]}',
            jq_triggered="true",
            jq_messages="ok",
            endpoint_url="",
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("ALERTA DISPARADO!", result.stdout)
        self.assertIn(DEFAULT_ENDPOINT, curl_args)
        self.assertIn("Authorization: Bearer anon-secret", curl_args)

    def test_run_script_uses_custom_endpoint_and_handles_no_alerts(self):
        custom_endpoint = "https://example.test/functions/v1/check-alerts"
        result, curl_args = self.run_script_with_mocked_tools(
            curl_response='{"triggered":false,"messages":[]}',
            jq_triggered="false",
            jq_messages="",
            endpoint_url=custom_endpoint,
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Nenhum alerta disparado.", result.stdout)
        self.assertIn(custom_endpoint, curl_args)

    def test_run_script_fails_before_curl_when_supabase_secret_is_missing(self):
        script = extract_run_script()

        with tempfile.TemporaryDirectory() as temp_dir:
            temp_path = Path(temp_dir)
            curl_path = temp_path / "curl"
            curl_path.write_text("#!/bin/sh\necho curl should not run >&2\nexit 99\n")
            curl_path.chmod(curl_path.stat().st_mode | stat.S_IXUSR)

            env = {
                key: value
                for key, value in os.environ.items()
                if key not in {"SUPABASE_ANON_KEY", "CHECK_RATES_ENDPOINT_URL"}
            }
            env["PATH"] = f"{temp_path}{os.pathsep}{os.environ['PATH']}"

            result = subprocess.run(
                ["bash", "-c", script],
                env=env,
                text=True,
                capture_output=True,
                check=False,
            )

            self.assertNotEqual(result.returncode, 0)
            self.assertIn("SUPABASE_ANON_KEY secret is required.", result.stderr)
            self.assertNotIn("curl should not run", result.stderr)

    def test_run_script_fails_when_curl_fails(self):
        result, _ = self.run_script_with_mocked_tools(
            curl_response="upstream failure",
            jq_triggered="false",
            jq_messages="",
            curl_exit_code=22,
        )

        self.assertEqual(result.returncode, 22)
        self.assertNotIn("Nenhum alerta disparado.", result.stdout)

    def test_run_script_fails_when_json_parse_fails(self):
        result, _ = self.run_script_with_mocked_tools(
            curl_response="not-json",
            jq_triggered="",
            jq_messages="",
            jq_triggered_exit_code=4,
        )

        self.assertEqual(result.returncode, 4)
        self.assertNotIn("Nenhum alerta disparado.", result.stdout)

    def run_script_with_mocked_tools(
        self,
        *,
        curl_response,
        jq_triggered,
        jq_messages,
        endpoint_url="",
        curl_exit_code=0,
        jq_triggered_exit_code=0,
    ):
        script = extract_run_script()

        with tempfile.TemporaryDirectory() as temp_dir:
            temp_path = Path(temp_dir)
            calls_path = temp_path / "curl.calls"
            curl_path = temp_path / "curl"
            jq_path = temp_path / "jq"

            curl_path.write_text(
                textwrap.dedent(
                    f"""\
                    #!/bin/sh
                    printf '%s\\n' "$@" > "{calls_path}"
                    printf '%s\\n' '{curl_response}'
                    exit {curl_exit_code}
                    """
                )
            )
            jq_path.write_text(
                textwrap.dedent(
                    f"""\
                    #!/bin/sh
                    input=$(cat)
                    case "$*" in
                      *".triggered // false"*) printf '%s\\n' '{jq_triggered}'; exit {jq_triggered_exit_code} ;;
                      *".messages[]?"*) printf '%s\\n' '{jq_messages}' ;;
                      *) printf 'unexpected jq query: %s\\n' "$*" >&2; exit 2 ;;
                    esac
                    """
                )
            )
            curl_path.chmod(curl_path.stat().st_mode | stat.S_IXUSR)
            jq_path.chmod(jq_path.stat().st_mode | stat.S_IXUSR)

            env = {
                **os.environ,
                "PATH": f"{temp_path}{os.pathsep}{os.environ['PATH']}",
                "SUPABASE_ANON_KEY": "anon-secret",
                "CHECK_RATES_ENDPOINT_URL": endpoint_url,
            }

            result = subprocess.run(
                ["bash", "-c", script],
                env=env,
                text=True,
                capture_output=True,
                check=False,
            )

            curl_args = calls_path.read_text() if calls_path.exists() else ""
            return result, curl_args


if __name__ == "__main__":
    unittest.main()
