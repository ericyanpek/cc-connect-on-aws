"""Guard the relationships that previously caused deployment/config drift."""
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import tomllib
import unittest

from cfnlint.decode import decode

ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = ROOT / "cc-connect-stack.yaml"


def read_template():
    return decode(str(TEMPLATE))


def get_userdata(template):
    return template["Resources"]["Instance"]["Properties"]["UserData"]["Fn::Base64"]["Fn::Sub"]


class ConfigurationTests(unittest.TestCase):
    def test_version_manifest_matches_bootstrap_and_readme(self):
        versions = json.loads((ROOT / "versions.json").read_text())
        template, errors = read_template()
        self.assertFalse(errors)
        readme = (ROOT / "README.md").read_text()
        userdata = get_userdata(template)
        for package, parameter in {
            "cc-connect": "CcConnectVersion",
            "@anthropic-ai/claude-code": "ClaudeCodeVersion",
            "@openai/codex": "CodexVersion",
        }.items():
            self.assertEqual(template["Parameters"][parameter]["Default"], versions[package])
            self.assertIn(f"{package}@${{{parameter}}}", userdata)
            self.assertIn(f"`{versions[package]}`", readme)
        self.assertEqual(template["Parameters"]["CcConnectVersion"]["AllowedValues"],
                         [versions["cc-connect"]])
        self.assertIn(f"nodejs{versions['node_major']}-npm", userdata)
        self.assertIn(versions["previous_runtime_checked_on"], readme)
        self.assertIn(versions["previous_integration_tested_on"], readme)

    def test_model_authority_and_codex_isolation(self):
        cc = tomllib.loads((ROOT / "examples/cc-connect.example.toml").read_text())
        codex = tomllib.loads((ROOT / "examples/codex.example.toml").read_text())
        template, _ = read_template()
        userdata = get_userdata(template)
        users, models = [], set()
        for project in cc["projects"]:
            agent = project["agent"]
            options = agent["options"]
            self.assertNotIn("model", options, "Provider must own the default model")
            active = [p for p in agent["providers"] if p["name"] == options["provider"]]
            self.assertEqual(len(active), 1)
            self.assertIn(active[0]["model"], [m["model"] for m in active[0]["models"]])
            models.update(m["model"] for m in active[0]["models"])
            for provider in agent["providers"]:
                for field in ("api_key", "base_url"):
                    self.assertNotIn(field, provider)
            self.assertNotIn("admin_from", project)
            for platform in project["platforms"]:
                users.append(platform["options"]["allow_from"])
                self.assertEqual(platform["options"]["allow_chat"], "deny-all-groups")
                self.assertFalse(platform["options"]["group_reply_all"])
            if agent["type"] == "codex":
                self.assertEqual(options["provider"], codex["model_provider"])
                self.assertEqual(options["provider"], "amazon-bedrock-runtime")
                self.assertEqual(options["backend"], "app_server")
                self.assertEqual(options["app_server_url"], "stdio")
                self.assertEqual(options["mode"], "auto-edit")
                self.assertIn(f'Environment="CODEX_HOME={options["codex_home"]}"', userdata)
                self.assertNotEqual(options["codex_home"], "/home/ec2-user/.codex")
                self.assertFalse(active[0].get("env"))
            else:
                self.assertEqual(active[0]["env"]["CLAUDE_CODE_USE_BEDROCK"], "1")
                self.assertIn(active[0]["env"]["ANTHROPIC_SMALL_FAST_MODEL"], models)
        self.assertEqual(len(set(users)), 2, "App-scoped IDs need separate placeholders")
        self.assertNotIn("model", codex)
        self.assertEqual(codex["sandbox_mode"], "workspace-write")
        self.assertEqual(codex["web_search"], "disabled")
        self.assertNotIn("model_providers", codex)

        policies = template["Resources"]["InstanceRole"]["Properties"]["Policies"]
        role_policy = next(p for p in policies if p["PolicyName"] == "InvokeApprovedBedrockProfiles")
        allow = {s["Sid"]: s for s in role_policy["PolicyDocument"]["Statement"]}
        prefix = "arn:${AWS::Partition}:bedrock:"
        source = "${BedrockRegion}"
        account = "${AWS::AccountId}"
        profile_arns = {m: f"{prefix}{source}:{account}:inference-profile/{m}" for m in models}
        invocation = {"bedrock:InvokeModel", "bedrock:InvokeModelWithResponseStream"}
        profiles = allow["InvokeProfilesFromConfiguredRegion"]
        self.assertEqual({r["Fn::Sub"] for r in profiles["Resource"]}, set(profile_arns.values()))
        self.assertEqual(set(profiles["Action"]), invocation | {"bedrock:GetInferenceProfile"})
        for sid, model_prefix, regions in (
            ("InvokeCodexProfileTargets", "global.openai.", (source, "")),
            ("InvokeClaudeProfileTargets", "us.anthropic.", ("*",)),
        ):
            with self.subTest(sid=sid):
                targets = allow[sid]
                matching = {m for m in models if m.startswith(model_prefix)}
                self.assertTrue(matching)
                self.assertEqual(set(targets["Action"]), invocation)
                self.assertEqual({r["Fn::Sub"] for r in targets["Resource"]}, {
                    f"{prefix}{region}::foundation-model/{m.split('.', 1)[1]}"
                    for m in matching for region in regions
                })
                self.assertEqual(
                    {r["Fn::Sub"] for r in targets["Condition"]["ArnEquals"]["bedrock:InferenceProfileArn"]},
                    {profile_arns[m] for m in matching},
                )
        default_project = allow["InvokeThroughRegionalDefaultProject"]
        self.assertEqual(default_project["Resource"], {
            "Fn::Sub": f"{prefix}{source}:{account}:project/default",
        })
        self.assertEqual(set(default_project["Action"]), invocation)
        self.assertEqual(len(allow), 4)
        self.assertTrue(all(s["Effect"] == "Allow" for s in allow.values()))

    def test_iac_host_boundary(self):
        template, errors = read_template()
        self.assertFalse(errors)
        resources = template["Resources"]
        props = resources["Instance"]["Properties"]
        self.assertNotIn("KeyName", props)
        self.assertEqual(props["IamInstanceProfile"], {"Ref": "InstanceProfile"})
        self.assertEqual(resources["InstanceProfile"]["Properties"]["Roles"], [{"Ref": "InstanceRole"}])
        self.assertEqual(props["MetadataOptions"]["HttpTokens"], "required")
        self.assertEqual(props["MetadataOptions"]["HttpPutResponseHopLimit"], 1)
        self.assertEqual(props["MetadataOptions"]["HttpProtocolIpv6"], "disabled")
        self.assertTrue(props["BlockDeviceMappings"][0]["Ebs"]["Encrypted"])
        sg = resources["InstanceSG"]["Properties"]
        self.assertFalse(sg.get("SecurityGroupIngress"))
        self.assertEqual(
            [(rule["IpProtocol"], rule["FromPort"], rule["ToPort"])
             for rule in sg["SecurityGroupEgress"]], [("tcp", 443, 443)],
        )
        role = resources["InstanceRole"]["Properties"]
        statement, = role["Policies"][0]["PolicyDocument"]["Statement"]
        self.assertEqual(statement["Effect"], "Deny")
        self.assertEqual(set(statement["Action"]),
                         {"ssm:GetParameter", "ssm:GetParameters",
                          "ssm:GetParametersByPath", "ssm:GetParameterHistory"})
        self.assertEqual(statement["Resource"],
                         [{"Fn::Sub": "arn:${AWS::Partition}:ssm:*:*:parameter/*"}])
        userdata = get_userdata(template)
        self.assertLess(len(userdata.encode()), 16 * 1024)
        result = subprocess.run(["/bin/bash", "-n"], input=userdata, text=True,
                                capture_output=True, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        unit = userdata.split("cat >/etc/systemd/system/cc-connect.service <<'EOF'\n", 1)[1]
        unit = unit.split("\nEOF", 1)[0].splitlines()
        for directive in (
            "User=ccconnect",
            "NoNewPrivileges=yes",
            "ProtectHome=yes",
            "ProtectSystem=strict",
            "IPAddressDeny=fd00:ec2::254/128",
            'Environment="AWS_REGION=${BedrockRegion}" "AWS_DEFAULT_REGION=${BedrockRegion}"',
            'Environment="AWS_CONFIG_FILE=/dev/null" "AWS_SHARED_CREDENTIALS_FILE=/dev/null"',
        ):
            self.assertIn(directive, unit)
        self.assertFalse(any(line.startswith("EnvironmentFile=") for line in unit))
        self.assertFalse(any(line.startswith("IPAddressDeny=") and "169.254.169.254" in line
                             for line in unit))
        self.assertFalse(any(line.startswith("Environment=") and "AWS_EC2_METADATA_DISABLED" in line
                             for line in unit))
        unset = {key for line in unit if line.startswith("UnsetEnvironment=")
                 for key in line.split("=", 1)[1].split()}
        self.assertTrue({"AWS_BEARER_TOKEN_BEDROCK", "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY",
                         "AWS_SESSION_TOKEN", "AWS_PROFILE", "AWS_EC2_METADATA_DISABLED"} <= unset)
        self.assertIn("--uid=ccconnect-install", userdata)
        self.assertIn("-p 'IPAddressDeny=169.254.169.254/32 fd00:ec2::254/128'", userdata)
        self.assertNotIn("aws ssm get-parameter", userdata)
        self.assertNotIn(" | bash", userdata)
        self.assertNotIn("/etc/profile.d", userdata)

    def test_preflight_fails_closed_without_echoing_secrets(self):
        template, _ = read_template()
        userdata = get_userdata(template)
        preflight = userdata.split("cc-connect-preflight.py <<'PY'\n", 1)[1].split("\nPY", 1)[0]
        cc_example = (ROOT / "examples/cc-connect.example.toml").read_text()
        codex_example = (ROOT / "examples/codex.example.toml").read_text()
        with tempfile.TemporaryDirectory() as temp:
            home = Path(temp)
            root = home / ".cc-connect"
            codex_home = root / "agents/codex"
            codex_home.mkdir(parents=True)
            config = cc_example.replace("/var/lib/cc-connect", temp)
            fixtures = {
                "CLAUDE_APP_OPEN_ID": "ou_fixture_claude",
                "CODEX_APP_OPEN_ID": "ou_fixture_codex",
                "CLAUDE_APP_ID": "cli_fixture_claude",
                "CODEX_APP_ID": "cli_fixture_codex",
                "CLAUDE_APP_SECRET": "FAKE_CLAUDE_SECRET_NOT_FOR_OUTPUT",
                "CODEX_APP_SECRET": "FAKE_CODEX_SECRET_NOT_FOR_OUTPUT",
            }
            for name, value in fixtures.items():
                config = config.replace(f"REPLACE_{name}", value)
            env = {"HOME": temp, "AWS_REGION": "us-east-1"}
            no_disabled = re.sub(r'^disabled_commands = .*$', '', config, count=1, flags=re.M)
            cases = (
                ("private chat", config, codex_example, env, True),
                ("card on a specific chat", config.replace("deny-all-groups", "oc_fixture"),
                 codex_example, env, True),
                ("missing user allowlist", config.replace('allow_from = "ou_fixture_claude"', ''),
                 codex_example, env, False),
                ("open user allowlist", config.replace("ou_fixture_claude", "*"),
                 codex_example, env, False),
                ("open chat allowlist", config.replace("deny-all-groups", "*"),
                 codex_example, env, False),
                ("Codex full access", config.replace('mode = "auto-edit"', 'mode = "yolo"'),
                 codex_example, env, False),
                ("Claude skips permissions", config.replace('mode = "default"', 'mode = "yolo"'),
                 codex_example, env, False),
                ("Claude bearer override", config.replace(
                    'CLAUDE_CODE_USE_BEDROCK = "1",',
                    'CLAUDE_CODE_USE_BEDROCK = "1", AWS_BEARER_TOKEN_BEDROCK = "NOT_FOR_OUTPUT",'),
                 codex_example, env, False),
                ("Claude custom endpoint", config.replace('name = "bedrock"',
                    'name = "bedrock"\nbase_url = "https://example.invalid"'),
                 codex_example, env, False),
                ("Claude per-agent endpoint", config.replace('name = "bedrock"',
                    'name = "bedrock"\nendpoints = { claudecode = "https://example.invalid" }'),
                 codex_example, env, False),
                ("old Mantle provider", config.replace("amazon-bedrock-runtime", "bedrock-mantle"),
                 codex_example.replace("amazon-bedrock-runtime", "bedrock-mantle"), env, False),
                ("Codex custom provider", config, codex_example +
                 '\n[model_providers.relay]\nenv_key = "OPENAI_API_KEY"\n', env, False),
                ("Codex profile override", config, codex_example +
                 '\n[model_providers.amazon-bedrock-runtime.aws]\nprofile = "unintended"\n', env, False),
                ("Feishu webhook", config.replace('app_id = "cli_fixture_claude"',
                 'app_id = "cli_fixture_claude"\nencrypt_key = "fixture"'),
                 codex_example, env, False),
                ("unsafe commands", no_disabled, codex_example, env, False),
            )
            for label, value, agent, child_env, allowed in cases:
                with self.subTest(label=label):
                    (root / "config.toml").write_text(value)
                    (codex_home / "config.toml").write_text(agent)
                    result = subprocess.run([sys.executable, "-I", "-c", preflight],
                                            capture_output=True, text=True, env=child_env)
                    self.assertEqual(result.returncode == 0, allowed, result.stderr)
                    self.assertNotIn("NOT_FOR_OUTPUT", result.stdout + result.stderr)
            (root / "config.toml").write_text(config)
            (codex_home / "config.toml").write_text(codex_example)
            (codex_home / ".env").write_text("AWS_BEARER_TOKEN_BEDROCK=NOT_FOR_OUTPUT\n")
            result = subprocess.run([sys.executable, "-I", "-c", preflight],
                                    capture_output=True, text=True, env=env)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("Codex .env is not used", result.stderr)
            self.assertNotIn("NOT_FOR_OUTPUT", result.stdout + result.stderr)

    def test_legacy_scripts_exit_before_side_effects(self):
        scripts = list((ROOT / "legacy").glob("*.sh"))
        self.assertEqual(len(scripts), 8)
        for script in scripts:
            with self.subTest(script=script.name):
                result = subprocess.run(
                    ["/bin/bash", str(script)], capture_output=True, text=True,
                    env={"PATH": "/nonexistent"}, timeout=5,
                )
                self.assertEqual(result.returncode, 1)
                self.assertEqual(result.stdout, "")
                self.assertEqual(
                    result.stderr,
                    "Archived script: see docs/deployment.md and docs/operations.md.\n",
                )


if __name__ == "__main__":
    unittest.main()
