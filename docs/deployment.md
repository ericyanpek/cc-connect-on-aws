# 部署：新实例基线

## 准备

- 本机使用 AWS CLI v2、Session Manager plugin 和短期 AWS 身份（例如 IAM Identity Center）。不要把本机 AWS、GitHub 或 Codex 凭证复制给机器人。
- 选择同一 VPC 中具备 HTTPS 出站的 IPv4 子网，优先用已有私有子网及 NAT。公网子网也可用，但须有 IPv4 公网出站能力，安全组仍为零入站。需要访问 SSM、AL2023 软件源、npm、GitHub、飞书和模型 API。
- 准备两个飞书自建 App，限制应用可用范围，只启用必要机器人权限；启用长连接及消息事件，不开放 webhook。具体见 [飞书文档](https://github.com/chenhg5/cc-connect/blob/v1.5.4/docs/feishu.md)。
- 确认 AWS 账号可使用示例中的 Bedrock 推理 profile，必要时由管理员完成 Anthropic 用途表单或模型访问开通。两个 CLI 共用 `BedrockRegion`（默认 `us-east-1`）；自定义时核对所有配置的 profile 支持该源区域，且跨区域目标未被 SCP 阻止。无需准备模型 API key。

## 1. 创建主机

```bash
aws sts get-caller-identity
# 替换 VPC/子网 ID；使用新栈名试运行，不覆盖旧栈。
aws cloudformation deploy \
  --template-file cc-connect-stack.yaml \
  --stack-name cc-connect-hardened \
  --capabilities CAPABILITY_IAM \
  --parameter-overrides VpcId=vpc-REPLACE SubnetId=subnet-REPLACE \
  --region us-east-1

INSTANCE_ID=$(aws cloudformation describe-stacks \
  --stack-name cc-connect-hardened --region us-east-1 \
  --query "Stacks[0].Outputs[?OutputKey=='InstanceId'].OutputValue" --output text)
aws ssm start-session --target "$INSTANCE_ID" --region us-east-1
```

实例使用 AL2023 x86_64、系统包仓库的 Node 22。npm 安装过程用非 root 用户且不允许访问 IMDS，最终软件目录由 root 持有。CloudFormation 把限定 Bedrock 权限的实例 profile 绑定到 EC2；服务通过 IMDSv2 获取 AWS 临时凭证，自动刷新。初始化创建系统服务和 `/var/lib/cc-connect`，但不会启动机器人。进入 SSM 后先执行 `sudo cloud-init status --wait`，查 `/var/log/cc-connect-userdata.log` 确认初始化成功；CloudFormation `CREATE_COMPLETE` 不代表 UserData 执行成功。

## 2. 配置双机器人

通过 SSM 取得与已部署模板一致的 Git checkout。以下命令仅用于新主机；已有配置先备份再合并：

```bash
ROBOT_HOME=/var/lib/cc-connect
sudo install -m 0600 -o ccconnect -g ccconnect examples/cc-connect.example.toml "$ROBOT_HOME/.cc-connect/config.toml"
sudo install -m 0600 -o ccconnect -g ccconnect examples/codex.example.toml "$ROBOT_HOME/.cc-connect/agents/codex/config.toml"
sudoedit "$ROBOT_HOME/.cc-connect/config.toml"
```

- 填两个 App 的 `app_id`、`app_secret` 和各自所属 App 的 `allow_from` 私聊用户 `open_id`。新应用可通过飞书按 App 查询用户 ID；不要临时开启 `*`。不开 `admin_from`；运维继续走 SSM。
- 不配置 `/etc/cc-connect.env`、`AWS_BEARER_TOKEN_BEDROCK` 或 AWS 访问密钥。systemd 从 `BedrockRegion` 设置 AWS region，屏蔽共享 AWS profile 和继承的静态凭证。不要把旧 API key 或 endpoint 覆盖带入 Claude settings、Codex `.env` 或 cc-connect provider。
- 两个 project 的默认模型分别在活跃 provider 中维护。Claude provider 通过 `CLAUDE_CODE_USE_BEDROCK=1` 启用 Invoke API；Codex 在独立 `CODEX_HOME` 使用 `amazon-bedrock-runtime`（Responses API）。不需运行任何 `login`，也不读取桌面 `~/.codex`。新增 profile 时同步更新模板中对应的 IAM 资源和底层模型；只改菜单不会获得权限。

## 3. 私聊验证

```bash
# 在 EC2 上以服务用户与干净环境检查身份；用实际 BedrockRegion 替换下方默认值。
sudo -u ccconnect env -i HOME=/var/lib/cc-connect PATH=/usr/local/bin:/usr/bin:/bin \
  AWS_CONFIG_FILE=/dev/null AWS_SHARED_CREDENTIALS_FILE=/dev/null \
  aws sts get-caller-identity --region us-east-1 --query Arn --output text

sudo systemctl enable --now cc-connect.service
sudo systemctl status cc-connect --no-pager
```

STS 应返回该实例角色的 `assumed-role` ARN。它不验证推理权限；仍需让两个机器人各发一次真实请求。

1. 保持 `allow_chat = "deny-all-groups"`，先在两个机器人各自的私聊中发 `/whoami`，确认用户 ID，并分别记录私聊的 `Chat ID`。初始配置下用 `/model switch <alias>` 文本命令，不依赖卡片回调。
2. 如要保留 `/model` 按钮，仅把各 App 的 `allow_chat` 改成它自己的**私聊** Chat ID，并在飞书为该 App 配置长连接的卡片回调；重启服务。不要填群 ID。按钮无响应先复核 Chat ID 和订阅，不要放宽到 `*`。
3. 验证两个 App 的模型推理、私聊 `/model`、历史会话（如迁移）及确实需要的 MCP。安全验收见[加固说明](security.md#上线验收)。

排错用 `sudo journalctl -u cc-connect` 和 `/var/lib/cc-connect/.cc-connect/logs/cc-connect.log`；只分享脱敏摘要。
