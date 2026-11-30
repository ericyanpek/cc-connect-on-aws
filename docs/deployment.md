# 部署：新实例基线

## 准备

- 本机使用 AWS CLI v2、Session Manager plugin 和短期 AWS 身份（例如 IAM Identity Center）。不要把本机 AWS、GitHub 或 Codex 凭证复制给机器人。
- 选择同一 VPC 中具备 HTTPS 出站的 IPv4 子网，优先用已有私有子网及 NAT。公网子网也可用，但须有 IPv4 公网出站能力，安全组仍为零入站。需要访问 SSM、AL2023 软件源、npm、GitHub、飞书和模型 API。
- 准备两个飞书自建 App，限制应用可用范围，只启用必要机器人权限；启用长连接及消息事件，不开放 webhook。具体见 [飞书文档](https://github.com/chenhg5/cc-connect/blob/v1.5.4/docs/feishu.md)。
- 准备受限、可轮换的两份模型凭证及对应模型访问权限。示例中 Claude 使用 Bedrock `us-east-1`，Codex 使用 Mantle `us-west-2`。本模板不从 Parameter Store 取密钥，也不让机器人使用 EC2 实例角色。已有依赖实例角色的机器请先看[迁移说明](security.md#现有主机迁移)。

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

实例使用 AL2023 x86_64、系统包仓库的 Node 22。npm 安装过程用非 root 用户，最终软件目录由 root 持有。初始化创建系统服务和 `/var/lib/cc-connect`，但不会启动机器人。进入 SSM 后先执行 `sudo cloud-init status --wait`，查 `/var/log/cc-connect-userdata.log` 确认初始化成功；CloudFormation `CREATE_COMPLETE` 不代表 UserData 执行成功。

## 2. 配置双机器人

通过 SSM 取得与已部署模板一致的 Git checkout。以下命令仅用于新主机；已有配置先备份再合并：

```bash
ROBOT_HOME=/var/lib/cc-connect
sudo install -m 0600 -o ccconnect -g ccconnect examples/cc-connect.example.toml "$ROBOT_HOME/.cc-connect/config.toml"
sudo install -m 0600 -o ccconnect -g ccconnect examples/codex.example.toml "$ROBOT_HOME/.cc-connect/agents/codex/config.toml"
sudo install -m 0600 -o root -g root examples/cc-connect.env.example /etc/cc-connect.env
sudoedit "$ROBOT_HOME/.cc-connect/config.toml" /etc/cc-connect.env
```

- 填两个 App 的 `app_id`、`app_secret` 和各自所属 App 的 `allow_from` 私聊用户 `open_id`。新应用可通过飞书按 App 查询用户 ID；不要临时开启 `*`。不开 `admin_from`；运维继续走 SSM。
- `/etc/cc-connect.env` 写入两份专用模型凭证，使用 `NAME=value`。不要通过命令参数、UserData 或 Run Command 传入密钥。该文件只给 systemd 读取，不导入交互 shell。短期凭证要在到期前轮换。
- 两个 project 的默认模型分别在活跃 provider 中维护。Codex 的 Mantle endpoint 和凭证变量名在独立 `CODEX_HOME` 配置；不需要 `codex login`，不接触桌面 `~/.codex`。

## 3. 私聊验证

```bash
sudo systemctl enable --now cc-connect.service
sudo systemctl status cc-connect --no-pager
```

1. 保持 `allow_chat = "deny-all-groups"`，先在两个机器人各自的私聊中发 `/whoami`，确认用户 ID，并分别记录私聊的 `Chat ID`。初始配置下用 `/model switch <alias>` 文本命令，不依赖卡片回调。
2. 如要保留 `/model` 按钮，仅把各 App 的 `allow_chat` 改成它自己的**私聊** Chat ID，并在飞书为该 App 配置长连接的卡片回调；重启服务。不要填群 ID。按钮无响应先复核 Chat ID 和订阅，不要放宽到 `*`。
3. 验证两个 App 的模型推理、私聊 `/model`、历史会话（如迁移）及确实需要的 MCP。安全验收见[加固说明](security.md#上线验收)。

排错用 `sudo journalctl -u cc-connect` 和 `/var/lib/cc-connect/.cc-connect/logs/cc-connect.log`；只分享脱敏摘要。
