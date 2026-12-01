#!/usr/bin/env bash
# Read-only status for SSM Run Command. Never dump credentials or chat logs.
set -euo pipefail

if [[ -f /etc/systemd/system/cc-connect.service ]]; then
    service_user=ccconnect
    service_home=/var/lib/cc-connect
    packages=/opt/cc-connect/node_modules
    systemctl show cc-connect -p User -p NoNewPrivileges -p ProtectHome -p IPAddressDeny \
        -p ActiveState -p SubState -p MainPID -p NRestarts -p DropInPaths
else
    service_user=ec2-user
    service_home=/home/ec2-user
    packages=/usr/lib/node_modules
    ec2_uid=$(id -u ec2-user)
    runuser -u ec2-user -- env XDG_RUNTIME_DIR="/run/user/$ec2_uid" \
        systemctl --user show cc-connect \
        -p ActiveState -p SubState -p MainPID -p NRestarts -p DropInPaths
fi

rpm -q nodejs22 || rpm -q nodejs
# Treat service-writable TOML as untrusted: do not open it as root or echo parse errors.
runuser -u "$service_user" -- /usr/bin/python3.12 -I - "$service_home" "$packages" <<'PY'
from pathlib import Path
import json
import sys
import tomllib

home = Path(sys.argv[1])
packages = Path(sys.argv[2])
image = Path("/opt/cc-connect")
if (image / "source-revision").is_file():
    print(json.dumps({"image_revision": (image / "source-revision").read_text().strip(),
                      "al2023_release": (image / "al2023-release").read_text().strip()}))
for name in ("cc-connect", "@anthropic-ai/claude-code", "@openai/codex"):
    try:
        if name == "cc-connect" and (image / "bin/cc-connect").is_file():
            version = json.loads((image / "versions.json").read_text())[name]
        else:
            version = json.loads((packages / name / "package.json").read_text())["version"]
    except (OSError, ValueError, KeyError):
        version = "unknown"
    print(json.dumps({"package": name, "installed_version": version}))
paths = (
    home / ".cc-connect/config.toml",
    home / ".cc-connect/agents/codex/config.toml",
)
for path in paths:
    try:
        data = tomllib.loads(path.read_text())
    except (OSError, ValueError):
        sys.exit(f"Cannot read or parse {path}")
    summary = {"file": str(path), "toml_valid": True}
    if path == paths[0]:
        summary["projects"] = []
        for project in data.get("projects", []):
            agent = project["agent"]
            options = agent.get("options", {})
            active = next((p for p in agent.get("providers", [])
                           if p["name"] == options.get("provider")), {})
            summary["projects"].append({
                "name": project["name"], "agent": agent["type"],
                "work_dir": options.get("work_dir"), "mode": options.get("mode"),
                "provider": options.get("provider"), "model": active.get("model"),
                "codex_home": options.get("codex_home"),
            })
    else:
        summary.update({
            "provider": data.get("model_provider"),
            "sandbox": data.get("sandbox_mode"),
            "approval": data.get("approval_policy"),
            "mcp_servers": sorted(data.get("mcp_servers", {})),
            "plugins": sorted(data.get("plugins", {})),
        })
    print(json.dumps(summary, ensure_ascii=False))
try:
    claude = json.loads((home / ".claude.json").read_text())
    search = claude.get("mcpServers", {}).get("agentcore-web-search", {})
    registered = search.get("command") == str(image / "bin/cc-connect-agentcore-mcp")
except FileNotFoundError:
    registered = False
except (OSError, ValueError, AttributeError):
    registered = "unknown"
print(json.dumps({"claude_managed_agentcore_search": registered}))
PY
