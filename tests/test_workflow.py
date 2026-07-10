import os
import stat
import subprocess
import tempfile
import textwrap
import unittest
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[1]
WORKFLOW_PATH = REPO_ROOT / ".github" / "workflows" / "test-endpoint.yml"
DEFAULT_ENDPOINT_URL = (
    "https://xxwjzvlfotkkzntkicpk.supabase.co/functions/v1/check-alerts"
)


def workflow_text():
    return WORKFLOW_PATH.read_text(encoding="utf-8")


def extract_run_script():
    lines = workflow_text().splitlines()
    for index, line in enumerate(lines):
        if line.strip() == "run: |":
            run_indent = len(line) - len(line.lstrip(" "))
            script_lines = []
            for script_line in lines[index + 1 :]:
                if script_line.strip():
                    indent = len(script_line) - len(script_line.lstrip(" "))
                    if indent <= run_indent:
                        break
                    script_lines.append(script_line[run_indent + 2 :])
                else:
                    script_lines.append("")
            return "\n".join(script_lines) + "\n"
    raise AssertionError("workflow run script not found")


class WorkflowInvariantTests(unittest.TestCase):
    def test_workflow_runs_on_schedule_and_manual_dispatch(self):
        text = workflow_text()

        self.assertIn("schedule:", text)
        self.assertIn('cron: "0 * * * *"', text)
        self.assertIn("workflow_dispatch:", text)

    def test_endpoint_and_auth_are_separate(self):
        text = workflow_text()

        self.assertIn("SUPABASE_ANON_KEY: ${{ secrets.SUPABASE_ANON_KEY }}", text)
        self.assertIn("CHECK_RATES_ENDPOINT_URL: ${{ vars.CHECK_RATES_ENDPOINT_URL }}", text)
        self.assertIn(DEFAULT_ENDPOINT_URL, text)
        self.assertNotIn("CHECK_RATES_API_TOKEN", text)

    def test_script_fails_fast_on_http_and_json_errors(self):
        script = extract_run_script()

        self.assertIn("set -euo pipefail", script)
        self.assertIn("curl --fail --silent --show-error", script)
        self.assertIn("jq -r '.triggered // false'", script)


class WorkflowScriptTests(unittest.TestCase):
    def run_script(
        self,
        *,
        response='{"triggered": false}',
        curl_exit="0",
        endpoint_url="",
        include_secret=True,
    ):
        script = extract_run_script()

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            bin_path = tmp_path / "bin"
            bin_path.mkdir()
            curl_args_path = tmp_path / "curl_args.txt"

            self.write_executable(
                bin_path / "curl",
                f"""\
                #!/usr/bin/env python3
                import os
                import pathlib
                import sys

                pathlib.Path(os.environ["CURL_ARGS_PATH"]).write_text(
                    "\\n".join(sys.argv[1:]),
                    encoding="utf-8",
                )
                exit_code = int(os.environ.get("STUB_CURL_EXIT", "0"))
                if exit_code:
                    sys.exit(exit_code)
                print(os.environ["STUB_RESPONSE"])
                """,
            )
            self.write_executable(
                bin_path / "jq",
                """\
                #!/usr/bin/env python3
                import json
                import sys

                document = json.loads(sys.stdin.read())
                expression = sys.argv[-1]
                if expression == ".triggered // false":
                    print(str(document.get("triggered", False)).lower())
                elif expression == ".messages[]?":
                    for message in document.get("messages", []):
                        print(message)
                else:
                    print(f"unexpected jq expression: {expression}", file=sys.stderr)
                    sys.exit(2)
                """,
            )

            env = os.environ.copy()
            env.update(
                {
                    "PATH": f"{bin_path}{os.pathsep}{env['PATH']}",
                    "CURL_ARGS_PATH": str(curl_args_path),
                    "STUB_RESPONSE": response,
                    "STUB_CURL_EXIT": curl_exit,
                    "CHECK_RATES_ENDPOINT_URL": endpoint_url,
                }
            )
            if include_secret:
                env["SUPABASE_ANON_KEY"] = "test-anon-key"
            else:
                env.pop("SUPABASE_ANON_KEY", None)

            result = subprocess.run(
                ["bash", "-c", script],
                check=False,
                cwd=REPO_ROOT,
                env=env,
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )

            curl_args = ""
            if curl_args_path.exists():
                curl_args = curl_args_path.read_text(encoding="utf-8")
            return result, curl_args

    @staticmethod
    def write_executable(path, content):
        path.write_text(textwrap.dedent(content), encoding="utf-8")
        path.chmod(path.stat().st_mode | stat.S_IXUSR)

    def test_default_endpoint_alert_path(self):
        result, curl_args = self.run_script(
            response='{"triggered": true, "messages": ["Taxa alvo atingida"]}'
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(DEFAULT_ENDPOINT_URL, curl_args)
        self.assertIn("Authorization: Bearer test-anon-key", curl_args)
        self.assertIn("ALERTA DISPARADO", result.stdout)
        self.assertIn("Taxa alvo atingida", result.stdout)

    def test_custom_endpoint_no_alert_path(self):
        result, curl_args = self.run_script(
            endpoint_url="https://example.test/custom-check",
            response='{"triggered": false}',
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("https://example.test/custom-check", curl_args)
        self.assertNotIn(DEFAULT_ENDPOINT_URL, curl_args)
        self.assertIn("Nenhum alerta disparado.", result.stdout)

    def test_missing_secret_fails_before_curl(self):
        result, curl_args = self.run_script(include_secret=False)

        self.assertNotEqual(result.returncode, 0)
        self.assertEqual("", curl_args)
        self.assertIn("SUPABASE_ANON_KEY secret is required.", result.stderr)

    def test_curl_failure_fails_the_workflow(self):
        result, _ = self.run_script(curl_exit="22")

        self.assertNotEqual(result.returncode, 0)

    def test_invalid_json_fails_the_workflow(self):
        result, _ = self.run_script(response="not-json")

        self.assertNotEqual(result.returncode, 0)


if __name__ == "__main__":
    unittest.main()
