"""Guard the relationships that previously caused deployment/config drift."""
import json
from pathlib import Path
import re
import runpy
import subprocess
import tempfile
import tomllib
import unittest

from cfnlint.decode import decode

ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = ROOT / "cc-connect-stack.yaml"
IMAGE = ROOT / "image"
UNIT = IMAGE / "cc-connect.service"
PREFLIGHT = runpy.run_path(str(IMAGE / "cc-connect-preflight.py"))


def read_template():
    return decode(str(TEMPLATE))


def get_userdata(template):
    return template["Resources"]["Instance"]["Properties"]["UserData"]["Fn::Base64"]["Fn::Sub"]


class ConfigurationTests(unittest.TestCase):
    def test_version_manifest_matches_image_lock_and_readme(self):
        versions = json.loads((ROOT / "versions.json").read_text())
        package = json.loads((IMAGE / "package.json").read_text())
        lock = json.loads((IMAGE / "package-lock.json").read_text())
        readme = (ROOT / "README.md").read_text()
        self.assertEqual(lock["packages"][""]["dependencies"], package["dependencies"])
        for name in ("@anthropic-ai/claude-code", "@openai/codex"):
            self.assertEqual(package["dependencies"][name], versions[name])
            self.assertEqual(lock["packages"][f"node_modules/{name}"]["version"], versions[name])
            self.assertIn("linux", lock["packages"][f"node_modules/{name}-linux-x64"]["os"])
            self.assertIn("x64", lock["packages"][f"node_modules/{name}-linux-x64"]["cpu"])
        for name, spec in package["dependencies"].items():
            self.assertRegex(spec, r"^\d+\.\d+\.\d+$", name)
        for name, entry in lock["packages"].items():
            if name:
                self.assertTrue(entry["resolved"].startswith("https://registry.npmjs.org/"), name)
                self.assertTrue(entry["integrity"].startswith("sha512-"), name)
        for name in ("cc-connect", "@anthropic-ai/claude-code", "@openai/codex"):
            self.assertIn(f"`{versions[name]}`", readme)
        self.assertRegex(versions["cc_connect_linux_amd64_sha256"], r"^[a-f0-9]{64}$")
        installer = (IMAGE / "install.sh").read_text()
        self.assertIn(f"nodejs{versions['node_major']}-npm", installer)
        self.assertIn('dnf --releasever="$repo_release"', installer)
        self.assertIn('cc_connect_linux_amd64_sha256', installer)
        self.assertIn("sha256sum -c", installer)
        self.assertIn(versions["previous_runtime_checked_on"], readme)
        self.assertIn(versions["previous_integration_tested_on"], readme)

    def test_model_authority_and_codex_isolation(self):
        cc = tomllib.loads((ROOT / "examples/cc-connect.example.toml").read_text())
        codex = tomllib.loads((ROOT / "examples/codex.example.toml").read_text())
        template, _ = read_template()
        unit = UNIT.read_text()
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
                self.assertRegex(platform["options"]["allow_chat"], r"^REPLACE_\w+_PRIVATE_CHAT_ID$")
                self.assertFalse(platform["options"]["group_reply_all"])
            if agent["type"] == "codex":
                self.assertEqual(options["provider"], codex["model_provider"])
                self.assertEqual(options["provider"], "amazon-bedrock-runtime")
                self.assertEqual(options["backend"], "app_server")
                self.assertEqual(options["app_server_url"], "stdio")
                self.assertEqual(options["mode"], "auto-edit")
                self.assertIn(f'Environment="CODEX_HOME={options["codex_home"]}"', unit)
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
        self.assertEqual(props["ImageId"], {"Ref": "AmiId"})
        self.assertNotIn("Default", template["Parameters"]["AmiId"])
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
        self.assertLess(len(userdata.encode()), 2048)
        self.assertEqual(resources["Instance"]["CreationPolicy"]["ResourceSignal"]["Count"], 1)
        self.assertIn("/opt/aws/bin/cfn-signal", userdata)
        self.assertIn("/opt/cc-connect/libexec/feishu-secrets-v1", userdata)
        self.assertNotIn("BedrockRegion", userdata)
        self.assertNotIn("FeishuAppSecret", userdata)
        self.assertNotRegex(userdata, r"\b(?:dnf|npm|curl|wget|pip)\b")
        self.assertNotIn("systemctl start", userdata)
        result = subprocess.run(["/bin/bash", "-n"], input=userdata, text=True,
                                capture_output=True, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        unit = UNIT.read_text().splitlines()
        for directive in (
            "User=ccconnect",
            "NoNewPrivileges=yes",
            "ProtectHome=yes",
            "ProtectSystem=strict",
            "IPAddressDeny=fd00:ec2::254/128",
            "RuntimeDirectory=cc-connect",
            "RuntimeDirectoryMode=0700",
            "ExecStart=/opt/cc-connect/bin/cc-connect --config /run/cc-connect/config.toml",
            "EnvironmentFile=/etc/cc-connect/runtime.env",
            'Environment="AWS_CONFIG_FILE=/dev/null" "AWS_SHARED_CREDENTIALS_FILE=/dev/null"',
            'Environment="AWS_EC2_METADATA_V1_DISABLED=true"',
        ):
            self.assertIn(directive, unit)
        self.assertFalse(any(line.startswith("IPAddressDeny=") and "169.254.169.254" in line
                             for line in unit))
        self.assertFalse(any(line.startswith("Environment=") and "AWS_EC2_METADATA_DISABLED" in line
                             for line in unit))
        unset = {key for line in unit if line.startswith("UnsetEnvironment=")
                 for key in line.split("=", 1)[1].split()}
        self.assertTrue({"AWS_BEARER_TOKEN_BEDROCK", "AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY",
                         "AWS_SESSION_TOKEN", "AWS_PROFILE", "AWS_EC2_METADATA_DISABLED",
                         "AWS_ENDPOINT_URL_BEDROCK_AGENTCORE", "AWS_EC2_METADATA_SERVICE_ENDPOINT"} <= unset)
        installer = (IMAGE / "install.sh").read_text()
        self.assertIn("--uid=ccconnect-install", installer)
        self.assertIn("-p 'IPAddressDeny=169.254.169.254/32 fd00:ec2::254/128'", installer)
        self.assertIn("--ignore-scripts", installer)
        self.assertNotIn("aws ssm get-parameter", userdata)
        self.assertNotIn(" | bash", userdata)
        self.assertNotIn("/etc/profile.d", userdata)

    def test_preflight_fails_closed_without_echoing_secrets(self):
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
                "CLAUDE_PRIVATE_CHAT_ID": "deny-all-groups",
                "CODEX_PRIVATE_CHAT_ID": "deny-all-groups",
            }
            for name, value in fixtures.items():
                config = config.replace(f"REPLACE_{name}", value)
            config = re.sub(r'"REPLACE_(CLAUDE|CODEX)_CARD"', "false", config)
            no_disabled = re.sub(r'^disabled_commands = .*$', '', config, count=1, flags=re.M)
            cases = (
                ("private chat", config, codex_example, True),
                ("card on a specific chat", config.replace("deny-all-groups", "oc_fixture")
                 .replace("enable_feishu_card = false", "enable_feishu_card = true"),
                 codex_example, True),
                ("missing user allowlist", config.replace('allow_from = "ou_fixture_claude"', ''),
                 codex_example, False),
                ("open user allowlist", config.replace("ou_fixture_claude", "*"),
                 codex_example, False),
                ("open chat allowlist", config.replace("deny-all-groups", "*"),
                 codex_example, False),
                ("Codex full access", config.replace('mode = "auto-edit"', 'mode = "yolo"'),
                 codex_example, False),
                ("Claude skips permissions", config.replace('mode = "default"', 'mode = "yolo"'),
                 codex_example, False),
                ("Claude bearer override", config.replace(
                    'CLAUDE_CODE_USE_BEDROCK = "1",',
                    'CLAUDE_CODE_USE_BEDROCK = "1", AWS_BEARER_TOKEN_BEDROCK = "NOT_FOR_OUTPUT",'),
                 codex_example, False),
                ("Claude custom endpoint", config.replace('name = "bedrock"',
                    'name = "bedrock"\nbase_url = "https://example.invalid"'),
                 codex_example, False),
                ("Claude per-agent endpoint", config.replace('name = "bedrock"',
                    'name = "bedrock"\nendpoints = { claudecode = "https://example.invalid" }'),
                 codex_example, False),
                ("old Mantle provider", config.replace("amazon-bedrock-runtime", "bedrock-mantle"),
                 codex_example.replace("amazon-bedrock-runtime", "bedrock-mantle"), False),
                ("Codex custom provider", config, codex_example +
                 '\n[model_providers.relay]\nenv_key = "OPENAI_API_KEY"\n', False),
                ("Codex profile override", config, codex_example +
                 '\n[model_providers.amazon-bedrock-runtime.aws]\nprofile = "unintended"\n', False),
                ("Feishu webhook", config.replace('app_id = "cli_fixture_claude"',
                 'app_id = "cli_fixture_claude"\nencrypt_key = "fixture"'),
                 codex_example, False),
                ("Feishu alternate domain", config.replace('app_id = "cli_fixture_claude"',
                 'app_id = "cli_fixture_claude"\ndomain = "https://example.invalid"'),
                 codex_example, False),
                ("unsafe commands", no_disabled, codex_example, False),
            )
            check = PREFLIGHT["validate"]
            for label, value, agent, allowed in cases:
                with self.subTest(label=label):
                    if allowed:
                        check(tomllib.loads(value), tomllib.loads(agent), root)
                    else:
                        with self.assertRaises(PREFLIGHT["PreflightError"]) as cm:
                            check(tomllib.loads(value), tomllib.loads(agent), root)
                        self.assertNotIn("NOT_FOR_OUTPUT", str(cm.exception))
            (codex_home / ".env").write_text("AWS_BEARER_TOKEN_BEDROCK=NOT_FOR_OUTPUT\n")
            with self.assertRaisesRegex(PREFLIGHT["PreflightError"], "Codex .env is not used") as cm:
                check(tomllib.loads(config), tomllib.loads(codex_example), root)
            self.assertNotIn("NOT_FOR_OUTPUT", str(cm.exception))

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
