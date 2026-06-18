import json
import os
import pathlib
import stat
import subprocess
import tempfile
import textwrap
import unittest


REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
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
            script_lines = []
            for script_line in lines[index + 1 :]:
                if script_line.startswith("          "):
                    script_lines.append(script_line[10:])
                    continue
                if not script_line.strip():
                    script_lines.append("")
                    continue
                break
            return "\n".join(script_lines) + "\n"
    raise AssertionError("workflow run script not found")


def write_executable(path, content):
    path.write_text(textwrap.dedent(content).lstrip(), encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)


class WorkflowTests(unittest.TestCase):
    def test_workflow_runs_hourly_and_keeps_manual_dispatch(self):
        text = workflow_text()

        self.assertIn("schedule:", text)
        self.assertIn("cron: '0 * * * *'", text)
        self.assertIn("workflow_dispatch:", text)

    def test_workflow_separates_endpoint_url_from_auth_secret(self):
        text = workflow_text()

        self.assertIn("SUPABASE_ANON_KEY: ${{ secrets.SUPABASE_ANON_KEY }}", text)
        self.assertIn("CHECK_RATES_ENDPOINT_URL: ${{ vars.CHECK_RATES_ENDPOINT_URL }}", text)
        self.assertIn(DEFAULT_ENDPOINT_URL, text)
        self.assertNotIn("CHECK_RATES_API_TOKEN", text)

    def test_default_endpoint_alert_response(self):
        result, curl_args = self.run_workflow_script(
            {
                "SUPABASE_ANON_KEY": "anon-token",
                "CURL_RESPONSE": json.dumps(
                    {"triggered": True, "messages": ["rate threshold crossed"]}
                ),
            }
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("ALERTA DISPARADO! Mensagens:", result.stdout)
        self.assertIn("rate threshold crossed", result.stdout)
        self.assertIn(DEFAULT_ENDPOINT_URL, curl_args)
        self.assertIn("Authorization: Bearer anon-token", curl_args)

    def test_custom_endpoint_no_alert_response(self):
        custom_endpoint = "https://example.test/functions/v1/check-alerts"
        result, curl_args = self.run_workflow_script(
            {
                "SUPABASE_ANON_KEY": "anon-token",
                "CHECK_RATES_ENDPOINT_URL": custom_endpoint,
                "CURL_RESPONSE": json.dumps({"triggered": False, "messages": []}),
            }
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Nenhum alerta disparado.", result.stdout)
        self.assertIn(custom_endpoint, curl_args)
        self.assertNotIn(DEFAULT_ENDPOINT_URL, curl_args)

    def test_missing_secret_fails_before_calling_endpoint(self):
        result, curl_args = self.run_workflow_script(
            {"CURL_RESPONSE": json.dumps({"triggered": False})},
            include_secret=False,
        )

        self.assertEqual(result.returncode, 1)
        self.assertIn("Missing required secret SUPABASE_ANON_KEY", result.stderr)
        self.assertEqual(curl_args, "")

    def test_curl_failure_fails_workflow(self):
        result, _curl_args = self.run_workflow_script(
            {
                "SUPABASE_ANON_KEY": "anon-token",
                "CURL_EXIT": "22",
                "CURL_RESPONSE": json.dumps({"triggered": False}),
            }
        )

        self.assertEqual(result.returncode, 22)
        self.assertIn("curl failed", result.stderr)

    def test_bad_json_response_fails_workflow(self):
        result, _curl_args = self.run_workflow_script(
            {"SUPABASE_ANON_KEY": "anon-token", "CURL_RESPONSE": "not json"}
        )

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("jq parse error", result.stderr)

    def run_workflow_script(self, extra_env, include_secret=True):
        with tempfile.TemporaryDirectory() as temp_dir:
            temp_path = pathlib.Path(temp_dir)
            bin_path = temp_path / "bin"
            bin_path.mkdir()
            curl_args_path = temp_path / "curl-args.txt"
            script_path = temp_path / "workflow.sh"
            script_path.write_text(extract_run_script(), encoding="utf-8")

            write_executable(
                bin_path / "curl",
                """
                #!/usr/bin/env python3
                import os
                import pathlib
                import sys

                pathlib.Path(os.environ["CURL_ARGS_PATH"]).write_text(
                    "\\n".join(sys.argv[1:]),
                    encoding="utf-8",
                )
                if os.environ.get("CURL_EXIT"):
                    sys.stderr.write("curl failed\\n")
                    sys.exit(int(os.environ["CURL_EXIT"]))
                sys.stdout.write(os.environ.get("CURL_RESPONSE", "{}"))
                """,
            )
            write_executable(
                bin_path / "jq",
                """
                #!/usr/bin/env python3
                import json
                import sys

                args = [arg for arg in sys.argv[1:] if arg != "-r"]
                expression = args[-1]
                try:
                    payload = json.loads(sys.stdin.read())
                except json.JSONDecodeError as exc:
                    sys.stderr.write(f"jq parse error: {exc}\\n")
                    sys.exit(4)

                if expression == ".triggered // false":
                    value = payload.get("triggered", False)
                    if isinstance(value, bool):
                        print(str(value).lower())
                    else:
                        print(value)
                elif expression == ".messages[]":
                    try:
                        for message in payload["messages"]:
                            print(message)
                    except Exception as exc:
                        sys.stderr.write(f"jq iteration error: {exc}\\n")
                        sys.exit(5)
                else:
                    sys.stderr.write(f"unsupported jq expression: {expression}\\n")
                    sys.exit(3)
                """,
            )

            env = os.environ.copy()
            env.update(extra_env)
            env["PATH"] = f"{bin_path}{os.pathsep}{env['PATH']}"
            env["CURL_ARGS_PATH"] = str(curl_args_path)
            if not include_secret:
                env.pop("SUPABASE_ANON_KEY", None)

            result = subprocess.run(
                ["bash", str(script_path)],
                check=False,
                env=env,
                text=True,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            curl_args = (
                curl_args_path.read_text(encoding="utf-8")
                if curl_args_path.exists()
                else ""
            )
            return result, curl_args


if __name__ == "__main__":
    unittest.main()
