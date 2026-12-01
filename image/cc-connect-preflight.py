import re
import sys
import tomllib
from pathlib import Path

BLOCKED = {
    "shell", "show", "diff", "dir", "mode", "provider", "config",
    "upgrade", "restart", "web", "commands", "cron", "timer",
    "heartbeat", "bind", "workspace",
}


def require(ok, message):
    if not ok:
        sys.exit("cc-connect preflight: " + message)


def load(path):
    try:
        return tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        sys.exit("cc-connect preflight: cannot read or parse " + path.name)


root = Path.home() / ".cc-connect"
config = load(root / "config.toml")
codex = load(root / "agents/codex/config.toml")
for feature in ("bridge", "management", "webhook"):
    require(not config.get(feature, {}).get("enabled"), feature + " must be disabled")
require(not config.get("hooks") and not config.get("commands"),
        "global hooks and custom commands must be absent")
projects = config.get("projects", [])
require(len(projects) == 2, "expected two Feishu projects")
apps, types = set(), set()
for project in projects:
    required_commands = project.get("disabled_commands", [])
    require(isinstance(required_commands, list)
            and BLOCKED.issubset(required_commands), "unsafe commands are not disabled")
    require(not project.get("users") and not project.get("admin_from"),
            "project chat administrators and role overrides must be absent")
    agent = project.get("agent", {})
    kind = agent.get("type")
    args = agent.get("options", {})
    types.add(kind)
    require(
        kind == "claudecode" and args.get("mode") == "default"
        or kind == "codex" and args.get("mode") == "auto-edit"
        and args.get("backend") == "app_server"
        and args.get("app_server_url") == "stdio"
        and args.get("codex_home") == str(root / "agents/codex"), "unsafe agent settings")
    provider_name = "bedrock" if kind == "claudecode" else "amazon-bedrock-runtime"
    providers = agent.get("providers", [])
    require(args.get("provider") == provider_name and len(providers) == 1
            and providers[0].get("name") == provider_name
            and not args.get("env"), "expected native Bedrock provider")
    provider = providers[0]
    require(not any(provider.get(k) for k in
                    ("api_key", "base_url", "endpoints", "thinking", "codex")),
            "Bedrock provider must not override credentials or endpoint")
    env = provider.get("env", {})
    if kind == "claudecode":
        require(env.get("CLAUDE_CODE_USE_BEDROCK") == "1"
                and not env.keys() - {"CLAUDE_CODE_USE_BEDROCK", "ANTHROPIC_SMALL_FAST_MODEL"},
                "Claude must use Bedrock Runtime with the service Region")
    else:
        require(not env, "Codex must inherit the service AWS configuration")
    platforms = project.get("platforms", [])
    require(len(platforms) == 1 and platforms[0].get("type") == "feishu",
            "each project must have exactly one Feishu platform")
    feishu = platforms[0].get("options", {})
    require(re.fullmatch(r"ou_[A-Za-z0-9_-]+", str(feishu.get("allow_from", ""))),
            "allow_from must be a single App-specific open_id")
    chat = str(feishu.get("allow_chat", ""))
    require(chat == "deny-all-groups" or re.fullmatch(r"oc_[A-Za-z0-9_-]+", chat),
            "allow_chat must be the deny sentinel or the private chat ID")
    require(not any(feishu.get(k) for k in
                    ("group_only", "group_reply_all", "encrypt_key", "peer_bots"))
            and feishu.get("require_mention") is not False,
            "group broadcast, webhooks and peer bots must be off")
    app = str(feishu.get("app_id", ""))
    secret = feishu.get("app_secret")
    require(re.fullmatch(r"cli_[A-Za-z0-9_-]+", app) and isinstance(secret, str)
            and secret.strip() and "REPLACE_" not in secret,
            "Feishu app credentials are incomplete")
    apps.add(app)
require(types == {"claudecode", "codex"} and len(apps) == 2,
        "expected Claude and Codex with distinct Feishu apps")
require(codex.get("sandbox_mode") == "workspace-write"
        and codex.get("approval_policy") == "never", "unsafe Codex settings")
require(codex.get("model_provider") == "amazon-bedrock-runtime"
        and codex.get("web_search") == "disabled"
        and not codex.get("model_providers"),
        "Codex must use the built-in Bedrock Runtime provider without overrides")
require(not (root / "agents/codex/.env").exists(),
        "Codex .env is not used in instance role mode")
