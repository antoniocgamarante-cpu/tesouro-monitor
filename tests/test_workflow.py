import os
import stat
import subprocess
import tempfile
import textwrap
import unittest
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[1]
WORKFLOW_PATH = REPO_ROOT / ".github" / "workflows" / "test-endpoint.yml"
DEFAULT_ENDPOINT_URL = "https://xxwjzvlfotkkzntkicpk.supabase.co/functions/v1/check-alerts"


def workflow_text():
    return WORKFLOW_PATH.read_text()


def extract_run_script():
    lines = workflow_text().splitlines()
    for index, line in enumerate(lines):
        if line.strip() == "run: |":
            base_indent = len(line) - len(line.lstrip())
            script_indent = base_indent + 2
            script_lines = []
            for script_line in lines[index + 1 :]:
                if script_line.strip() and len(script_line) - len(script_line.lstrip()) <= base_indent:
                    break
                script_lines.append(script_line[script_indent:] if len(script_line) >= script_indent else "")
            return "\n".join(script_lines) + "\n"
    raise AssertionError("workflow run script not found")


def write_executable(path, content):
    path.write_text(textwrap.dedent(content))
    path.chmod(path.stat().st_mode | stat.S_IXUSR)


class WorkflowTests(unittest.TestCase):
    def test_workflow_runs_on_hourly_schedule(self):
        text = workflow_text()

        self.assertIn("schedule:", text)
        self.assertIn("cron: '0 * * * *'", text)
        self.assertIn("workflow_dispatch:", text)

    def test_workflow_uses_supabase_secret_only_for_auth(self):
        text = workflow_text()

        self.assertIn("SUPABASE_ANON_KEY: ${{ secrets.SUPABASE_ANON_KEY }}", text)
        self.assertNotIn("CHECK_RATES_API_TOKEN", text)
        self.assertIn("CHECK_RATES_ENDPOINT_URL: ${{ vars.CHECK_RATES_ENDPOINT_URL }}", text)
        self.assertIn(DEFAULT_ENDPOINT_URL, text)

    def run_workflow_script(self, *, curl_body='{"triggered":false}', curl_exit=0, env=None):
        script = extract_run_script()
        with tempfile.TemporaryDirectory() as tmpdir:
            temp_path = Path(tmpdir)
            bin_path = temp_path / "bin"
            bin_path.mkdir()
            captured_url = temp_path / "curl-url"

            write_executable(
                bin_path / "curl",
                f"""\
                #!/usr/bin/env bash
                url=""
                for arg in "$@"; do
                  case "$arg" in
                    http://*|https://*) url="$arg" ;;
                  esac
                done
                printf '%s\\n' "$url" > "{captured_url}"
                if [ "{curl_exit}" -ne 0 ]; then
                  echo "curl failed" >&2
                  exit "{curl_exit}"
                fi
                printf '%s\\n' '{curl_body}'
                """,
            )
            write_executable(
                bin_path / "jq",
                """\
                #!/usr/bin/env python3
                import json
                import sys

                args = sys.argv[1:]
                expression = args[-1]
                data = json.load(sys.stdin)
                if expression == ".triggered // false":
                    print("true" if data.get("triggered", False) is True else "false")
                elif expression == ".messages[]":
                    for message in data.get("messages", []):
                        print(message)
                else:
                    sys.exit(2)
                """,
            )

            run_env = os.environ.copy()
            run_env.update(
                {
                    "PATH": f"{bin_path}{os.pathsep}{run_env['PATH']}",
                    "SUPABASE_ANON_KEY": "test-anon-key",
                    "CHECK_RATES_ENDPOINT_URL": "",
                }
            )
            if env:
                run_env.update(env)

            result = subprocess.run(
                ["bash", "-c", script],
                cwd=temp_path,
                env=run_env,
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            used_url = captured_url.read_text().strip() if captured_url.exists() else None
            return result, used_url

    def test_run_script_uses_default_endpoint_and_reports_alerts(self):
        result, used_url = self.run_workflow_script(
            curl_body='{"triggered":true,"messages":["taxa encontrada"]}'
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(used_url, DEFAULT_ENDPOINT_URL)
        self.assertIn("ALERTA DISPARADO", result.stdout)
        self.assertIn("taxa encontrada", result.stdout)

    def test_run_script_allows_custom_endpoint(self):
        result, used_url = self.run_workflow_script(
            env={"CHECK_RATES_ENDPOINT_URL": "https://example.test/check-alerts"}
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(used_url, "https://example.test/check-alerts")
        self.assertIn("Nenhum alerta disparado.", result.stdout)

    def test_run_script_fails_when_secret_missing(self):
        result, used_url = self.run_workflow_script(env={"SUPABASE_ANON_KEY": ""})

        self.assertNotEqual(result.returncode, 0)
        self.assertIsNone(used_url)
        self.assertIn("SUPABASE_ANON_KEY secret is required.", result.stdout)

    def test_run_script_fails_on_curl_errors(self):
        result, _ = self.run_workflow_script(curl_exit=22)

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("curl failed", result.stderr)

    def test_run_script_fails_on_invalid_json(self):
        result, _ = self.run_workflow_script(curl_body="not json")

        self.assertNotEqual(result.returncode, 0)


if __name__ == "__main__":
    unittest.main()
