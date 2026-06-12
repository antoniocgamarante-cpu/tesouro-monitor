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


def write_executable(path, contents):
    path.write_text(textwrap.dedent(contents))
    path.chmod(path.stat().st_mode | stat.S_IXUSR)


class WorkflowTest(unittest.TestCase):
    def test_workflow_runs_on_hourly_schedule_and_manual_dispatch(self):
        self.assertRegex(WORKFLOW, r'(?m)^  schedule:\n    - cron: "0 \* \* \* \*"$')
        self.assertRegex(WORKFLOW, r"(?m)^  workflow_dispatch:$")

    def test_workflow_uses_endpoint_url_not_api_token_as_curl_url(self):
        self.assertIn("CHECK_RATES_ENDPOINT_URL: ${{ vars.CHECK_RATES_ENDPOINT_URL }}", WORKFLOW)
        self.assertIn(f"CHECK_RATES_ENDPOINT_URL:-{DEFAULT_ENDPOINT}", WORKFLOW)
        self.assertIn('curl -fsS -X POST "$ENDPOINT_URL"', WORKFLOW)
        self.assertNotIn("${{ secrets.CHECK_RATES_API_TOKEN }}", WORKFLOW)

    def test_workflow_fails_fast_for_missing_secret_http_errors_and_bad_json(self):
        self.assertIn("set -euo pipefail", WORKFLOW)
        self.assertIn("SUPABASE_ANON_KEY secret is required.", WORKFLOW)
        self.assertIn("curl -fsS", WORKFLOW)
        self.assertIn("jq -r '.triggered // false'", WORKFLOW)

    def test_run_script_calls_default_endpoint_with_supabase_auth(self):
        script = extract_run_script()

        with tempfile.TemporaryDirectory() as temp_dir:
            temp_path = Path(temp_dir)
            calls_path = temp_path / "curl.calls"
            write_executable(
                temp_path / "curl",
                f"""\
                #!/bin/sh
                printf '%s\\n' "$@" > "{calls_path}"
                printf '%s\\n' '{{"triggered":true,"messages":["ok"]}}'
                """,
            )
            write_executable(
                temp_path / "jq",
                """\
                #!/bin/sh
                input=$(cat)
                case "$*" in
                  *".triggered // false"*) printf '%s\n' true ;;
                  *".messages[]?"*) printf '%s\n' ok ;;
                  *) printf 'unexpected jq query: %s\n' "$*" >&2; exit 2 ;;
                esac
                """,
            )

            env = {
                **os.environ,
                "PATH": f"{temp_path}{os.pathsep}{os.environ['PATH']}",
                "SUPABASE_ANON_KEY": "anon-secret",
                "CHECK_RATES_ENDPOINT_URL": "",
            }

            result = subprocess.run(
                ["bash", "-c", script],
                env=env,
                text=True,
                capture_output=True,
                check=False,
            )

            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("ALERTA DISPARADO!", result.stdout)
            curl_args = calls_path.read_text()
            self.assertIn(DEFAULT_ENDPOINT, curl_args)
            self.assertIn("Authorization: Bearer anon-secret", curl_args)

    def test_run_script_uses_custom_endpoint_when_no_alert_is_triggered(self):
        script = extract_run_script()

        with tempfile.TemporaryDirectory() as temp_dir:
            temp_path = Path(temp_dir)
            calls_path = temp_path / "curl.calls"
            write_executable(
                temp_path / "curl",
                f"""\
                #!/bin/sh
                printf '%s\\n' "$@" > "{calls_path}"
                printf '%s\\n' '{{"triggered":false,"messages":["ignored"]}}'
                """,
            )
            write_executable(
                temp_path / "jq",
                """\
                #!/bin/sh
                input=$(cat)
                case "$*" in
                  *".triggered // false"*) printf '%s\n' false ;;
                  *".messages[]?"*) printf '%s\n' ignored ;;
                  *) printf 'unexpected jq query: %s\n' "$*" >&2; exit 2 ;;
                esac
                """,
            )

            env = {
                **os.environ,
                "PATH": f"{temp_path}{os.pathsep}{os.environ['PATH']}",
                "SUPABASE_ANON_KEY": "anon-secret",
                "CHECK_RATES_ENDPOINT_URL": "https://example.test/functions/v1/check-alerts",
            }

            result = subprocess.run(
                ["bash", "-c", script],
                env=env,
                text=True,
                capture_output=True,
                check=False,
            )

            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("Nenhum alerta disparado.", result.stdout)
            self.assertNotIn("ALERTA DISPARADO!", result.stdout)
            curl_args = calls_path.read_text()
            self.assertIn("https://example.test/functions/v1/check-alerts", curl_args)
            self.assertNotIn(DEFAULT_ENDPOINT, curl_args)

    def test_run_script_fails_before_curl_when_supabase_secret_is_missing(self):
        script = extract_run_script()

        with tempfile.TemporaryDirectory() as temp_dir:
            temp_path = Path(temp_dir)
            write_executable(
                temp_path / "curl",
                """\
                #!/bin/sh
                echo curl should not run >&2
                exit 99
                """,
            )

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
        script = extract_run_script()

        with tempfile.TemporaryDirectory() as temp_dir:
            temp_path = Path(temp_dir)
            write_executable(
                temp_path / "curl",
                """\
                #!/bin/sh
                echo request failed >&2
                exit 22
                """,
            )
            write_executable(
                temp_path / "jq",
                """\
                #!/bin/sh
                echo jq should not run >&2
                exit 99
                """,
            )

            env = {
                **os.environ,
                "PATH": f"{temp_path}{os.pathsep}{os.environ['PATH']}",
                "SUPABASE_ANON_KEY": "anon-secret",
                "CHECK_RATES_ENDPOINT_URL": "",
            }

            result = subprocess.run(
                ["bash", "-c", script],
                env=env,
                text=True,
                capture_output=True,
                check=False,
            )

            self.assertEqual(result.returncode, 22)
            self.assertIn("request failed", result.stderr)
            self.assertNotIn("jq should not run", result.stderr)

    def test_run_script_fails_on_bad_json(self):
        script = extract_run_script()

        with tempfile.TemporaryDirectory() as temp_dir:
            temp_path = Path(temp_dir)
            write_executable(
                temp_path / "curl",
                """\
                #!/bin/sh
                printf '%s\\n' 'not json'
                """,
            )
            write_executable(
                temp_path / "jq",
                """\
                #!/bin/sh
                input=$(cat)
                echo parse error >&2
                exit 4
                """,
            )

            env = {
                **os.environ,
                "PATH": f"{temp_path}{os.pathsep}{os.environ['PATH']}",
                "SUPABASE_ANON_KEY": "anon-secret",
                "CHECK_RATES_ENDPOINT_URL": "",
            }

            result = subprocess.run(
                ["bash", "-c", script],
                env=env,
                text=True,
                capture_output=True,
                check=False,
            )

            self.assertEqual(result.returncode, 4)
            self.assertIn("Resposta completa:", result.stdout)
            self.assertIn("parse error", result.stderr)


if __name__ == "__main__":
    unittest.main()
