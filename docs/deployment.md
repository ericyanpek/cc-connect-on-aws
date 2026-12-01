# 部署：准备飞书凭证 → 构建或复用 AMI → 启动机器人

## 准备

- 本机使用 AWS CLI v2、Session Manager plugin 和短期 AWS 身份（例如 IAM Identity Center）。不要把本机 AWS、GitHub 或 Codex 凭证复制给机器人。
- 准备同区的私有 S3 发布桶（默认加密可用 SSE-S3）和已有 VPC/IPv4 子网。构建需要经 HTTPS 访问 Image Builder、SSM、S3、AL2023 软件源、npm 和 GitHub。运行实例不访问软件源，需访问 CloudFormation、SSM、Secrets Manager、Bedrock、AgentCore（启用时）和飞书。建议已有私有子网加 NAT；若使用自动分配公网 IPv4 的子网，仍不开放任何入站端口。
- 创建两个飞书自建 App，分别给 Claude Code 和 Codex。启用机器人、限制应用可用范围，只授予接收私聊和发送机器人消息所需权限（发文件、卡片按需另加）。使用 WebSocket 长连接，只需要 App ID 和 App Secret，不需要 Webhook URL、Encrypt Key 或 Verification Token。不要使用上游 `cc-connect feishu setup/bind` 在主机上写入明文配置。
- 确认 AWS 账号可使用示例中的 Bedrock 推理 profile，必要时由管理员完成 Anthropic 用途表单或模型访问开通。两个 CLI 共用 `BedrockRegion`（默认 `us-east-1`）；自定义时核对所有配置的 profile 支持该源区域，且跨区域目标未被 SCP 阻止。无需准备模型 API key。

## 1. 准备两个 App Secret 和 `open_id`

这一步可与 AMI 构建并行。每个环境一个凭证栈，两条 Secret 都为空；只在首次录入或轮换时写值。测试、生产各用自己的 Apps 和 Secrets。

```bash
REGION=us-east-1
SECRET_STACK=cc-connect-feishu-secrets
WORKLOAD_STACK=cc-connect-hardened

stack_output() {
  aws cloudformation describe-stacks --region "$REGION" --stack-name "$1" \
    --query "Stacks[0].Outputs[?OutputKey=='$2'].OutputValue | [0]" --output text
}

aws cloudformation deploy --template-file feishu-secrets-stack.yaml \
  --stack-name "$SECRET_STACK" --region "$REGION"

CLAUDE_SECRET_ARN=$(stack_output "$SECRET_STACK" ClaudeFeishuAppSecretArn)
CODEX_SECRET_ARN=$(stack_output "$SECRET_STACK" CodexFeishuAppSecretArn)
```

在本机交互终端执行下面两条命令（粘贴时不回显），或在 Secrets Manager 控制台分别设置为 **Plaintext**。填飞书「凭据与基础信息」里的原始 **App Secret**，不要加 JSON、键名或引号。

```bash
bash scripts/set-feishu-secret.sh "$REGION" "$CLAUDE_SECRET_ARN"
bash scripts/set-feishu-secret.sh "$REGION" "$CODEX_SECRET_ARN"
```

部署身份需要建 Secret 及读栈输出的权限；录入者需要两条 Secret 的 `secretsmanager:PutSecretValue`。已有各自独立的 Secret 可跳过建栈，设置对应的完整 ARN（含尾部六位），要求与 EC2 同账号同 Region、使用 `aws/secretsmanager` 加密且有 `AWSCURRENT`。需要客户管理 KMS key 的环境应另行审查 key policy 和 `kms:Decrypt` 权限，本模板不默认授权。

分别记录两个 App 的 `cli_…`，并在**每个 App** 下取得获授权用户的 `ou_…`。可由有权限的飞书管理员在对应 App 的 API 调试台按用户查询，例如 [`contact/v3/users/batch_get_id`](https://open.feishu.cn/document/server-docs/contact-v3/user/batch_get_id)（`user_id_type=open_id`，需相应通讯录权限和可见范围）。同一个人在两个 App 下的 `open_id` 不同，不要复制复用、使用 `user_id` 或临时开 `*`。首次部署不用准备 Chat ID。

## 2. 构建一个版本化 AMI

已有包含 **Feishu Secrets Manager 启动逻辑**且通过验收的同区 AMI，可直接进入第 3 步。旧分支构建的 AMI 不兼容。否则，从已审核、已提交的 Git revision 打包，避免把工作区配置或凭证带进镜像。构建耗时数十分钟，可能产生临时 EC2 和快照费用。`BaseAmiId` 必须是同区的 AWS 官方 AL2023 x86_64 标准镜像；下面以指定快照为例，不解析 `latest`。

```bash
VPC_ID=vpc-REPLACE
SUBNET_ID=subnet-REPLACE
BUNDLE_BUCKET=REPLACE-WITH-PRIVATE-RELEASE-BUCKET
RELEASE=1.1.0                      # 换 base AMI/代码时递增，不覆写旧版本
AL_RELEASE=2023.12.20261127
BASE_AMI=$(aws ec2 describe-images --region "$REGION" --owners amazon \
  --filters "Name=name,Values=al2023-ami-${AL_RELEASE}.0-kernel-6.1-x86_64" \
  --query 'Images[0].ImageId' --output text)
# 确认返回唯一的 ami-...；找不到时，从该 Region 选定另一版并同步 AL_RELEASE。

REV=$(git rev-parse HEAD)
BUNDLE="cc-connect-${REV}.tar.gz"
KEY="cc-connect/releases/${RELEASE}/${REV}/bundle.tar.gz"
git archive --format=tar.gz --output="$BUNDLE" "$REV" image \
  versions.json examples/cc-connect.example.toml examples/codex.example.toml
SHA256=$(shasum -a 256 "$BUNDLE" | awk '{print $1}')
aws s3 cp "$BUNDLE" "s3://${BUNDLE_BUCKET}/${KEY}" --sse AES256 --region "$REGION"

aws cloudformation deploy --template-file image-builder-stack.yaml \
  --stack-name cc-connect-image \
  --capabilities CAPABILITY_IAM --region "$REGION" \
  --parameter-overrides "VpcId=$VPC_ID" "SubnetId=$SUBNET_ID" \
    "BaseAmiId=$BASE_AMI" "Al2023Release=$AL_RELEASE" "ReleaseVersion=$RELEASE" \
    "SourceRevision=$REV" "BundleBucket=$BUNDLE_BUCKET" "BundleKey=$KEY" "BundleSha256=$SHA256"

AMI_ID=$(stack_output cc-connect-image AmiId)
```

首次创建 Image Builder 资源的部署身份可能需要 `iam:CreateServiceLinkedRole`（`imagebuilder.amazonaws.com`）。构建角色能读校验过的发布对象，不带飞书 Secret、推理或搜索权限。系统包固定到指定 AL2023 快照，CLI 用 npm 锁文件，cc-connect 官方二进制校验 SHA-256。Image Builder 在构建实例及新 AMI 上检查 CLI、unit、文件属性，并用假值测试飞书配置和搜索 MCP；通过后输出私有 `AmiId`。失败先查栈事件和 Image Builder 的 CloudWatch build/test 日志。

同一账号与区域可反复使用已验收的 `AmiId`。不同账号或区域可用同一 Git revision、同一 AL2023 仓库快照和对应区域的官方 base AMI 重新构建；这个栈不跨账号分发或公开镜像。

## 3. 部署 EC2 并启动服务

使用新栈名和测试 App 先验收。AMI 已有时直接设置 `AMI_ID`、`VPC_ID`、`SUBNET_ID`。部署前可仅用 Secret 元数据确认两条都已录入（需要 `secretsmanager:DescribeSecret`，不取明文）。

```bash
CLAUDE_APP_ID=cli_REPLACE_CLAUDE
CLAUDE_OPEN_ID=ou_REPLACE_CLAUDE
CODEX_APP_ID=cli_REPLACE_CODEX
CODEX_OPEN_ID=ou_REPLACE_CODEX

secret_ready() {
  local current
  current=$(aws secretsmanager describe-secret --region "$REGION" --secret-id "$1" \
    --query "contains(VersionIdsToStages.*[] || \`[]\`, 'AWSCURRENT')" --output text) || return 1
  if [[ "$current" != True && "$current" != true ]]; then
    printf 'Secret 尚未录入 AWSCURRENT：%s\n' "$1" >&2
    return 1
  fi
}

secret_ready "$CLAUDE_SECRET_ARN" && secret_ready "$CODEX_SECRET_ARN" && \
  aws cloudformation deploy \
  --template-file cc-connect-stack.yaml \
  --stack-name "$WORKLOAD_STACK" \
  --capabilities CAPABILITY_IAM --region "$REGION" \
  --parameter-overrides "VpcId=$VPC_ID" "SubnetId=$SUBNET_ID" "AmiId=$AMI_ID" \
    "ClaudeFeishuAppId=$CLAUDE_APP_ID" "ClaudeFeishuAppSecretArn=$CLAUDE_SECRET_ARN" \
    "ClaudeFeishuAllowedOpenId=$CLAUDE_OPEN_ID" \
    "CodexFeishuAppId=$CODEX_APP_ID" "CodexFeishuAppSecretArn=$CODEX_SECRET_ARN" \
    "CodexFeishuAllowedOpenId=$CODEX_OPEN_ID"

INSTANCE_ID=$(stack_output "$WORKLOAD_STACK" InstanceId)
ASSOCIATION_ID=$(stack_output "$WORKLOAD_STACK" HostAssociationId)
```

`BedrockRegion`、`AgentCoreWebSearchRegion` 均默认 `us-east-1`，可独立于 EC2 Region。搜索默认启用，不需要时用 `EnableAgentCoreWebSearch=false`。私聊卡片参数 `ClaudeFeishuPrivateChatId`、`CodexFeishuPrivateChatId` 初次留空：仅指定用户可私聊，群聊拒绝，使用文字命令。

CloudFormation 在首启确认 AMI 兼容；随后等待 SSM State Manager 应用参数和启动服务（部署身份需要管理该 Association 的权限）。非 root 服务用实例角色取两个 `AWSCURRENT`，只在 `/run/cc-connect/` 生成临时配置。无需登录 EC2 编辑 TOML，也不在首启安装任何软件。`CREATE_COMPLETE` 说明服务已启动，**不代表**飞书凭证配对、订阅、模型或搜索已经端到端打通。

分别回到飞书开放平台「事件与回调」选择**使用长连接接收事件**，添加 `im.message.receive_v1`，发布版本并确认应用可用范围。如果平台要求检测到在线连接才能保存，这一步放在 EC2 启动之后。已有已发布的订阅则无需重配。参阅[上游飞书指南](https://github.com/chenhg5/cc-connect/blob/v1.5.4/docs/feishu.md)，跳过它的主机凭证配置步骤。

## 4. 验收

```bash
# 只有诊断时需要打开 SSM 会话
aws ssm start-session --target "$INSTANCE_ID" --region "$REGION"
sudo systemctl status cc-connect --no-pager

# 在 EC2 上以服务用户与干净环境检查身份；用实际 BedrockRegion 替换下方默认值。
sudo -u ccconnect env -i HOME=/var/lib/cc-connect PATH=/usr/local/bin:/usr/bin:/bin \
  AWS_CONFIG_FILE=/dev/null AWS_SHARED_CREDENTIALS_FILE=/dev/null \
  aws sts get-caller-identity --region us-east-1 --query Arn --output text

# 开启搜索时：把区域换成实际 AgentCoreWebSearchRegion。会发一条固定的公开查询。
sudo -u ccconnect env -i HOME=/var/lib/cc-connect PATH=/usr/bin:/bin \
  /usr/bin/node-22 /opt/cc-connect/probe-web-search.mjs us-east-1
```

STS 应返回该实例角色的 `assumed-role` ARN。搜索探针应返回 AWS request ID 和非零 `resultCount`；它验证工具到 AgentCore 的真实调用，不验证 cc-connect 对两个客户端的接入。

1. 先在两个机器人各自的私聊中发 `/whoami`、`/model`，核对用户 ID 和模型列表。用 `/model switch <alias>` 文本命令不依赖卡片回调。
2. 如需按钮，从各自私聊的 `/whoami` 记录 `Chat ID`，给该 App 配置长连接的卡片回调（`card.action.trigger`）并发布；再更新栈对应的 `ClaudeFeishuPrivateChatId` 或 `CodexFeishuPrivateChatId`。State Manager 自动重启服务。群聊 ID 也以 `oc_` 开头，模板无法按前缀区分；不要填群 ID、加群或授予群消息权限。
3. 给两个测试 App 分别发普通消息验证模型推理，再发「用 AgentCore 的 `web_search` 搜索 EC2 Image Builder 用户指南，列出引用链接」，核对两个回复均实际走搜索工具并含公开来源。如果 Claude Code 弹出权限确认，只批准所需的搜索工具。关闭时应没有托管搜索工具，普通模型推理仍可用。安全验收见[加固说明](security.md#上线验收)。

更换 AMI 会替换实例和根卷。保留上一个已验收的 AMI，并按[运维说明](operations.md#升级轮换和恢复)备份、验证回滚和切流；不要指望 CloudFormation 在旧根卷上保留状态。

排错顺序：CloudFormation 栈事件 → SSM Association 执行记录 → `sudo journalctl -u cc-connect`。AMI 不兼容则看 `/var/log/cc-connect-userdata.log`；提示缺少 `AWSCURRENT` 先完成第 1 步；服务正常但机器人无响应时检查 App ID 与 Secret 配对、权限、订阅和各自的 `open_id`。只分享脱敏摘要，不输出 `/run/cc-connect/config.toml`。
