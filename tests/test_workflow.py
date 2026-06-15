import os
import shutil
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


def workflow_run_script():
    lines = workflow_text().splitlines()
    for index, line in enumerate(lines):
        if line == "        run: |":
            script = []
            for script_line in lines[index + 1 :]:
                if script_line.startswith("          "):
                    script.append(script_line[10:])
                elif script_line:
                    break
                else:
                    script.append("")
            return "\n".join(script)
    raise AssertionError("workflow run block not found")


class WorkflowTest(unittest.TestCase):
    def test_workflow_has_hourly_schedule_and_manual_dispatch(self):
        text = workflow_text()

        self.assertIn("  schedule:", text)
        self.assertIn('    - cron: "0 * * * *"', text)
        self.assertIn("  workflow_dispatch:", text)

    def test_workflow_uses_endpoint_variable_and_supabase_secret(self):
        text = workflow_text()

        self.assertIn("SUPABASE_ANON_KEY: ${{ secrets.SUPABASE_ANON_KEY }}", text)
        self.assertIn("CHECK_RATES_ENDPOINT_URL:", text)
        self.assertIn(DEFAULT_ENDPOINT, text)
        self.assertNotIn("CHECK_RATES_API_TOKEN", text)
        self.assertIn(
            'curl --fail-with-body --show-error --silent -X POST "$CHECK_RATES_ENDPOINT_URL"',
            text,
        )

    def run_workflow_script(
        self,
        *,
        response='{"triggered":false}',
        endpoint=DEFAULT_ENDPOINT,
        token="test-anon-key",
        curl_fails=False,
    ):
        if shutil.which("jq") is None:
            self.skipTest("jq is required to execute the workflow shell")

        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            fake_curl = tmp_path / "curl"
            fake_curl.write_text(
                textwrap.dedent(
                    """\
                    #!/usr/bin/env bash
                    set -euo pipefail
                    printf '%s\n' "$@" > "$TMPDIR/curl-args"
                    if [ "${FAKE_CURL_FAILS:-}" = "1" ]; then
                      echo "curl failed" >&2
                      exit 22
                    fi
                    printf '%s' "$FAKE_CURL_RESPONSE"
                    """
                ),
                encoding="utf-8",
            )
            fake_curl.chmod(0o755)

            env = os.environ.copy()
            env.update(
                {
                    "CHECK_RATES_ENDPOINT_URL": endpoint,
                    "FAKE_CURL_RESPONSE": response,
                    "PATH": f"{tmp}{os.pathsep}{env['PATH']}",
                    "TMPDIR": tmp,
                }
            )
            if token is not None:
                env["SUPABASE_ANON_KEY"] = token
            else:
                env.pop("SUPABASE_ANON_KEY", None)
            if curl_fails:
                env["FAKE_CURL_FAILS"] = "1"

            result = subprocess.run(
                ["bash", "-c", workflow_run_script()],
                cwd=tmp,
                env=env,
                text=True,
                capture_output=True,
                check=False,
            )
            curl_args = tmp_path / "curl-args"
            return result, curl_args.read_text(encoding="utf-8") if curl_args.exists() else ""

    def test_default_endpoint_no_alert_path_calls_supabase(self):
        result, curl_args = self.run_workflow_script()

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(DEFAULT_ENDPOINT, curl_args)
        self.assertIn("Authorization: Bearer test-anon-key", curl_args)
        self.assertIn("Nenhum alerta disparado.", result.stdout)

    def test_custom_endpoint_alert_path_prints_messages(self):
        result, curl_args = self.run_workflow_script(
            response='{"triggered":true,"messages":["IPCA 2035 above target"]}',
            endpoint="https://example.test/functions/v1/check-alerts",
        )

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("https://example.test/functions/v1/check-alerts", curl_args)
        self.assertIn("ALERTA DISPARADO! Mensagens:", result.stdout)
        self.assertIn("IPCA 2035 above target", result.stdout)

    def test_missing_supabase_secret_fails_before_curl(self):
        result, curl_args = self.run_workflow_script(token=None)

        self.assertNotEqual(result.returncode, 0)
        self.assertEqual("", curl_args)
        self.assertIn("SUPABASE_ANON_KEY secret is not configured.", result.stderr)

    def test_curl_failure_fails_workflow(self):
        result, _ = self.run_workflow_script(curl_fails=True)

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("curl failed", result.stderr)

    def test_invalid_json_fails_workflow(self):
        result, _ = self.run_workflow_script(response="not json")

        self.assertNotEqual(result.returncode, 0)
        self.assertIn("parse error", result.stderr)


if __name__ == "__main__":
    unittest.main()
