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
    for index, line in enumerate(lines):
        if line.strip() == "run: |":
            run_indent = len(line) - len(line.lstrip())
            script_lines = []
            for script_line in lines[index + 1 :]:
                if script_line.strip() and len(script_line) - len(script_line.lstrip()) <= run_indent:
                    break
                script_lines.append(script_line[run_indent + 2 :])
            return "\n".join(script_lines)
    raise AssertionError("Workflow run script not found")


def write_executable(path, content):
    path.write_text(textwrap.dedent(content).lstrip(), encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)


class WorkflowTest(unittest.TestCase):
    def run_workflow_script(self, extra_env=None):
        extra_env = extra_env or {}
        with tempfile.TemporaryDirectory() as temp_dir:
            temp_path = Path(temp_dir)
            bin_dir = temp_path / "bin"
            bin_dir.mkdir()
            curl_args = temp_path / "curl-args.txt"

            write_executable(
                bin_dir / "curl",
                """
                #!/usr/bin/env bash
                printf '%s\n' "$@" > "$MOCK_CURL_ARGS"
                if [ "${MOCK_CURL_EXIT:-0}" != "0" ]; then
                  exit "$MOCK_CURL_EXIT"
                fi
                printf '%s' "$MOCK_CURL_RESPONSE"
                """,
            )
            write_executable(
                bin_dir / "jq",
                """
                #!/usr/bin/env python3
                import json
                import sys

                expression = sys.argv[-1]
                data = json.load(sys.stdin)

                if expression == ".triggered // false":
                    value = data.get("triggered", False)
                    if value is True:
                        print("true")
                    elif value is False or value is None:
                        print("false")
                    else:
                        print(value)
                elif expression == ".messages[]":
                    for message in data.get("messages", []):
                        print(message)
                else:
                    print(f"unsupported jq expression: {expression}", file=sys.stderr)
                    sys.exit(2)
                """,
            )

            env = {
                **os.environ,
                "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
                "DEFAULT_CHECK_RATES_ENDPOINT_URL": DEFAULT_ENDPOINT,
                "CHECK_RATES_ENDPOINT_URL": "",
                "SUPABASE_ANON_KEY": "test-anon-key",
                "MOCK_CURL_ARGS": str(curl_args),
                "MOCK_CURL_RESPONSE": '{"triggered": false}',
            }
            env.update(extra_env)

            result = subprocess.run(
                ["bash", "-c", extract_run_script()],
                cwd=temp_path,
                env=env,
                text=True,
                capture_output=True,
                check=False,
            )
            args = curl_args.read_text(encoding="utf-8").splitlines() if curl_args.exists() else []
            return result, args

    def test_workflow_runs_manually_and_hourly(self):
        text = workflow_text()

        self.assertIn("workflow_dispatch:", text)
        self.assertIn("schedule:", text)
        self.assertIn("cron: '0 * * * *'", text)

    def test_workflow_uses_endpoint_url_not_api_token_secret(self):
        text = workflow_text()

        self.assertIn(DEFAULT_ENDPOINT, text)
        self.assertIn("vars.CHECK_RATES_ENDPOINT_URL", text)
        self.assertIn("secrets.SUPABASE_ANON_KEY", text)
        self.assertNotIn("secrets.CHECK_RATES_API_TOKEN", text)

    def test_default_endpoint_success_path(self):
        result, args = self.run_workflow_script()

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(DEFAULT_ENDPOINT, args)
        self.assertIn("Authorization: Bearer test-anon-key", args)
        self.assertIn("Nenhum alerta disparado.", result.stdout)

    def test_custom_endpoint_and_triggered_messages(self):
        custom_endpoint = "https://example.test/functions/v1/check-alerts"

        result, args = self.run_workflow_script(
            {
                "CHECK_RATES_ENDPOINT_URL": custom_endpoint,
                "MOCK_CURL_RESPONSE": '{"triggered": true, "messages": ["IPCA 2029 above 7%"]}',
            }
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(custom_endpoint, args)
        self.assertNotIn(DEFAULT_ENDPOINT, args)
        self.assertIn("ALERTA DISPARADO! Mensagens:", result.stdout)
        self.assertIn("IPCA 2029 above 7%", result.stdout)

    def test_missing_anon_key_fails_before_calling_endpoint(self):
        result, args = self.run_workflow_script({"SUPABASE_ANON_KEY": ""})

        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(args, [])
        self.assertIn("SUPABASE_ANON_KEY secret is required.", result.stderr)

    def test_curl_failure_fails_workflow(self):
        result, _ = self.run_workflow_script({"MOCK_CURL_EXIT": "22"})

        self.assertNotEqual(result.returncode, 0)

    def test_invalid_json_fails_workflow(self):
        result, _ = self.run_workflow_script({"MOCK_CURL_RESPONSE": "not-json"})

        self.assertNotEqual(result.returncode, 0)


if __name__ == "__main__":
    unittest.main()
