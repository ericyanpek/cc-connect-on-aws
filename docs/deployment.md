# 部署：先构建一次 AMI，再部署实例

## 准备

- 本机使用 AWS CLI v2、Session Manager plugin 和短期 AWS 身份（例如 IAM Identity Center）。不要把本机 AWS、GitHub 或 Codex 凭证复制给机器人。
- 准备同区的私有 S3 发布桶（默认加密可用 SSE-S3）和已有 VPC/IPv4 子网。构建需要 HTTPS 出站访问 Image Builder、SSM、S3、AL2023 软件源、npm 和 GitHub；运行实例首启不访问软件源，只需访问 CloudFormation、SSM、Bedrock、AgentCore（启用时）和飞书。建议用已有私有子网和 NAT；公网子网需要能自动分配公网 IPv4。两个栈均不开放入站。
- 准备两个飞书自建 App，限制应用可用范围，只启用必要机器人权限；启用长连接及消息事件，不开放 webhook。具体见 [飞书文档](https://github.com/chenhg5/cc-connect/blob/v1.5.4/docs/feishu.md)。
- 确认 AWS 账号可使用示例中的 Bedrock 推理 profile，必要时由管理员完成 Anthropic 用途表单或模型访问开通。两个 CLI 共用 `BedrockRegion`（默认 `us-east-1`）；自定义时核对所有配置的 profile 支持该源区域，且跨区域目标未被 SCP 阻止。无需准备模型 API key。

## 1. 构建一个版本化 AMI

已另有通过验收的同区 cc-connect AMI 时，可直接进入第 2 步。否则，从已审核、已提交的 Git revision 打包，避免把本地文件、配置或凭证带入镜像。构建耗时数十分钟，可能产生临时 EC2 和快照费用。`BaseAmiId` 必须是同区的 AWS 官方 AL2023 x86_64 标准镜像；下面用已核对的 AL2023 快照作示例，不解析 `latest`。

```bash
REGION=us-east-1
VPC_ID=vpc-REPLACE
SUBNET_ID=subnet-REPLACE
BUNDLE_BUCKET=REPLACE-WITH-PRIVATE-RELEASE-BUCKET
RELEASE=1.0.0                      # 换 base AMI/代码时递增，不覆写旧版本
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

AMI_ID=$(aws cloudformation describe-stacks --stack-name cc-connect-image --region "$REGION" \
  --query "Stacks[0].Outputs[?OutputKey=='AmiId'].OutputValue | [0]" --output text)
```

首次创建 Image Builder 资源的部署身份可能需要 `iam:CreateServiceLinkedRole`（`imagebuilder.amazonaws.com`）。构建角色独立，能读校验过的发布对象，不带推理和搜索权限。构建把系统包限制在指定 AL2023 仓库快照，使用 npm 锁文件和官方 cc-connect 发布包的 SHA-256；镜像中不含 AWS/飞书凭证、源实例会话或运行配置。Image Builder 会在构建实例及新 AMI 上检查 CLI 版本、unit、安全文件属性及离线 MCP 测试，通过后输出私有 `AmiId`。失败先查栈事件和 Image Builder 的 CloudWatch build/test 日志。

同一账号与区域可反复使用已验收的 `AmiId`。不同账号或区域可用同一 Git revision、同一 AL2023 仓库快照和对应区域的官方 base AMI 重新构建；这个栈不跨账号分发或公开镜像。

## 2. 从明确的 AMI ID 部署新主机

使用新栈名和测试用的飞书 App 先验收，不覆盖现有栈。`AgentCoreWebSearchRegion` 独立于 EC2 和模型推理区域，默认 `us-east-1`；允许 `us-east-1`、`us-east-2`、`us-west-2`、`ap-southeast-2`、`ap-northeast-1` 和 `eu-west-1`。不需要搜索时用 `EnableAgentCoreWebSearch=false`。

```bash
aws cloudformation deploy \
  --template-file cc-connect-stack.yaml \
  --stack-name cc-connect-hardened \
  --capabilities CAPABILITY_IAM --region "$REGION" \
  --parameter-overrides "VpcId=$VPC_ID" "SubnetId=$SUBNET_ID" "AmiId=$AMI_ID" \
    BedrockRegion=us-east-1 EnableAgentCoreWebSearch=true AgentCoreWebSearchRegion=us-east-1

INSTANCE_ID=$(aws cloudformation describe-stacks \
  --stack-name cc-connect-hardened --region "$REGION" \
  --query "Stacks[0].Outputs[?OutputKey=='InstanceId'].OutputValue" --output text)
aws ssm start-session --target "$INSTANCE_ID" --region "$REGION"
```

CloudFormation 给实例绑定角色；Bedrock Runtime 和 AgentCore Web Search 使用 IMDSv2 的短期凭证。首启只写参数和配置示例，不装包，不访问搜索/模型，也不启动机器人；成功后由 `cfn-signal` 回报。`CREATE_COMPLETE` 确认首启配置完成，**不代表两个机器人或模型 API 已验收**。必要时看 `sudo cloud-init status --wait`、`/var/log/cc-connect-userdata.log` 和 CloudFormation 栈事件。

## 3. 配置双机器人

AMI 首启已把示例写入服务目录，勿覆盖 Codex 的 `config.toml`，否则会丢失自动添加的 MCP。经 SSM 编辑双机器人配置：

```bash
sudoedit /var/lib/cc-connect/.cc-connect/config.toml
```

- 填两个 App 的 `app_id`、`app_secret` 和各自所属 App 的 `allow_from` 私聊用户 `open_id`。新应用可通过飞书按 App 查询用户 ID；不要临时开启 `*`。不开 `admin_from`；运维继续走 SSM。
- 不配置 `/etc/cc-connect.env`、`AWS_BEARER_TOKEN_BEDROCK` 或 AWS 访问密钥。首启生成的 `/etc/cc-connect/runtime.env` 只保存 `BedrockRegion`。systemd 屏蔽共享 AWS profile 和继承的静态凭证。不要把旧 API key 或 endpoint 覆盖带入 Claude settings、Codex `.env` 或 cc-connect provider。
- 两个 project 的默认模型分别在活跃 provider 中维护。Claude provider 通过 `CLAUDE_CODE_USE_BEDROCK=1` 启用 Invoke API；Codex 在独立 `CODEX_HOME` 使用 `amazon-bedrock-runtime`（Responses API）。不需运行任何 `login`，也不读取桌面 `~/.codex`。新增 profile 时同步更新模板中对应的 IAM 资源和底层模型；只改菜单不会获得权限。

## 4. 验收

```bash
# 在 EC2 上以服务用户与干净环境检查身份；用实际 BedrockRegion 替换下方默认值。
sudo -u ccconnect env -i HOME=/var/lib/cc-connect PATH=/usr/local/bin:/usr/bin:/bin \
  AWS_CONFIG_FILE=/dev/null AWS_SHARED_CREDENTIALS_FILE=/dev/null \
  aws sts get-caller-identity --region us-east-1 --query Arn --output text

# 开启搜索时：把区域换成实际 AgentCoreWebSearchRegion。会发一条固定的公开查询。
sudo -u ccconnect env -i HOME=/var/lib/cc-connect PATH=/usr/bin:/bin \
  /usr/bin/node-22 /opt/cc-connect/probe-web-search.mjs us-east-1

sudo systemctl enable --now cc-connect.service
sudo systemctl status cc-connect --no-pager
```

STS 应返回该实例角色的 `assumed-role` ARN。搜索探针应返回 AWS request ID 和非零 `resultCount`；它验证工具到 AgentCore 的真实调用，不验证 cc-connect 对两个客户端的接入。

1. 保持 `allow_chat = "deny-all-groups"`，先在两个机器人各自的私聊中发 `/whoami`，确认用户 ID，并分别记录私聊的 `Chat ID`。初始配置下用 `/model switch <alias>` 文本命令，不依赖卡片回调。
2. 如要保留 `/model` 按钮，仅把各 App 的 `allow_chat` 改成它自己的**私聊** Chat ID，并在飞书为该 App 配置长连接的卡片回调；重启服务。不要填群 ID。按钮无响应先复核 Chat ID 和订阅，不要放宽到 `*`。
3. 给两个测试 App 分别发普通消息验证模型推理，再发「用 AgentCore 的 `web_search` 搜索 EC2 Image Builder 用户指南，列出引用链接」，核对两个回复均实际走搜索工具并含公开来源。如果 Claude Code 弹出权限确认，只批准所需的搜索工具。关闭时应没有托管搜索工具，普通模型推理仍可用。安全验收见[加固说明](security.md#上线验收)。

更换 AMI 会替换实例和根卷。保留上一个已验收的 AMI，并按[运维说明](operations.md#升级轮换和恢复)备份、验证回滚和切流；不要指望 CloudFormation 在旧根卷上保留状态。

排错用 `sudo journalctl -u cc-connect` 和 `/var/lib/cc-connect/.cc-connect/logs/cc-connect.log`；只分享脱敏摘要。
