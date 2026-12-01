"""Reconcile only this stack's MCP registration in the service user's homes."""
import argparse
import json
import os
import tempfile
import tomllib
from pathlib import Path

NAME = "agentcore-web-search"
COMMAND = "/opt/cc-connect/bin/cc-connect-agentcore-mcp"
BEGIN = "# BEGIN cc-connect managed AgentCore Web Search"
END = "# END cc-connect managed AgentCore Web Search"
REGIONS = ("us-east-1", "us-east-2", "us-west-2", "ap-southeast-2", "ap-northeast-1", "eu-west-1")


def atomic_write(path, text):
    # mkstemp creates the new inode with mode 0600; never follow a target symlink.
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent, text=True)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(text)
        os.replace(tmp, path)
    finally:
        Path(tmp).unlink(missing_ok=True)


def codex_config(original, enabled, args):
    # Keep TOML comments/order. Never take ownership of an existing manual entry.
    lines = original.splitlines(keepends=True)
    begins = [i for i, line in enumerate(lines) if line.rstrip("\r\n") == BEGIN]
    ends = [i for i, line in enumerate(lines) if line.rstrip("\r\n") == END]
    unmanaged = original
    if begins or ends:
        if len(begins) != 1 or len(ends) != 1 or begins[0] >= ends[0]:
            raise ValueError("Invalid Codex managed block markers.")
        block = tomllib.loads("".join(lines[begins[0] + 1:ends[0]]))
        entry = block.get("mcp_servers", {}).get(NAME, {})
        # Reject edited blocks containing additional tables or commands.
        if (block != {"mcp_servers": {NAME: entry}} or not isinstance(entry, dict)
                or set(entry) - {"command", "args", "required"}
                or entry.get("command") != COMMAND):
            raise ValueError("Unexpected contents in Codex managed block.")
        unmanaged = "".join(lines[:begins[0]] + lines[ends[0] + 1:])
    existing = tomllib.loads(unmanaged).get("mcp_servers", {})
    if not enabled:
        return unmanaged
    if NAME in existing:
        raise ValueError("Unmanaged AgentCore Web Search entry in Codex; rename or remove it first.")
    sep = "" if not unmanaged or unmanaged.endswith("\n") else "\n"
    updated = (unmanaged + sep + f'{BEGIN}\n[mcp_servers.{NAME}]\n'
               f'command = "{COMMAND}"\nargs = {json.dumps(args)}\nrequired = false\n{END}\n')
    tomllib.loads(updated)
    return updated


def claude_config(original, enabled, args):
    if not enabled and original is None:
        return None
    data = json.loads(original) if original is not None else {}
    if not isinstance(data, dict):
        raise ValueError("Expected an object in Claude's user config.")
    servers = data.get("mcpServers", {})
    if not isinstance(servers, dict):
        raise ValueError("Expected an object for Claude's mcpServers.")
    existing = servers.get(NAME)
    owned = (isinstance(existing, dict) and existing.get("command") == COMMAND
             and existing.get("type") == "stdio" and set(existing) == {"type", "command", "args"})
    if enabled:
        if NAME in servers and not owned:
            raise ValueError("Unmanaged AgentCore Web Search entry in Claude; rename or remove it first.")
        entry = {"type": "stdio", "command": COMMAND, "args": args}
        if owned and existing == entry:
            return original
        servers[NAME] = entry
        data["mcpServers"] = servers
    elif owned:
        del servers[NAME]
    else:
        return original
    return json.dumps(data, ensure_ascii=False, indent=2) + "\n"


def read(path):
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None


def configure(home, examples, enabled, region):
    cc = home / ".cc-connect"
    codex_home = cc / "agents/codex"
    for directory in (codex_home, cc / "logs", home / "workspaces/projects",
                      home / "workspaces/research"):
        directory.mkdir(parents=True, exist_ok=True)
    codex, claude, bot = codex_home / "config.toml", home / ".claude.json", cc / "config.toml"
    old_codex, old_claude, old_bot = read(codex), read(claude), read(bot)
    args = ["--region", region]
    new_codex = codex_config(
        old_codex if old_codex is not None else read(examples / "codex.example.toml"),
        enabled, args,
    )
    new_claude = claude_config(old_claude, enabled, args)
    if old_bot is None:
        atomic_write(bot, (examples / "cc-connect.example.toml").read_text(encoding="utf-8"))
    if new_codex != old_codex:
        atomic_write(codex, new_codex)
    if new_claude != old_claude:
        atomic_write(claude, new_claude)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("enabled", choices=("true", "false"))
    parser.add_argument("region", choices=REGIONS)
    parser.add_argument("--examples", type=Path, default=Path("/opt/cc-connect/examples"))
    args = parser.parse_args()
    if os.geteuid() == 0:
        parser.exit(1, "Run configure-agents.py as the service user, never as root.\n")
    os.umask(0o077)
    try:
        configure(Path.home(), args.examples, args.enabled == "true", args.region)
    except (OSError, TypeError, AttributeError, tomllib.TOMLDecodeError, json.JSONDecodeError):
        parser.exit(1, "Cannot read, parse, or update the service user's agent configuration.\n")
    except ValueError as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
