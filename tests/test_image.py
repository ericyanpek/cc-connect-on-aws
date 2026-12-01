"""Check the contracts between the baked image, CloudFormation and both CLIs."""
import json
from pathlib import Path
import re
import runpy
import subprocess
from tempfile import TemporaryDirectory
import tomllib
import unittest

from cfnlint.decode import decode
import yaml

ROOT = Path(__file__).resolve().parents[1]
IMAGE = ROOT / "image"
AGENTS = runpy.run_path(str(IMAGE / "configure-agents.py"))
NAME = AGENTS["NAME"]
COMMAND = AGENTS["COMMAND"]


class ImageTests(unittest.TestCase):
    def test_search_switch_and_least_privilege(self):
        template, errors = decode(str(ROOT / "cc-connect-stack.yaml"))
        self.assertFalse(errors)
        params = template["Parameters"]
        enable = params["EnableAgentCoreWebSearch"]
        self.assertEqual(enable["Default"], "true")
        self.assertEqual(enable["AllowedValues"], ["true", "false"])
        region = params["AgentCoreWebSearchRegion"]
        self.assertIn(region["Default"], region["AllowedValues"])
        self.assertEqual(set(region["AllowedValues"]), set(AGENTS["REGIONS"]))
        server = (IMAGE / "web-search.mjs").read_text().split("const SUPPORTED_REGIONS = new Set([", 1)[1]
        self.assertEqual(set(re.findall(r'"([a-z0-9-]+)"', server.split("]);", 1)[0])),
                         set(region["AllowedValues"]))
        self.assertEqual(template["Conditions"]["UseAgentCoreWebSearch"],
                         {"Fn::Equals": [{"Ref": "EnableAgentCoreWebSearch"}, "true"]})
        resources = template["Resources"]
        policy = resources["AgentCoreWebSearchPolicy"]
        self.assertEqual(policy["Condition"], "UseAgentCoreWebSearch")
        self.assertEqual(policy["Properties"]["PolicyDocument"]["Statement"], [{
            "Effect": "Allow",
            "Action": "bedrock-agentcore:InvokeWebSearch",
            "Resource": {"Fn::Sub": "arn:${AWS::Partition}:bedrock-agentcore:"
                        "${AgentCoreWebSearchRegion}:aws:tool/web-search.v1"},
        }])
        attached = resources["InstanceRole"]["Properties"]["ManagedPolicyArns"]
        self.assertIn({"Fn::If": ["UseAgentCoreWebSearch", {"Ref": "AgentCoreWebSearchPolicy"},
                                  {"Ref": "AWS::NoValue"}]}, attached)

    def test_image_builder_has_separate_credentials_and_tested_output(self):
        template, errors = decode(str(ROOT / "image-builder-stack.yaml"))
        self.assertFalse(errors)
        resources = template["Resources"]
        role = resources["BuildRole"]["Properties"]
        s3_grants = [statement for policy in role["Policies"]
                     for statement in policy["PolicyDocument"]["Statement"] if statement["Effect"] == "Allow"]
        self.assertEqual(s3_grants, [{
            "Effect": "Allow", "Action": "s3:GetObject",
            "Resource": {"Fn::Sub": "arn:${AWS::Partition}:s3:::${BundleBucket}/${BundleKey}"},
            "Condition": {"StringEquals": {"s3:ResourceAccount": {"Ref": "AWS::AccountId"}}},
        }])
        self.assertNotIn("bedrock", json.dumps(role).lower())
        self.assertNotIn("secretsmanager", json.dumps(role).lower())
        self.assertEqual(resources["BuildProfile"]["Properties"]["Roles"], [{"Ref": "BuildRole"}])
        infra = resources["BuildInfrastructure"]["Properties"]
        self.assertEqual(infra["InstanceProfileName"], {"Ref": "BuildProfile"})
        self.assertEqual(infra["InstanceMetadataOptions"], {
            "HttpTokens": "required", "HttpPutResponseHopLimit": 1,
        })
        self.assertTrue(infra["TerminateInstanceOnFailure"])
        sg = resources["BuildSecurityGroup"]["Properties"]
        self.assertNotIn("SecurityGroupIngress", sg)
        self.assertEqual([(x["IpProtocol"], x["FromPort"], x["ToPort"]) for x in sg["SecurityGroupEgress"]],
                         [("tcp", 443, 443)])
        component = resources["BakeComponent"]["Properties"]
        recipe = resources["Recipe"]["Properties"]
        self.assertEqual(recipe["ParentImage"], {"Ref": "BaseAmiId"})
        self.assertEqual(recipe["Version"], component["Version"])
        self.assertTrue(recipe["BlockDeviceMappings"][0]["Ebs"]["Encrypted"])
        steps = {p["name"]: p["steps"][0]["inputs"]["commands"][0]
                 for p in yaml.safe_load(component["Data"]["Fn::Sub"])["phases"]}
        self.assertEqual(set(steps), {"build", "validate", "test"})
        self.assertLess(steps["build"].index("sha256sum -c -"), steps["build"].index("tar -xzf"))
        self.assertIn("image/install.sh", steps["build"])
        self.assertEqual(steps["validate"], steps["test"])
        self.assertEqual(steps["test"], "/opt/cc-connect/libexec/smoke-test")
        self.assertEqual(resources["Image"]["DeletionPolicy"], "Retain")
        self.assertTrue(resources["Image"]["Properties"]["ImageTestsConfiguration"]["ImageTestsEnabled"])
        self.assertEqual(template["Outputs"]["AmiId"]["Value"], {"Fn::GetAtt": ["Image", "ImageId"]})

    def test_feishu_secrets_stay_out_of_the_ami_and_deployment_parameters(self):
        slots, errors = decode(str(ROOT / "feishu-secrets-stack.yaml"))
        self.assertFalse(errors)
        self.assertNotIn("Parameters", slots)
        for agent in ("Claude", "Codex"):
            resource = f"{agent}AppSecret"
            secret = slots["Resources"][resource]
            self.assertEqual(secret["Type"], "AWS::SecretsManager::Secret")
            self.assertEqual(secret["DeletionPolicy"], "Retain")
            self.assertEqual(secret["UpdateReplacePolicy"], "Retain")
            self.assertFalse({"SecretString", "GenerateSecretString", "KmsKeyId"} & secret["Properties"].keys())
            self.assertEqual(slots["Outputs"][f"{agent}FeishuAppSecretArn"]["Value"], {"Ref": resource})

        template, errors = decode(str(ROOT / "cc-connect-stack.yaml"))
        self.assertFalse(errors)
        resources, params = template["Resources"], template["Parameters"]
        grant, = (p["PolicyDocument"]["Statement"][0]
                  for p in resources["InstanceRole"]["Properties"]["Policies"]
                  if p["PolicyName"] == "ReadFeishuAppSecrets")
        self.assertEqual(grant, {
            "Effect": "Allow",
            "Action": "secretsmanager:GetSecretValue",
            "Resource": [{"Ref": f"{a}FeishuAppSecretArn"} for a in ("Claude", "Codex")],
            "Condition": {"StringEquals": {
                "aws:ResourceAccount": {"Ref": "AWS::AccountId"},
                "aws:RequestedRegion": {"Ref": "AWS::Region"},
                "secretsmanager:VersionStage": "AWSCURRENT",
            }},
        })
        association = resources["HostConfiguration"]["Properties"]
        self.assertEqual(association["Name"], "AWS-RunShellScript")
        self.assertEqual(association["Targets"], [{"Key": "InstanceIds", "Values": [{"Ref": "Instance"}]}])
        self.assertGreaterEqual(association["WaitForSuccessTimeoutSeconds"], 300)
        self.assertNotIn("ScheduleExpression", association)
        command = association["Parameters"]["commands"][0]["Fn::Sub"]
        for agent in ("Claude", "Codex"):
            self.assertNotIn(f"{agent}FeishuAppSecret", params)
            for suffix, example in (("AppId", "cli_test_app"), ("AllowedOpenId", "ou_test"),
                                    ("PrivateChatId", "oc_test")):
                name = f"{agent}Feishu{suffix}"
                self.assertIn("${" + name + "}", command)
                pattern = params[name]["AllowedPattern"]
                self.assertIsNotNone(re.fullmatch(pattern, example))
                self.assertIsNone(re.fullmatch(pattern, "*"))
                self.assertIsNone(re.fullmatch(pattern, example + "'\n"))
            self.assertEqual(params[f"{agent}FeishuPrivateChatId"]["Default"], "")
            self.assertIn("${" + f"{agent}FeishuAppSecretArn" + "}", command)
        self.assertNotIn("{{resolve:", command)
        self.assertNotIn("get-secret-value", command)
        self.assertNotIn("secretsmanager:", str(template["Outputs"]))
        parsed = subprocess.run(["/bin/bash", "-n"], input=command, text=True, capture_output=True)
        self.assertEqual(parsed.returncode, 0, parsed.stderr)

    def test_first_boot_signals_ami_contract_success_or_failure(self):
        template, _ = decode(str(ROOT / "cc-connect-stack.yaml"))
        instance = template["Resources"]["Instance"]["Properties"]
        source = instance["UserData"]["Fn::Base64"]["Fn::Sub"]
        with TemporaryDirectory() as name:
            tmp = Path(name)
            signal = tmp / "signal"
            marker = tmp / "feishu-secrets-v1"
            status = tmp / "status"
            signal.write_text(f'#!/bin/bash\nprintf "%s\\n" "$@" >"{status}"\n')
            signal.chmod(0o755)
            rendered = source.replace("/opt/aws/bin/cfn-signal", str(signal))
            rendered = rendered.replace("/opt/cc-connect/libexec/feishu-secrets-v1", str(marker))
            rendered = rendered.replace("/var/log/cc-connect-userdata.log", str(tmp / "cloud-init.log"))
            values = {"AWS::StackName": "test-stack", "AWS::Region": "us-east-1"}
            rendered = re.sub(r"\$\{([^}]+)\}", lambda m: values[m[1]], rendered)
            for exit_code in (1, 0):
                with self.subTest(exit_code=exit_code):
                    if exit_code == 0:
                        marker.touch()
                    result = subprocess.run(["/bin/bash"], input=rendered, text=True, capture_output=True)
                    self.assertEqual(result.returncode, exit_code, result.stderr)
                    self.assertEqual(status.read_text().splitlines(),
                                     ["-e", str(exit_code), "--stack", "test-stack",
                                      "--resource", "Instance", "--region", "us-east-1"])

    def test_managed_config_can_enable_change_region_and_disable_without_overwrite(self):
        with TemporaryDirectory() as name:
            home = Path(name)
            configure = AGENTS["configure"]
            codex, claude = home / ".cc-connect/agents/codex/config.toml", home / ".claude.json"
            bot = home / ".cc-connect/config.toml"
            configure(home, ROOT / "examples", False, "us-east-1")
            self.assertNotIn(NAME, codex.read_text())
            self.assertFalse(claude.exists())
            codex_user = codex.read_text() + '\n# preserve me\n[mcp_servers.other]\ncommand = "other"\n'
            codex.write_text(codex_user)
            claude_user = {"projects": {"/fixture": {"foo": True}}, "mcpServers": {"other": {"type": "stdio"}}}
            claude.write_text(json.dumps(claude_user))
            bot_contents = bot.read_text() + "\n# fixture-user-edit\n"
            bot.write_text(bot_contents)
            for region in ("us-east-1", "us-west-2", "us-west-2"):
                configure(home, ROOT / "examples", True, region)
                codex_servers = tomllib.loads(codex.read_text())["mcp_servers"]
                claude_servers = json.loads(claude.read_text())["mcpServers"]
                self.assertEqual(codex_servers[NAME], {"command": COMMAND, "args": ["--region", region],
                                                         "required": False})
                self.assertEqual(claude_servers[NAME], {"type": "stdio", "command": COMMAND,
                                                          "args": ["--region", region]})
                self.assertEqual(codex.read_text().count(f"[mcp_servers.{NAME}]"), 1)
                for file in (codex, claude):
                    self.assertEqual(file.stat().st_mode & 0o777, 0o600)
                self.assertEqual(bot.read_text(), bot_contents)
            configure(home, ROOT / "examples", False, "us-west-2")
            self.assertEqual(codex.read_text(), codex_user)
            self.assertEqual(json.loads(claude.read_text()), claude_user)

    def test_config_validation_fails_before_writing_the_other_agent(self):
        with TemporaryDirectory() as name:
            home = Path(name)
            configure = AGENTS["configure"]
            codex, claude = home / ".cc-connect/agents/codex/config.toml", home / ".claude.json"
            configure(home, ROOT / "examples", False, "us-east-1")
            original = codex.read_bytes()
            for contents in ('{broken', json.dumps({"mcpServers": {NAME: {"command": "unmanaged"}}})):
                with self.subTest(contents=contents):
                    claude.write_text(contents)
                    with self.assertRaises(ValueError):
                        configure(home, ROOT / "examples", True, "us-east-1")
                    self.assertEqual(codex.read_bytes(), original)
                    self.assertEqual(claude.read_text(), contents)
            unmanaged = original.decode() + f'\n[mcp_servers.{NAME}]\ncommand = "unmanaged"\n'
            codex.write_text(unmanaged)
            claude.unlink()
            with self.assertRaisesRegex(ValueError, "Unmanaged.*Codex"):
                configure(home, ROOT / "examples", True, "us-east-1")
            configure(home, ROOT / "examples", False, "us-east-1")
            self.assertEqual(codex.read_text(), unmanaged)
            self.assertFalse(claude.exists())
