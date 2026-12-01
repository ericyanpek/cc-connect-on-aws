#!/bin/bash
# Execute on the baked image as an Image Builder validation and test step.
set -euo pipefail
prefix=/opt/cc-connect
unit=/etc/systemd/system/cc-connect.service
export PATH="$prefix/bin:$prefix/node_modules/.bin:/usr/local/bin:/usr/bin:/bin"
test -x /opt/aws/bin/cfn-signal
test -x /usr/bin/aws
test -x /usr/bin/node-22
test -x /usr/bin/npm-22
test -r "$prefix/libexec/feishu-secrets-v1"
systemd-analyze verify "$unit"
[[ $(stat -c '%U:%G' "$prefix" "$unit" | sort -u) == root:root ]]
[[ -z $(find "$prefix" -xdev ! -type l \( -perm /6022 -o ! -user root \) -print -quit) ]]
# A Feishu credential, a provisioned agent home, or an enabled service must never be baked.
[[ ! -e /etc/cc-connect/runtime.env && -z $(find /var/lib/cc-connect -mindepth 1 -print -quit) ]]
if systemctl --quiet is-enabled cc-connect.service || systemctl --quiet is-active cc-connect.service; then
  echo 'Template service must stay stopped and disabled in the image.' >&2
  exit 1
fi

home=$(mktemp -d /var/tmp/cc-connect-smoke.XXXXXX)
trap 'rm -rf -- "$home"' EXIT
chown ccconnect:ccconnect "$home"
cd "$home"
as_bot() {
  /usr/sbin/runuser -u ccconnect -- /usr/bin/env -i HOME="$home" PATH="$PATH" \
    CODEX_HOME="$home/.cc-connect/agents/codex" AWS_EC2_METADATA_DISABLED=true \
    AWS_REGION=us-east-1 AWS_DEFAULT_REGION=us-east-1 AWS_CONFIG_FILE=/dev/null \
    AWS_SHARED_CREDENTIALS_FILE=/dev/null \
    CLAUDE_CODE_USE_BEDROCK=1 CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1 DISABLE_AUTOUPDATER=1 "$@"
}
versions="$prefix/versions.json"
cc_version=$(jq -er '."cc-connect"' "$versions")
codex_version=$(jq -er '."@openai/codex"' "$versions")
claude_version=$(jq -er '."@anthropic-ai/claude-code"' "$versions")
node_major=$(jq -er '.node_major' "$versions")
[[ $(as_bot node-22 --version) == "v$node_major."* ]]
[[ $(as_bot timeout 30 cc-connect --version) == *"$cc_version"* ]]
[[ $(as_bot timeout 30 codex --version) == "codex-cli $codex_version" ]]
[[ $(as_bot timeout 30 claude --version) == "$claude_version "* ]]
as_bot python3.12 -I "$prefix/libexec/configure-agents.py" true us-east-1
as_bot timeout 30 codex mcp get agentcore-web-search
as_bot timeout 30 claude mcp get agentcore-web-search
as_bot python3.12 -I "$prefix/libexec/feishu-preflight.test.py"
as_bot node-22 --test "$prefix/web-search.test.mjs"
echo 'Baked cc-connect image passed CLI and offline Feishu / Web Search MCP smoke tests.'
