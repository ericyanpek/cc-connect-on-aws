"""Run with fabricated values only; never contact AWS or Feishu (including in the AMI bake)."""
import json
from pathlib import Path
import runpy
import subprocess
from tempfile import TemporaryDirectory
import tomllib
import unittest
from unittest.mock import Mock

HERE = Path(__file__).resolve().parent
EXAMPLES = HERE.parent / "examples"
PREFLIGHT = runpy.run_path(str(HERE / "cc-connect-preflight.py"))
ERROR = PREFLIGHT["PreflightError"]
PREFIX = "arn:aws:secretsmanager:us-west-2:123456789012:secret:"
SITE = {"CC_FEISHU_ARN_PREFIX": PREFIX, "AWS_REGION": "us-east-1"}
for bot, name in (("CLAUDE", "claude"), ("CODEX", "codex")):
    SITE.update({f"CC_FEISHU_{bot}_{field}": val for field, val in {
        "APP_ID": f"cli_fixture_{name}", "OPEN_ID": f"ou_fixture_{name}",
        "SECRET_ARN": f"{PREFIX}fixture/{name}-a1B2c3",
    }.items()})
VALUES = {"CLAUDE": r'fixture"with\quotes', "CODEX": "fixture+codex="}


class FeishuPreflightTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name)
        self.root = home / "state"
        self.base = self.root / "config.toml"
        self.codex = self.root / "agents/codex/config.toml"
        self.runtime = home / "run/config.toml"
        self.codex.parent.mkdir(parents=True)
        self.runtime.parent.mkdir()
        self.source = (EXAMPLES / "cc-connect.example.toml").read_text().replace(
            "/var/lib/cc-connect/.cc-connect", str(self.root))
        self.base.write_text(self.source)
        self.codex.write_bytes((EXAMPLES / "codex.example.toml").read_bytes())

    def test_atomic_render_is_private_and_leaves_the_persistent_template_unmodified(self):
        site = {**SITE, "CC_FEISHU_CODEX_CHAT_ID": "oc_fixture_codex"}
        fetch = Mock(side_effect=lambda ref, bot: VALUES[bot])
        PREFLIGHT["prepare"](self.root, self.runtime, site, fetch)
        for (ref, bot), _ in fetch.call_args_list:
            self.assertEqual(ref, "{{resolve:secretsmanager:" +
                             SITE[f"CC_FEISHU_{bot}_SECRET_ARN"] + ":SecretString::AWSCURRENT}}")
        self.assertEqual(fetch.call_count, 2)
        self.assertEqual(self.runtime.stat().st_mode & 0o777, 0o600)
        self.assertEqual(self.runtime.read_text().count("REPLACE_"), self.source.count("REPLACE_*"))
        self.assertEqual(self.base.read_text(), self.source)
        rendered = tomllib.loads(self.runtime.read_text())
        claude, codex = [p["platforms"][0]["options"] for p in rendered["projects"]]
        for bot, opts in (("CLAUDE", claude), ("CODEX", codex)):
            self.assertEqual(opts["app_id"], SITE[f"CC_FEISHU_{bot}_APP_ID"])
            self.assertEqual(opts["allow_from"], SITE[f"CC_FEISHU_{bot}_OPEN_ID"])
            self.assertEqual(opts["app_secret"], VALUES[bot])
        self.assertEqual(claude["allow_chat"], "deny-all-groups")
        self.assertIs(claude["enable_feishu_card"], False)
        self.assertEqual(codex["allow_chat"], "oc_fixture_codex")
        self.assertIs(codex["enable_feishu_card"], True)

    def test_restart_reads_new_values_and_removes_stale_config_on_secret_error(self):
        prepare = PREFLIGHT["prepare"]
        for new in ("fixture-version-one", "fixture-version-two"):
            prepare(self.root, self.runtime, SITE, lambda *_: new)
            self.assertEqual(self.runtime.read_text().count(new), 2)
        fetch = Mock(side_effect=["fixture-partial", ERROR("missing stage")])
        with self.assertRaisesRegex(ERROR, "missing stage"):
            prepare(self.root, self.runtime, SITE, fetch)
        self.assertFalse(self.runtime.exists())
        self.assertEqual(list(self.runtime.parent.iterdir()), [])
        self.assertEqual(self.base.read_text(), self.source)

    def test_bad_inputs_fail_before_any_aws_calls(self):
        for name, update in (
            ("wrong-region", {"CC_FEISHU_CODEX_SECRET_ARN": SITE["CC_FEISHU_CODEX_SECRET_ARN"]
                              .replace("us-west-2", "us-east-1")}),
            ("wrong-account", {"CC_FEISHU_CLAUDE_SECRET_ARN": SITE["CC_FEISHU_CLAUDE_SECRET_ARN"]
                               .replace("123456789012", "999999999999")}),
            ("duplicate-arn", {"CC_FEISHU_CODEX_SECRET_ARN": SITE["CC_FEISHU_CLAUDE_SECRET_ARN"]}),
            ("shared-app", {"CC_FEISHU_CODEX_APP_ID": SITE["CC_FEISHU_CLAUDE_APP_ID"]}),
            ("shared-user-id", {"CC_FEISHU_CODEX_OPEN_ID": SITE["CC_FEISHU_CLAUDE_OPEN_ID"]}),
            ("wildcard", {"CC_FEISHU_CLAUDE_OPEN_ID": "*"}),
            ("unscoped-chat", {"CC_FEISHU_CLAUDE_CHAT_ID": "*"}),
        ):
            with self.subTest(name=name):
                fetch = Mock()
                with self.assertRaises(ERROR):
                    PREFLIGHT["prepare"](self.root, self.runtime, {**SITE, **update}, fetch)
                fetch.assert_not_called()
                self.assertFalse(self.runtime.exists())
        for edited in (
            self.source.replace("REPLACE_CLAUDE_APP_SECRET", "old-hardcoded-value"),
            self.source + '\n# "REPLACE_CLAUDE_APP_SECRET"\n',
            self.source.replace('webhook]\nenabled = false', 'webhook]\nenabled = true'),
        ):
            self.base.write_text(edited)
            fetch = Mock()
            with self.assertRaises(ERROR):
                PREFLIGHT["prepare"](self.root, self.runtime, SITE, fetch)
            fetch.assert_not_called()

    def test_cli_contract_and_redacted_error_messages(self):
        lookup = PREFLIGHT["read_app_secret"]
        bot = "CLAUDE"
        arn = SITE["CC_FEISHU_CLAUDE_SECRET_ARN"]
        ref = "{{resolve:secretsmanager:" + arn + ":SecretString::AWSCURRENT}}"
        result = subprocess.CompletedProcess([], 0, json.dumps(VALUES[bot]), "")
        aws = Mock(return_value=result)
        self.assertEqual(lookup(ref, bot, aws), VALUES[bot])
        cmd, opts = aws.call_args
        self.assertEqual(cmd[0][:3], ["/usr/bin/aws", "secretsmanager", "get-secret-value"])
        self.assertIn(arn, cmd[0])
        self.assertEqual(cmd[0][cmd[0].index("--region") + 1], "us-west-2")
        self.assertEqual(cmd[0][cmd[0].index("--version-stage") + 1], "AWSCURRENT")
        self.assertEqual(opts["stdin"], subprocess.DEVNULL)
        self.assertTrue(opts["capture_output"])
        env = opts["env"]
        self.assertEqual(env["AWS_EC2_METADATA_V1_DISABLED"], "true")
        self.assertEqual(env["AWS_CONFIG_FILE"], "/dev/null")
        self.assertEqual(env["AWS_SHARED_CREDENTIALS_FILE"], "/dev/null")
        self.assertFalse({"AWS_ACCESS_KEY_ID", "AWS_PROFILE", "AWS_ENDPOINT_URL"} & env.keys())
        for returned, message in (
            (subprocess.CompletedProcess([], 255, "DO_NOT_LOG", "(AccessDeniedException) DO_NOT_LOG"),
             "access denied"),
            (subprocess.CompletedProcess([], 254, "", "(ResourceNotFoundException) DO_NOT_LOG"),
             "AWSCURRENT version not found"),
            (subprocess.CompletedProcess([], 0, "DO_NOT_LOG", ""), "invalid Secrets Manager response"),
            (subprocess.CompletedProcess([], 0, '"{\\"secret\\":\\"DO_NOT_LOG\\"}"', ""), "as Plaintext"),
            (subprocess.CompletedProcess([], 0, "null", ""), "as Plaintext"),
        ):
            aws.return_value = returned
            with self.assertRaisesRegex(ERROR, message) as error:
                lookup(ref, bot, aws)
            self.assertNotIn("DO_NOT_LOG", str(error.exception))


if __name__ == "__main__":
    unittest.main()
