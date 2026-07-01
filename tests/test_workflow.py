import os
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github" / "workflows" / "test-endpoint.yml"
DEFAULT_ENDPOINT = (
    "https://xxwjzvlfotkkzntkicpk.supabase.co/functions/v1/check-alerts"
)


def workflow_text():
    return WORKFLOW.read_text(encoding="utf-8")


def extract_run_script():
    lines = workflow_text().splitlines()
    start = lines.index("        run: |") + 1
    script_lines = []

    for line in lines[start:]:
        if not line:
            script_lines.append("")
            continue
        if not line.startswith("          "):
            break
        script_lines.append(line[10:])

    return "\n".join(script_lines) + "\n"


class WorkflowTests(unittest.TestCase):
    def test_workflow_keeps_scheduled_monitor_and_manual_dispatch(self):
        content = workflow_text()

        self.assertIn("schedule:", content)
        self.assertIn('- cron: "0 * * * *"', content)
        self.assertIn("workflow_dispatch:", content)

    def test_workflow_separates_auth_secret_from_endpoint_url(self):
        content = workflow_text()

        self.assertIn("SUPABASE_ANON_KEY: ${{ secrets.SUPABASE_ANON_KEY }}", content)
        self.assertIn(
            "CHECK_RATES_ENDPOINT_URL: "
            "${{ vars.CHECK_RATES_ENDPOINT_URL || '"
            f"{DEFAULT_ENDPOINT}' }}",
            content,
        )
        self.assertIn('Bearer ${SUPABASE_ANON_KEY}', content)
        self.assertIn('"${CHECK_RATES_ENDPOINT_URL}"', content)
        self.assertNotIn("CHECK_RATES_API_TOKEN", content)

    def test_shell_script_is_fail_fast(self):
        script = extract_run_script()

        self.assertIn("set -euo pipefail", script)
        self.assertIn("SUPABASE_ANON_KEY secret is required.", script)
        self.assertIn("curl --fail --silent --show-error", script)

    def test_alert_response_prints_messages_and_calls_default_endpoint(self):
        result, curl_args = run_workflow_script(
            response='{"triggered": true, "messages": ["Taxa acima do limite"]}'
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("ALERTA DISPARADO! Mensagens:", result.stdout)
        self.assertIn("Taxa acima do limite", result.stdout)
        self.assertIn(f"Authorization: Bearer test-token", curl_args)
        self.assertIn(DEFAULT_ENDPOINT, curl_args)

    def test_no_alert_response_prints_no_alert_message_with_custom_endpoint(self):
        custom_endpoint = "https://example.test/functions/v1/check-alerts"

        result, curl_args = run_workflow_script(
            response='{"triggered": false, "messages": []}',
            endpoint=custom_endpoint,
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Nenhum alerta disparado.", result.stdout)
        self.assertIn(custom_endpoint, curl_args)

    def test_missing_supabase_secret_fails_before_curl(self):
        result, curl_args = run_workflow_script(token="")

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("SUPABASE_ANON_KEY secret is required.", result.stdout)
        self.assertEqual("", curl_args)

    def test_curl_failure_fails_the_workflow(self):
        result, _ = run_workflow_script(curl_exit_code=22)

        self.assertEqual(result.returncode, 22)

    def test_invalid_json_fails_the_workflow(self):
        result, _ = run_workflow_script(response="not json")

        self.assertNotEqual(result.returncode, 0)


def run_workflow_script(
    *,
    response='{"triggered": false}',
    endpoint=DEFAULT_ENDPOINT,
    token="test-token",
    curl_exit_code=None,
):
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        curl_args_path = tmp_path / "curl-args.txt"
        script_path = tmp_path / "workflow.sh"
        script_path.write_text(extract_run_script(), encoding="utf-8")

        write_executable(
            tmp_path / "curl",
            f"""\
            #!{sys.executable}
            import os
            import sys
            from pathlib import Path

            Path(os.environ["CURL_ARGS_PATH"]).write_text(
                "\\n".join(sys.argv[1:]),
                encoding="utf-8",
            )

            exit_code = os.environ.get("CURL_EXIT_CODE")
            if exit_code:
                sys.exit(int(exit_code))

            print(os.environ["CURL_RESPONSE"])
            """,
        )
        write_executable(
            tmp_path / "jq",
            f"""\
            #!{sys.executable}
            import json
            import sys

            try:
                payload = json.load(sys.stdin)
            except json.JSONDecodeError as exc:
                print(f"jq: parse error: {{exc}}", file=sys.stderr)
                sys.exit(4)

            query = sys.argv[-1]
            if query == ".triggered // false":
                value = payload.get("triggered", False)
                print(str(value).lower() if isinstance(value, bool) else value)
            elif query == ".messages[]?":
                for message in payload.get("messages", []) or []:
                    print(message)
            else:
                print(f"unsupported jq query: {{query}}", file=sys.stderr)
                sys.exit(3)
            """,
        )

        env = os.environ.copy()
        env.update(
            {
                "CHECK_RATES_ENDPOINT_URL": endpoint,
                "CURL_ARGS_PATH": str(curl_args_path),
                "CURL_RESPONSE": response,
                "PATH": f"{tmp}{os.pathsep}{env['PATH']}",
            }
        )
        if token is not None:
            env["SUPABASE_ANON_KEY"] = token
        else:
            env.pop("SUPABASE_ANON_KEY", None)
        if curl_exit_code is not None:
            env["CURL_EXIT_CODE"] = str(curl_exit_code)

        result = subprocess.run(
            ["bash", str(script_path)],
            env=env,
            text=True,
            capture_output=True,
            check=False,
        )
        curl_args = (
            curl_args_path.read_text(encoding="utf-8")
            if curl_args_path.exists()
            else ""
        )

    return result, curl_args


def write_executable(path, content):
    path.write_text(textwrap.dedent(content), encoding="utf-8")
    path.chmod(0o755)


if __name__ == "__main__":
    unittest.main()
