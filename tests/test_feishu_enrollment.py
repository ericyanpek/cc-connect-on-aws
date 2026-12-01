"""Exercise the operator prompt with a pseudo-terminal and a fake AWS CLI."""
import errno
import os
from pathlib import Path
import pty
import select
import subprocess
import tempfile
import termios
import time
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/set-feishu-secret.sh"
TEST_ACCOUNT = "123456789012"
TEST_SECRET_NAME = "fixture-AAAAAA"
ARN = f"arn:aws:secretsmanager:us-east-1:{TEST_ACCOUNT}:secret:{TEST_SECRET_NAME}"
FAKE_AWS = """#!/bin/bash
set -eu
if [[ "$*" == 'configure get cli_history' ]]; then
  printf '%s\\n' "$FIXTURE_CLI_HISTORY"
  exit 0
fi
[[ "$*" == "secretsmanager put-secret-value --region us-east-1 --secret-id $FIXTURE_ARN --secret-string file:///dev/stdin --query VersionId --output text --no-cli-pager" ]]
[[ -z ${cc_secret_input+x} && $AWS_CLI_AUTO_PROMPT == off ]]
[[ $(</dev/stdin) == fixture-no-echo ]]
echo fixture-version-written
"""


class FeishuEnrollmentTests(unittest.TestCase):
    def invoke(self, history, value=None):
        with tempfile.TemporaryDirectory() as name:
            stub = Path(name) / "aws"
            stub.write_text(FAKE_AWS)
            stub.chmod(0o755)
            console, terminal = pty.openpty()
            try:
                with subprocess.Popen(
                    ["/bin/bash", "-x", str(SCRIPT), "us-east-1", ARN],
                    stdin=terminal, stdout=terminal, stderr=terminal,
                    env={"PATH": f"{name}:{os.defpath}", "HOME": name,
                         "FIXTURE_ARN": ARN, "FIXTURE_CLI_HISTORY": history,
                         "cc_secret_input": "fixture-must-not-be-exported"},
                ) as child:
                    os.close(terminal)
                    terminal = None
                    captured = bytearray()
                    until = time.monotonic() + 5
                    try:
                        while time.monotonic() < until:
                            if (value is not None and b"(hidden)" in captured
                                    and not termios.tcgetattr(console)[3] & termios.ECHO):
                                os.write(console, value + b"\n")
                                value = None
                            if not select.select([console], [], [], 0.02)[0]:
                                continue
                            try:
                                fragment = os.read(console, 4096)
                            except OSError as error:
                                if error.errno != errno.EIO:
                                    raise
                                break
                            if not fragment:
                                break
                            captured.extend(fragment)
                        return child.wait(timeout=1), bytes(captured)
                    finally:
                        if child.poll() is None:
                            child.kill()
            finally:
                os.close(console)
                if terminal is not None:
                    os.close(terminal)

    def test_put_uses_hidden_input_and_only_a_private_stdin_pipe(self):
        status, output = self.invoke("disabled", b"fixture-no-echo")
        self.assertEqual(status, 0, output)
        self.assertIn(b"fixture-version-written", output)
        self.assertNotIn(b"fixture-no-echo", output)

    def test_refuses_if_cli_history_is_enabled(self):
        status, output = self.invoke("enabled")
        self.assertEqual(status, 2, output)
        self.assertIn(b"AWS CLI history is enabled", output)
        self.assertNotIn(b"(hidden)", output)
