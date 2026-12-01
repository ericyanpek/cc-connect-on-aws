#!/bin/bash
# EC2 Image Builder build phase only. Do not run on a workload instance.
set -euo pipefail
umask 022

if [[ $# != 2 || $EUID != 0 || $(uname -m) != x86_64 ||
      ! $1 =~ ^2023\.[0-9]+\.[0-9]{8}$ || ! $2 =~ ^[0-9a-f]{40}$ ]]; then
  echo 'Usage (root, AL2023 x86_64): install.sh <AL2023 repo release> <source revision>' >&2
  exit 2
fi
repo_release=$1 revision=$2
if [[ $(rpm -q --qf '%{VERSION}' system-release) != "$repo_release" ]]; then
  echo 'Base AMI release must match the pinned AL2023 repository release.' >&2
  exit 2
fi
source_dir=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
bundle_dir=$(dirname -- "$source_dir")
prefix=/opt/cc-connect

dnf --releasever="$repo_release" -y install nodejs22 nodejs22-npm git jq python3.12 \
  aws-cfn-bootstrap findutils util-linux shadow-utils tar gzip
useradd --system --user-group --no-create-home \
  --home-dir /var/lib/cc-connect --shell /sbin/nologin ccconnect
useradd --system --user-group --no-create-home \
  --home-dir /nonexistent --shell /sbin/nologin ccconnect-install

# Ignore npm lifecycle scripts. Fetch only locked tarballs as the unprivileged
# build user; IMDS is unavailable to this transient systemd unit.
install -d -m 0755 -o ccconnect-install -g ccconnect-install "$prefix"
install -m 0644 "$source_dir/package.json" "$source_dir/package-lock.json" "$prefix/"
systemd-run --wait --collect --pipe --uid=ccconnect-install \
  -p UMask=0022 -p NoNewPrivileges=yes -p PrivateTmp=yes \
  -p ProtectHome=yes -p ProtectSystem=strict \
  -p ReadWritePaths="$prefix" \
  -p 'IPAddressDeny=169.254.169.254/32 fd00:ec2::254/128' \
  /usr/bin/env HOME=/nonexistent /usr/bin/npm-22 ci --prefix "$prefix" \
  --cache=/tmp/npm-cache --ignore-scripts --no-audit --no-fund --include=optional \
  --registry=https://registry.npmjs.org
chown -hR root:root "$prefix"
chmod -R go-w "$prefix"
find "$prefix" -type f -perm /6000 -exec chmod a-s {} +
userdel ccconnect-install

install -d -m 0755 "$prefix/bin" "$prefix/libexec" "$prefix/examples"
# Claude's npm postinstall only places the native binary. Link the locked glibc
# binary directly so no lifecycle or runtime installer is needed.
test -x "$prefix/node_modules/@anthropic-ai/claude-code-linux-x64/claude"
ln -s ../node_modules/@anthropic-ai/claude-code-linux-x64/claude "$prefix/bin/claude"
test -x "$prefix/node_modules/.bin/codex"
install -m 0755 "$source_dir/cc-connect-agentcore-mcp.sh" "$prefix/bin/cc-connect-agentcore-mcp"
install -m 0755 "$source_dir/configure-host.sh" "$prefix/libexec/configure-host"
install -m 0755 "$source_dir/smoke-test.sh" "$prefix/libexec/smoke-test"
install -m 0644 "$source_dir/configure-agents.py" "$source_dir/cc-connect-preflight.py" \
  "$source_dir/feishu-preflight.test.py" "$prefix/libexec/"
printf '1\n' >"$prefix/libexec/feishu-secrets-v1"
install -m 0644 "$source_dir/web-search.mjs" "$source_dir/web-search.test.mjs" \
  "$source_dir/probe-web-search.mjs" "$prefix/"
install -m 0644 "$bundle_dir/examples/cc-connect.example.toml" "$bundle_dir/examples/codex.example.toml" \
  "$prefix/examples/"
install -m 0644 "$bundle_dir/versions.json" "$prefix/"
install -m 0644 "$source_dir/cc-connect.service" /etc/systemd/system/
install -d -m 0700 -o ccconnect -g ccconnect /var/lib/cc-connect

# The upstream npm wrapper would fetch a mutable asset and retry at runtime.
# Install the official release binary once, checking the committed asset hash.
cc_version=$(jq -er '."cc-connect"' "$prefix/versions.json")
cc_sha=$(jq -er '.cc_connect_linux_amd64_sha256' "$prefix/versions.json")
[[ $cc_version =~ ^[0-9]+\.[0-9]+\.[0-9]+$ && $cc_sha =~ ^[0-9a-f]{64}$ ]]
asset="cc-connect-v${cc_version}-linux-amd64"
archive=$(mktemp /var/tmp/cc-connect-release.XXXXXX)
trap 'rm -f -- "$archive"' EXIT
curl -fsSL --retry 3 --connect-timeout 10 --max-time 180 --proto '=https' --proto-redir '=https' \
  "https://github.com/chenhg5/cc-connect/releases/download/v${cc_version}/${asset}.tar.gz" \
  -o "$archive"
printf '%s  %s\n' "$cc_sha" "$archive" | sha256sum -c -
tar -xOzf "$archive" "$asset" >"$prefix/bin/cc-connect"
chmod 0755 "$prefix/bin/cc-connect"

printf '%s\n' "$revision" >"$prefix/source-revision"
printf '%s\n' "$repo_release" >"$prefix/al2023-release"
rpm -qa --qf '%{NAME} %{VERSION}-%{RELEASE}.%{ARCH}\n' | LC_ALL=C sort >"$prefix/rpm-versions.txt"
