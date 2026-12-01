"""Validate the site configuration and resolve its Feishu secrets for this start."""
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import tomllib

BLOCKED = {
    "shell", "show", "diff", "dir", "mode", "provider", "config",
    "upgrade", "restart", "web", "commands", "cron", "timer",
    "heartbeat", "bind", "workspace",
}
BOTS = {"claudecode": "CLAUDE", "codex": "CODEX"}
SLOTS = {
    "app_id": "APP_ID", "app_secret": "APP_SECRET", "allow_from": "APP_OPEN_ID",
    "allow_chat": "PRIVATE_CHAT_ID", "enable_feishu_card": "CARD",
}
DENY_GROUPS = "deny-all-groups"
ARN_PREFIX = r"arn:[a-z][a-z0-9-]*:secretsmanager:[a-z]{2}(?:-[a-z]+)+-[0-9]+:[0-9]{12}:secret:"
ARN_NAME = r"[A-Za-z0-9/_+=.@-]+-[A-Za-z0-9]{6}"
REF_HEAD = "{{resolve:secretsmanager:"
REF_TAIL = ":SecretString::AWSCURRENT}}"


class PreflightError(ValueError):
    """Messages must not contain config contents or AWS request/response data."""


def require(ok, message):
    if not ok:
        raise PreflightError(message)


def feishu_options(project):
    platforms = project.get("platforms", [])
    require(len(platforms) == 1 and platforms[0].get("type") == "feishu",
            "each project must have exactly one Feishu platform")
    feishu = platforms[0].get("options", {})
    require(not feishu.keys() - (SLOTS.keys() | {"thread_isolation", "group_reply_all"})
            and not feishu.get("group_reply_all"),
            "Feishu must use the default WebSocket endpoint without group broadcast")
    return feishu


def validate(config, codex, root):
    for feature in ("bridge", "management", "webhook"):
        require(not config.get(feature, {}).get("enabled"), feature + " must be disabled")
    require(not config.get("hooks") and not config.get("commands"),
            "global hooks and custom commands must be absent")
    projects = config.get("projects", [])
    require(len(projects) == 2, "expected two Feishu projects")
    apps, users, kinds = set(), set(), set()
    for project in projects:
        required_commands = project.get("disabled_commands", [])
        require(isinstance(required_commands, list)
                and BLOCKED.issubset(required_commands), "unsafe commands are not disabled")
        require(not project.get("users") and not project.get("admin_from"),
                "project chat administrators and role overrides must be absent")
        agent = project.get("agent", {})
        kind = agent.get("type")
        args = agent.get("options", {})
        kinds.add(kind)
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
        feishu = feishu_options(project)
        user = str(feishu.get("allow_from", ""))
        require(re.fullmatch(r"ou_[A-Za-z0-9_-]+", user),
                "allow_from must be a single App-specific open_id")
        chat = str(feishu.get("allow_chat", ""))
        require(chat == DENY_GROUPS or re.fullmatch(r"oc_[A-Za-z0-9_-]+", chat),
                "allow_chat must be the deny sentinel or the private chat ID")
        require(feishu.get("enable_feishu_card") is (chat != DENY_GROUPS),
                "interactive cards require an explicit private chat ID")
        app = str(feishu.get("app_id", ""))
        require(re.fullmatch(r"cli_[A-Za-z0-9_-]+", app)
                and valid_secret(feishu.get("app_secret")),
                "Feishu app credentials are incomplete")
        apps.add(app)
        users.add(user)
    require(kinds == BOTS.keys() and len(apps) == len(users) == 2,
            "expected distinct Feishu App IDs and App-specific user IDs")
    require(codex.get("sandbox_mode") == "workspace-write"
            and codex.get("approval_policy") == "never", "unsafe Codex settings")
    require(codex.get("model_provider") == "amazon-bedrock-runtime"
            and codex.get("web_search") == "disabled"
            and not codex.get("model_providers"),
            "Codex must use the built-in Bedrock Runtime provider without overrides")
    require(not (root / "agents/codex/.env").exists(),
            "Codex .env is not used in instance role mode")


def valid_secret(secret):
    return (isinstance(secret, str) and re.fullmatch(r"[!-~]{1,512}", secret)
            and secret[0] not in '{["' and "${" not in secret and "REPLACE_" not in secret)


def read_app_secret(reference, bot, runner=subprocess.run):
    # CloudFormation does not resolve dynamic references in EC2 UserData.
    # Interpret this restricted syntax here, in the non-root service pre-start.
    require(reference.startswith(REF_HEAD) and reference.endswith(REF_TAIL),
            "invalid App Secret reference")
    arn = reference[len(REF_HEAD):-len(REF_TAIL)]
    require(re.fullmatch(ARN_PREFIX + ARN_NAME, arn), "invalid App Secret ARN")
    aws_env = {
        "PATH": "/usr/bin:/bin", "HOME": "/var/lib/cc-connect", "LANG": "C.UTF-8",
        "AWS_CONFIG_FILE": "/dev/null", "AWS_SHARED_CREDENTIALS_FILE": "/dev/null",
        "AWS_EC2_METADATA_V1_DISABLED": "true", "AWS_PAGER": "", "AWS_CLI_AUTO_PROMPT": "off",
        "AWS_MAX_ATTEMPTS": "2", "AWS_RETRY_MODE": "standard",
    }
    try:
        # stdout/stderr are private process pipes, never systemd or SSM output.
        result = runner(
            ["/usr/bin/aws", "secretsmanager", "get-secret-value", "--secret-id", arn,
             "--region", arn.split(":")[3], "--version-stage", "AWSCURRENT",
             "--query", "SecretString", "--output", "json", "--no-cli-pager",
             "--cli-connect-timeout", "5", "--cli-read-timeout", "5"],
            env=aws_env, stdin=subprocess.DEVNULL, capture_output=True, text=True,
            timeout=30, check=False,
        )
    except (OSError, subprocess.TimeoutExpired, UnicodeError):
        raise PreflightError(f"{bot}: cannot reach Secrets Manager or run the baked AWS CLI") from None
    if result.returncode:
        if "(ResourceNotFoundException)" in result.stderr:
            reason = "Secret or AWSCURRENT version not found"
        elif "(AccessDenied" in result.stderr:
            reason = "access denied; check the instance role, Region and KMS key"
        else:
            reason = "Secrets Manager request failed; check IMDSv2 and HTTPS egress"
        raise PreflightError(f"{bot}: {reason}")
    try:
        value = json.loads(result.stdout)
    except ValueError:
        raise PreflightError(f"{bot}: invalid Secrets Manager response") from None
    require(valid_secret(value), f"{bot}: store only the original App Secret as Plaintext")
    return value


def render(source, codex, root, env, fetch=read_app_secret):
    base = tomllib.loads(source)
    projects = base.get("projects", [])
    require(len(projects) == 2, "expected two Feishu projects in the secret-free base")
    by_kind = {p.get("agent", {}).get("type"): p for p in projects}
    require(by_kind.keys() == BOTS.keys(), "expected one Claude and one Codex project")
    prefix = env.get("CC_FEISHU_ARN_PREFIX", "")
    require(re.fullmatch(ARN_PREFIX, prefix), "missing workload Secrets Manager scope")

    replacements, refs = {}, {}
    for kind, bot in BOTS.items():
        app, arn, user, chat = (env.get(f"CC_FEISHU_{bot}_{key}", "")
                                for key in ("APP_ID", "SECRET_ARN", "OPEN_ID", "CHAT_ID"))
        require(re.fullmatch(r"cli_[A-Za-z0-9_-]+", app)
                and re.fullmatch(r"ou_[A-Za-z0-9_-]+", user)
                and (not chat or re.fullmatch(r"oc_[A-Za-z0-9_-]+", chat)),
                f"{bot}: invalid Feishu App, user or private chat ID")
        require(arn.startswith(prefix) and re.fullmatch(ARN_NAME, arn[len(prefix):]),
                f"{bot}: App Secret must be a full ARN in the workload account and Region")
        options = feishu_options(by_kind[kind])
        values = (app, "PREFLIGHT_ONLY", user, chat or DENY_GROUPS, bool(chat))
        for (key, slot), value in zip(SLOTS.items(), values, strict=True):
            token = f"REPLACE_{bot}_{slot}"
            literal = f'"{token}"'
            require(options.get(key) == token and source.count(literal) == 1,
                    f"{bot}: restore the Feishu placeholders in the secret-free base config")
            replacements[literal] = value
        refs[bot] = f"{REF_HEAD}{arn}{REF_TAIL}"
    require(len(set(refs.values())) == 2, "each Feishu app must use a separate App Secret")

    # One-pass substitution of unique, TOML-quoted slots; never re-scan secrets.
    pattern = re.compile("|".join(map(re.escape, replacements)))

    def materialize():
        return pattern.sub(lambda m: json.dumps(replacements[m[0]], ensure_ascii=False), source)

    # Reject configuration errors before making any AWS requests.
    validate(tomllib.loads(materialize()), codex, root)
    for bot, ref in refs.items():
        replacements[f'"REPLACE_{bot}_APP_SECRET"'] = fetch(ref, bot)
    effective = materialize()
    validate(tomllib.loads(effective), codex, root)
    return effective


def prepare(root, runtime, env, fetch=read_app_secret):
    # Never leave an old config behind when a refresh fails.
    runtime.unlink(missing_ok=True)
    source = (root / "config.toml").read_text(encoding="utf-8")
    codex = tomllib.loads((root / "agents/codex/config.toml").read_text(encoding="utf-8"))
    effective = render(source, codex, root, env, fetch)
    fd, tmp = tempfile.mkstemp(prefix=".config.", dir=runtime.parent, text=True)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(effective)
        os.replace(tmp, runtime)
    finally:
        Path(tmp).unlink(missing_ok=True)


def main():
    try:
        require(os.geteuid() != 0, "run as the ccconnect service user, never as root")
        prepare(Path.home() / ".cc-connect", Path("/run/cc-connect/config.toml"), os.environ)
    except PreflightError as error:
        sys.exit("cc-connect preflight: " + str(error))
    except (OSError, ValueError, TypeError, AttributeError):
        sys.exit("cc-connect preflight: cannot read, validate or write the bot configuration")


if __name__ == "__main__":
    main()
