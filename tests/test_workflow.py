import os
import stat
import subprocess
import tempfile
import textwrap
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github" / "workflows" / "test-endpoint.yml"
DEFAULT_ENDPOINT = "https://xxwjzvlfotkkzntkicpk.supabase.co/functions/v1/check-alerts"


def workflow_text():
    return WORKFLOW.read_text(encoding="utf-8")


def extract_run_script():
    lines = workflow_text().splitlines()
    start = lines.index("        run: |") + 1
    script_lines = []

    for line in lines[start:]:
        if line and not line.startswith("          "):
            break
        script_lines.append(line[10:] if line.startswith("          ") else "")

    return "\n".join(script_lines) + "\n"


class WorkflowTests(unittest.TestCase):
    def test_workflow_runs_hourly_and_manually(self):
        text = workflow_text()

        self.assertIn("schedule:", text)
        self.assertIn('- cron: "0 * * * *"', text)
        self.assertIn("workflow_dispatch:", text)

    def test_workflow_uses_supabase_auth_and_endpoint_variable(self):
        text = workflow_text()

        self.assertIn("SUPABASE_ANON_KEY: ${{ secrets.SUPABASE_ANON_KEY }}", text)
        self.assertIn("CHECK_RATES_ENDPOINT_URL: ${{ vars.CHECK_RATES_ENDPOINT_URL }}", text)
        self.assertIn(DEFAULT_ENDPOINT, text)
        self.assertIn('curl --fail --silent --show-error -X POST "$ENDPOINT_URL"', text)
        self.assertNotIn("CHECK_RATES_API_TOKEN", text)

    def test_default_endpoint_reports_alert_messages(self):
        result, curl_args = run_workflow(
            curl_response='{"triggered":true,"messages":["rate hit"]}'
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(DEFAULT_ENDPOINT, curl_args)
        self.assertIn("Authorization: Bearer test-anon-key", curl_args)
        self.assertIn("ALERTA DISPARADO! Mensagens:", result.stdout)
        self.assertIn("rate hit", result.stdout)

    def test_custom_endpoint_can_report_no_alert(self):
        custom_endpoint = "https://example.test/functions/v1/check-alerts"

        result, curl_args = run_workflow(
            curl_response='{"triggered":false}',
            env={"CHECK_RATES_ENDPOINT_URL": custom_endpoint},
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(custom_endpoint, curl_args)
        self.assertNotIn(DEFAULT_ENDPOINT, curl_args)
        self.assertIn("Nenhum alerta disparado.", result.stdout)

    def test_missing_supabase_secret_fails_before_calling_endpoint(self):
        result, curl_args = run_workflow(env={"SUPABASE_ANON_KEY": ""})

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("SUPABASE_ANON_KEY secret is required", result.stdout)
        self.assertEqual(curl_args, "")

    def test_curl_failure_fails_the_workflow(self):
        result, _ = run_workflow(curl_exit=22)

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("mock curl failure", result.stderr)

    def test_bad_json_fails_the_workflow(self):
        result, _ = run_workflow(curl_response="not json")

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("jq: parse error", result.stderr)


def run_workflow(curl_response='{"triggered":false}', env=None, curl_exit=0):
    with tempfile.TemporaryDirectory() as temp_dir:
        temp_path = Path(temp_dir)
        bin_path = temp_path / "bin"
        bin_path.mkdir()

        curl_args_path = temp_path / "curl.args"
        write_executable(
            bin_path / "curl",
            """\
            #!/bin/sh
            printf '%s\n' "$@" > "$MOCK_CURL_ARGS"
            if [ "${MOCK_CURL_EXIT:-0}" -ne 0 ]; then
              echo "mock curl failure" >&2
              exit "$MOCK_CURL_EXIT"
            fi
            printf '%s' "$MOCK_CURL_RESPONSE"
            """,
        )
        write_executable(
            bin_path / "jq",
            """\
            #!/usr/bin/env python3
            import json
            import sys

            jq_filter = sys.argv[-1]
            try:
                payload = json.load(sys.stdin)
            except Exception as exc:
                print(f"jq: parse error: {exc}", file=sys.stderr)
                sys.exit(4)

            if jq_filter == ".triggered // false":
                print(str(payload.get("triggered", False)).lower())
            elif jq_filter == ".messages[]":
                messages = payload.get("messages")
                if not isinstance(messages, list):
                    print("jq: Cannot iterate over null", file=sys.stderr)
                    sys.exit(5)
                for message in messages:
                    print(message)
            else:
                print(f"unsupported jq filter: {jq_filter}", file=sys.stderr)
                sys.exit(3)
            """,
        )

        script_path = temp_path / "workflow.sh"
        script_path.write_text(extract_run_script(), encoding="utf-8")

        run_env = {
            **os.environ,
            "PATH": f"{bin_path}:{os.environ['PATH']}",
            "SUPABASE_ANON_KEY": "test-anon-key",
            "CHECK_RATES_ENDPOINT_URL": "",
            "MOCK_CURL_ARGS": str(curl_args_path),
            "MOCK_CURL_RESPONSE": curl_response,
            "MOCK_CURL_EXIT": str(curl_exit),
        }
        if env:
            run_env.update(env)

        result = subprocess.run(
            ["bash", str(script_path)],
            check=False,
            capture_output=True,
            text=True,
            env=run_env,
        )
        curl_args = (
            curl_args_path.read_text(encoding="utf-8")
            if curl_args_path.exists()
            else ""
        )
        return result, curl_args


def write_executable(path, contents):
    path.write_text(textwrap.dedent(contents), encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)


if __name__ == "__main__":
    unittest.main()
