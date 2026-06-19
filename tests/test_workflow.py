import json
import os
import subprocess
import tempfile
import textwrap
import unittest
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[1]
WORKFLOW_PATH = REPO_ROOT / ".github" / "workflows" / "test-endpoint.yml"
DEFAULT_ENDPOINT = "https://xxwjzvlfotkkzntkicpk.supabase.co/functions/v1/check-alerts"


def workflow_text():
    return WORKFLOW_PATH.read_text(encoding="utf-8")


def extract_run_script():
    lines = workflow_text().splitlines()
    for index, line in enumerate(lines):
        if line == "        run: |":
            script_lines = []
            for candidate in lines[index + 1:]:
                if candidate.startswith("          "):
                    script_lines.append(candidate[10:])
                elif candidate == "":
                    script_lines.append("")
                else:
                    break
            return "\n".join(script_lines) + "\n"
    raise AssertionError("workflow run script not found")


class WorkflowRegressionTests(unittest.TestCase):
    def test_workflow_runs_hourly_and_manually(self):
        text = workflow_text()

        self.assertIn("schedule:", text)
        self.assertIn('cron: "0 * * * *"', text)
        self.assertIn("workflow_dispatch:", text)

    def test_endpoint_url_is_not_read_from_token_secret(self):
        text = workflow_text()

        self.assertIn("CHECK_RATES_ENDPOINT_URL:", text)
        self.assertIn("vars.CHECK_RATES_ENDPOINT_URL", text)
        self.assertIn(DEFAULT_ENDPOINT, text)
        self.assertIn("SUPABASE_ANON_KEY:", text)
        self.assertNotIn("CHECK_RATES_API_TOKEN", text)

    def test_script_posts_to_configured_endpoint_with_supabase_auth(self):
        result, curl_args = run_workflow_script(
            endpoint="https://example.test/functions/v1/check-alerts",
            token="anon-token",
            response={"triggered": True, "messages": ["IPCA target hit"]},
        )

        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertIn("ALERTA DISPARADO", result.stdout)
        self.assertIn("IPCA target hit", result.stdout)
        self.assertIn("https://example.test/functions/v1/check-alerts", curl_args)
        self.assert_has_adjacent_args(curl_args, "-H", "Authorization: Bearer anon-token")
        self.assert_has_adjacent_args(curl_args, "-d", "{}")

    def test_script_allows_no_alert_response(self):
        result, _ = run_workflow_script(
            endpoint=DEFAULT_ENDPOINT,
            token="anon-token",
            response={"triggered": False, "messages": []},
        )

        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertIn("Nenhum alerta disparado.", result.stdout)

    def test_script_fails_before_curl_when_secret_is_missing(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            install_fake_tools(tmp_path)
            capture_path = tmp_path / "curl-args.json"
            env = script_env(
                tmp_path=tmp_path,
                endpoint=DEFAULT_ENDPOINT,
                token="",
                capture_path=capture_path,
            )

            result = subprocess.run(
                ["bash", "-c", extract_run_script()],
                cwd=REPO_ROOT,
                env=env,
                text=True,
                capture_output=True,
                check=False,
            )

            self.assertNotEqual(result.returncode, 0)
            self.assertIn("SUPABASE_ANON_KEY secret is required", result.stdout)
            self.assertFalse(capture_path.exists(), "curl should not run without auth")

    def test_script_fails_on_http_or_invalid_json_errors(self):
        curl_failure, _ = run_workflow_script(
            endpoint=DEFAULT_ENDPOINT,
            token="anon-token",
            response={"triggered": False},
            curl_exit=22,
        )
        invalid_json, _ = run_workflow_script(
            endpoint=DEFAULT_ENDPOINT,
            token="anon-token",
            raw_response="{not json",
        )

        self.assertNotEqual(curl_failure.returncode, 0)
        self.assertNotEqual(invalid_json.returncode, 0)

    def assert_has_adjacent_args(self, args, first, second):
        pairs = zip(args, args[1:])
        self.assertIn((first, second), pairs)


def run_workflow_script(
    *,
    endpoint,
    token,
    response=None,
    raw_response=None,
    curl_exit=0,
):
    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        install_fake_tools(tmp_path)
        capture_path = tmp_path / "curl-args.json"
        env = script_env(
            tmp_path=tmp_path,
            endpoint=endpoint,
            token=token,
            capture_path=capture_path,
        )
        env["FAKE_CURL_EXIT"] = str(curl_exit)
        if raw_response is not None:
            env["FAKE_CURL_RESPONSE"] = raw_response
        else:
            env["FAKE_CURL_RESPONSE"] = json.dumps(response or {"triggered": False})

        result = subprocess.run(
            ["bash", "-c", extract_run_script()],
            cwd=REPO_ROOT,
            env=env,
            text=True,
            capture_output=True,
            check=False,
        )

        curl_args = []
        if capture_path.exists():
            curl_args = json.loads(capture_path.read_text(encoding="utf-8"))
        return result, curl_args


def script_env(*, tmp_path, endpoint, token, capture_path):
    env = os.environ.copy()
    env.update(
        {
            "PATH": f"{tmp_path}{os.pathsep}{env['PATH']}",
            "CHECK_RATES_ENDPOINT_URL": endpoint,
            "SUPABASE_ANON_KEY": token,
            "FAKE_CURL_CAPTURE": str(capture_path),
        }
    )
    return env


def install_fake_tools(tmp_path):
    write_executable(
        tmp_path / "curl",
        """
        import json
        import os
        import sys
        from pathlib import Path

        capture_path = os.environ.get("FAKE_CURL_CAPTURE")
        if capture_path:
            Path(capture_path).write_text(json.dumps(sys.argv[1:]), encoding="utf-8")

        exit_code = int(os.environ.get("FAKE_CURL_EXIT", "0"))
        if exit_code:
            print("curl failed", file=sys.stderr)
            sys.exit(exit_code)

        print(os.environ.get("FAKE_CURL_RESPONSE", '{"triggered": false}'))
        """,
    )
    write_executable(
        tmp_path / "jq",
        """
        import json
        import sys

        filter_arg = sys.argv[-1] if len(sys.argv) > 1 else ""
        try:
            data = json.loads(sys.stdin.read())
        except json.JSONDecodeError as exc:
            print(f"jq: invalid json: {exc}", file=sys.stderr)
            sys.exit(4)

        if filter_arg == ".triggered // false":
            value = data.get("triggered", False)
            if isinstance(value, bool):
                print("true" if value else "false")
            else:
                print(value)
        elif filter_arg == ".messages[]?":
            for message in data.get("messages") or []:
                print(message)
        else:
            print(f"unsupported jq filter: {filter_arg}", file=sys.stderr)
            sys.exit(3)
        """,
    )


def write_executable(path, source):
    path.write_text(
        "#!/usr/bin/env python3\n" + textwrap.dedent(source).lstrip(),
        encoding="utf-8",
    )
    path.chmod(0o755)


if __name__ == "__main__":
    unittest.main()
