#!/bin/bash
set -euo pipefail
umask 077

if [[ $# != 3 || $EUID != 0 || ! $1 =~ ^[a-z]{2}(-[a-z]+)+-[0-9]+$ ]]; then
  echo 'Usage (root): configure-host <BedrockRegion> <true|false> <AgentCoreWebSearchRegion>' >&2
  exit 2
fi
cd /
# runuser plus a minimal environment avoids reading administrator or desktop configuration.
/usr/sbin/runuser -u ccconnect -- /usr/bin/env -i HOME=/var/lib/cc-connect PATH=/usr/bin:/bin \
  /usr/bin/python3.12 -I /opt/cc-connect/libexec/configure-agents.py "$2" "$3"

install -d -m 0755 /etc/cc-connect
runtime=$(mktemp /etc/cc-connect/.runtime.XXXXXX)
trap 'rm -f -- "$runtime"' EXIT
printf 'AWS_REGION=%s\nAWS_DEFAULT_REGION=%s\n' "$1" "$1" >"$runtime"
mv -fT -- "$runtime" /etc/cc-connect/runtime.env
systemctl daemon-reload
echo 'cc-connect host configured; provision Feishu credentials before starting the service.'
