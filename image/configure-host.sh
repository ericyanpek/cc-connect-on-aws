#!/bin/bash
set -euo pipefail
umask 077

if [[ $# != 12 || $EUID != 0 ]]; then
  echo 'configure-host must be run as root with the workload stack parameters.' >&2
  exit 2
fi
region_re='[a-z]{2}(-[a-z]+)+-[0-9]+'
prefix_re="^arn:[a-z][a-z0-9-]*:secretsmanager:$region_re:[0-9]{12}:secret:$"
suffix_re='^[A-Za-z0-9/_+=.@-]+-[A-Za-z0-9]{6}$'
prefix=$4
claude_app=$5 claude_secret=$6 claude_open=$7 claude_chat=$8
codex_app=$9 codex_secret=${10} codex_open=${11} codex_chat=${12}
if [[ ! $1 =~ ^$region_re$ || ! $prefix =~ $prefix_re ||
      $claude_app == "$codex_app" || $claude_secret == "$codex_secret" ||
      $claude_open == "$codex_open" ]]; then
  echo 'Invalid deployment settings: use distinct App IDs, secret ARNs and App-scoped user IDs.' >&2
  exit 2
fi
for app in "$claude_app" "$codex_app"; do [[ $app =~ ^cli_[A-Za-z0-9_-]+$ ]] || exit 2; done
for user in "$claude_open" "$codex_open"; do [[ $user =~ ^ou_[A-Za-z0-9_-]+$ ]] || exit 2; done
for chat in "$claude_chat" "$codex_chat"; do
  [[ -z $chat || $chat =~ ^oc_[A-Za-z0-9_-]+$ ]] || exit 2
done
for arn in "$claude_secret" "$codex_secret"; do
  if [[ $arn != "$prefix"* || ! ${arn#"$prefix"} =~ $suffix_re ]]; then
    echo 'Both App Secrets must be full ARNs in the workload account and Region.' >&2
    exit 2
  fi
done

cd /
# runuser plus a minimal environment avoids reading administrator or desktop configuration.
/usr/sbin/runuser -u ccconnect -- /usr/bin/env -i HOME=/var/lib/cc-connect PATH=/usr/bin:/bin \
  /usr/bin/python3.12 -I /opt/cc-connect/libexec/configure-agents.py "$2" "$3"

install -d -m 0700 /etc/cc-connect
runtime=$(mktemp /etc/cc-connect/.runtime.XXXXXX)
trap 'rm -f -- "$runtime"' EXIT
{
  printf 'AWS_REGION=%s\nAWS_DEFAULT_REGION=%s\n' "$1" "$1"
  printf 'CC_FEISHU_ARN_PREFIX=%s\n' "$prefix"
  printf 'CC_FEISHU_CLAUDE_APP_ID=%s\nCC_FEISHU_CLAUDE_SECRET_ARN=%s\nCC_FEISHU_CLAUDE_OPEN_ID=%s\nCC_FEISHU_CLAUDE_CHAT_ID=%s\n' \
    "$claude_app" "$claude_secret" "$claude_open" "$claude_chat"
  printf 'CC_FEISHU_CODEX_APP_ID=%s\nCC_FEISHU_CODEX_SECRET_ARN=%s\nCC_FEISHU_CODEX_OPEN_ID=%s\nCC_FEISHU_CODEX_CHAT_ID=%s\n' \
    "$codex_app" "$codex_secret" "$codex_open" "$codex_chat"
} >"$runtime"
mv -fT -- "$runtime" /etc/cc-connect/runtime.env
systemctl daemon-reload
systemctl reset-failed cc-connect.service 2>/dev/null || true
if ! systemctl restart cc-connect.service; then
  # Give systemd's retries a short window for IAM propagation or IMDS on first boot.
  for _ in {1..6}; do
    if systemctl --quiet is-active cc-connect.service; then break; fi
    sleep 5
  done
  if ! systemctl --quiet is-active cc-connect.service; then
    echo 'cc-connect service did not start; check its preflight in the systemd journal.' >&2
    exit 1
  fi
fi
systemctl enable cc-connect.service
echo 'cc-connect service started; verify both Feishu long connections and bots separately.'
