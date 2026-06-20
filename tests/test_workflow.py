import os
import re
import stat
import subprocess
import tempfile
import textwrap
import unittest
from pathlib import Path


WORKFLOW_PATH = Path(__file__).resolve().parents[1] / ".github" / "workflows" / "test-endpoint.yml"
DEFAULT_ENDPOINT = "https://xxwjzvlfotkkzntkicpk.supabase.co/functions/v1/check-alerts"


class WorkflowTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.workflow = WORKFLOW_PATH.read_text(encoding="utf-8")
        cls.script = cls._extract_run_script(cls.workflow)

    @staticmethod
    def _extract_run_script(workflow):
        lines = workflow.splitlines()
        for index, line in enumerate(lines):
            if line.strip() == "run: |":
                indent = len(line) - len(line.lstrip()) + 2
                script_lines = []
                for script_line in lines[index + 1 :]:
                    if script_line.strip() and len(script_line) - len(script_line.lstrip()) < indent:
                        break
                    script_lines.append(script_line[indent:])
                return "\n".join(script_lines) + "\n"

        raise AssertionError("Workflow run script not found")

    def test_workflow_runs_on_hourly_schedule_and_manual_dispatch(self):
        self.assertIn("workflow_dispatch:", self.workflow)
        self.assertRegex(self.workflow, r"schedule:\n\s+- cron: [\"']0 \* \* \* \*[\"']")

    def test_workflow_separates_endpoint_from_auth_secret(self):
        self.assertIn("SUPABASE_ANON_KEY: ${{ secrets.SUPABASE_ANON_KEY }}", self.workflow)
        self.assertIn("CHECK_RATES_ENDPOINT_URL: ${{ vars.CHECK_RATES_ENDPOINT_URL }}", self.workflow)
        self.assertIn(DEFAULT_ENDPOINT, self.workflow)
        self.assertIn('${SUPABASE_ANON_KEY:-}', self.workflow)
        self.assertNotIn("${{ secrets.CHECK_RATES_API_TOKEN }}", self.workflow)

    def test_default_endpoint_reports_triggered_messages(self):
        result = self._run_script(
            curl_response='{"triggered": true, "messages": ["IPCA+ 2035 atingiu a taxa alvo"]}',
            extra_env={"SUPABASE_ANON_KEY": "anon-key"},
        )

        self.assertEqual(0, result.returncode, result.stderr)
        self.assertIn(f"URL={DEFAULT_ENDPOINT}", result.stderr)
        self.assertIn("AUTH=Authorization: Bearer anon-key", result.stderr)
        self.assertIn("ALERTA DISPARADO! Mensagens:", result.stdout)
        self.assertIn("IPCA+ 2035 atingiu a taxa alvo", result.stdout)

    def test_custom_endpoint_can_be_configured_without_changing_auth(self):
        result = self._run_script(
            curl_response='{"triggered": false, "messages": []}',
            extra_env={
                "SUPABASE_ANON_KEY": "anon-key",
                "CHECK_RATES_ENDPOINT_URL": "https://example.test/functions/v1/check-alerts",
            },
        )

        self.assertEqual(0, result.returncode, result.stderr)
        self.assertIn("URL=https://example.test/functions/v1/check-alerts", result.stderr)
        self.assertIn("AUTH=Authorization: Bearer anon-key", result.stderr)
        self.assertIn("Nenhum alerta disparado.", result.stdout)

    def test_missing_secret_fails_before_calling_endpoint(self):
        result = self._run_script(curl_response='{"triggered": false, "messages": []}')

        self.assertNotEqual(0, result.returncode)
        self.assertIn("SUPABASE_ANON_KEY secret is required.", result.stderr)
        self.assertNotIn("URL=", result.stderr)

    def test_curl_failure_fails_workflow(self):
        result = self._run_script(
            curl_response='{"triggered": false, "messages": []}',
            extra_env={"SUPABASE_ANON_KEY": "anon-key", "CURL_EXIT": "22"},
        )

        self.assertEqual(22, result.returncode)

    def test_invalid_json_fails_workflow(self):
        result = self._run_script(
            curl_response="not json",
            extra_env={"SUPABASE_ANON_KEY": "anon-key"},
        )

        self.assertNotEqual(0, result.returncode)
        self.assertIn("parse error", result.stderr)

    def _run_script(self, curl_response, extra_env=None):
        with tempfile.TemporaryDirectory() as temp_dir:
            bin_dir = Path(temp_dir) / "bin"
            bin_dir.mkdir()
            self._write_curl_stub(bin_dir / "curl", curl_response)

            env = os.environ.copy()
            env.update(extra_env or {})
            env.setdefault("CHECK_RATES_ENDPOINT_URL", "")
            env["PATH"] = f"{bin_dir}:{env['PATH']}"

            return subprocess.run(
                ["bash", "-c", self.script],
                check=False,
                env=env,
                text=True,
                capture_output=True,
            )

    @staticmethod
    def _write_curl_stub(path, response):
        script = textwrap.dedent(
            f"""\
            #!/usr/bin/env bash
            set -euo pipefail

            auth_header=""
            url=""
            while [ "$#" -gt 0 ]; do
              case "$1" in
                -H)
                  shift
                  if [[ "$1" == Authorization:* ]]; then
                    auth_header="$1"
                  fi
                  ;;
                http://*|https://*)
                  url="$1"
                  ;;
              esac
              shift || true
            done

            echo "URL=${{url}}" >&2
            echo "AUTH=${{auth_header}}" >&2

            exit_code="${{CURL_EXIT:-0}}"
            if [ "$exit_code" -ne 0 ]; then
              exit "$exit_code"
            fi

            printf '%s\\n' {response!r}
            """
        )
        path.write_text(script, encoding="utf-8")
        path.chmod(path.stat().st_mode | stat.S_IXUSR)


if __name__ == "__main__":
    unittest.main()
