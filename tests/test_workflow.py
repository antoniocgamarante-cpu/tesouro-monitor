import os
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
            content_indent = run_indent + 2
            script = []

            for block_line in lines[index + 1 :]:
                if not block_line.strip():
                    script.append("")
                    continue

                indent = len(block_line) - len(block_line.lstrip())
                if indent <= run_indent:
                    break

                prefix = " " * content_indent
                if block_line.startswith(prefix):
                    script.append(block_line[content_indent:])
                else:
                    script.append(block_line.lstrip())

            return "\n".join(script)

    raise AssertionError("workflow run script not found")


class WorkflowTests(unittest.TestCase):
    def test_workflow_runs_hourly_and_keeps_manual_dispatch(self):
        text = workflow_text()

        self.assertIn("schedule:", text)
        self.assertIn('cron: "0 * * * *"', text)
        self.assertIn("workflow_dispatch:", text)

    def test_workflow_uses_supabase_secret_as_auth_not_url_token(self):
        text = workflow_text()

        self.assertNotIn("CHECK_RATES_API_TOKEN", text)
        self.assertIn("SUPABASE_ANON_KEY", text)
        self.assertIn("Authorization: Bearer ${SUPABASE_ANON_KEY}", text)
        self.assertIn(DEFAULT_ENDPOINT, text)

    def test_shell_uses_default_endpoint_and_reports_no_alert(self):
        result, curl_args = run_workflow_script(
            {"SUPABASE_ANON_KEY": "test-secret"},
            curl_response='{"triggered": false}',
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Nenhum alerta disparado.", result.stdout)
        self.assertIn(DEFAULT_ENDPOINT, curl_args)
        self.assertIn("Authorization: Bearer test-secret", curl_args)

    def test_shell_honors_custom_endpoint_and_prints_messages(self):
        custom_endpoint = "https://example.invalid/check-alerts"
        result, curl_args = run_workflow_script(
            {
                "SUPABASE_ANON_KEY": "test-secret",
                "CHECK_RATES_ENDPOINT_URL": custom_endpoint,
            },
            curl_response='{"triggered": true, "messages": ["IPCA 2040 alert"]}',
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(custom_endpoint, curl_args)
        self.assertNotIn(DEFAULT_ENDPOINT, curl_args)
        self.assertIn("ALERTA DISPARADO!", result.stdout)
        self.assertIn("IPCA 2040 alert", result.stdout)

    def test_shell_fails_without_required_secret_before_curl(self):
        result, curl_args = run_workflow_script({}, curl_response='{"triggered": false}')

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("SUPABASE_ANON_KEY secret is required.", result.stderr)
        self.assertEqual("", curl_args)

    def test_shell_fails_on_curl_error(self):
        result, _ = run_workflow_script(
            {"SUPABASE_ANON_KEY": "test-secret"},
            curl_response='{"triggered": false}',
            curl_fail=True,
        )

        self.assertNotEqual(result.returncode, 0)

    def test_shell_fails_on_malformed_json(self):
        result, _ = run_workflow_script(
            {"SUPABASE_ANON_KEY": "test-secret"},
            curl_response="{not-json",
        )

        self.assertNotEqual(result.returncode, 0)


def run_workflow_script(extra_env, *, curl_response, curl_fail=False):
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        fake_bin = tmp_path / "bin"
        fake_bin.mkdir()
        curl_args_file = tmp_path / "curl_args"

        write_executable(
            fake_bin / "curl",
            f"""\
            #!/usr/bin/env bash
            printf '%s\\n' "$@" > "$CURL_ARGS_FILE"
            if [ "${{CURL_FAIL:-0}}" = "1" ]; then
              exit 22
            fi
            printf '%s\\n' "$CURL_RESPONSE"
            """,
        )
        write_executable(
            fake_bin / "jq",
            """\
            #!/usr/bin/env python3
            import json
            import sys

            query = sys.argv[-1]
            payload = json.load(sys.stdin)

            if query == ".triggered // false":
                value = payload.get("triggered", False)
                if isinstance(value, bool):
                    print(str(value).lower())
                else:
                    print(value)
            elif query == ".messages[]?":
                for message in payload.get("messages") or []:
                    print(message)
            else:
                raise SystemExit(f"unsupported jq query: {query}")
            """,
        )

        env = os.environ.copy()
        env.update(
            {
                "CURL_ARGS_FILE": str(curl_args_file),
                "CURL_FAIL": "1" if curl_fail else "0",
                "CURL_RESPONSE": curl_response,
                "PATH": f"{fake_bin}{os.pathsep}{env['PATH']}",
            }
        )
        env.pop("SUPABASE_ANON_KEY", None)
        env.pop("CHECK_RATES_ENDPOINT_URL", None)
        env.update(extra_env)

        result = subprocess.run(
            ["bash", "-c", extract_run_script()],
            cwd=tmp,
            env=env,
            text=True,
            capture_output=True,
            check=False,
        )
        curl_args = curl_args_file.read_text(encoding="utf-8") if curl_args_file.exists() else ""

        return result, curl_args


def write_executable(path, content):
    path.write_text(textwrap.dedent(content), encoding="utf-8")
    path.chmod(0o755)


if __name__ == "__main__":
    unittest.main()
