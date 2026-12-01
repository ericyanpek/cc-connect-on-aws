#!/usr/bin/env bash
# Operator-only: store a Feishu App Secret without putting its value in shell history or argv.
set +x
set -euo pipefail

if [[ $# != 2 || ! $1 =~ ^[a-z]{2}(-[a-z]+)+-[0-9]+$ || ! -t 0 || ! -t 2 ]]; then
  echo 'Usage from an interactive terminal: bash scripts/set-feishu-secret.sh <region> <full-secret-arn>' >&2
  exit 2
fi
arn_re="^arn:[a-z][a-z0-9-]*:secretsmanager:$1:[0-9]{12}:secret:[A-Za-z0-9/_+=.@-]+-[A-Za-z0-9]{6}$"
if [[ ! $2 =~ $arn_re ]]; then
  echo 'Pass the full Secrets Manager ARN in the specified Region.' >&2
  exit 2
fi
if [[ $(command aws configure get cli_history) == enabled ]]; then
  echo 'AWS CLI history is enabled. Use the Secrets Manager console to set the value.' >&2
  exit 2
fi
unset cc_secret_input
printf 'Paste the original Feishu App Secret (hidden), then press Enter: ' >&2
IFS= read -rs cc_secret_input || exit 1
printf '\n' >&2
if (( ${#cc_secret_input} > 512 )) || [[ ! $cc_secret_input =~ ^[!-~]+$ ||
      $cc_secret_input == *\$\{* ||
      $cc_secret_input == *REPLACE_* || $cc_secret_input == \{* ||
      $cc_secret_input == \[* || $cc_secret_input == \"* ]]; then
  echo 'Enter only the original App Secret, without whitespace, quotes or a JSON wrapper.' >&2
  exit 2
fi
if ! printf '%s' "$cc_secret_input" | AWS_CLI_AUTO_PROMPT=off command aws secretsmanager put-secret-value \
  --region "$1" --secret-id "$2" --secret-string file:///dev/stdin \
  --query VersionId --output text --no-cli-pager 2>/dev/null; then
  echo 'Could not store App Secret. Check the ARN, AWS identity and secretsmanager:PutSecretValue permission.' >&2
  exit 1
fi
