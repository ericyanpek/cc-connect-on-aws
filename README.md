# cc-connect on AWS

在 EC2 上运行 [cc-connect](https://github.com/chenhg5/cc-connect)，通过两个飞书机器人分别使用 Claude Code 和 Codex。本机使用已有 AWS CLI 凭证，通过 Systems Manager（SSM）部署和维护；EC2 安全组无需开放入站端口。

这是个人实验项目。仓库提供可复用的固定版本 AMI、飞书 Secrets Manager 凭证栈和 EC2 运行栈。每个环境只需录入一次两个飞书 App Secret；其余配置由 CloudFormation 应用，Bedrock 调用不需要 API key。

<table align="center">
  <tr>
    <td align="center"><img src="docs/images/demo-feishu-chat-empty.gif" width="300" alt="通过飞书 Bot 与 Claude Code 交互" /></td>
    <td align="center"><img src="docs/images/demo-feishu-chat-keyboard.gif" width="300" alt="用 /model 卡片在 Bedrock 模型间切换" /></td>
  </tr>
  <tr>
    <td align="center"><sub>飞书里跟 Claude Code 对话</sub></td>
    <td align="center"><sub>用 cc-connect 自带的 <code>/model</code> 卡片切换 Bedrock 模型<br/>可选模型与别名在活跃 provider 中配置</sub></td>
  </tr>
</table>

演示录制于早期版本，展示飞书对话和模型切换流程；实际模型列表以当前配置为准。

- 两个飞书 App 分别连接 Claude Code 和 Codex，均直连 Bedrock Runtime：Claude Code 使用 Invoke API，Codex 使用 OpenAI 兼容的 Responses API。
- 飞书使用 WebSocket 长连接，无需向 EC2 开放入站端口或配置入站 Webhook。
- 飞书 App ID、各 App 的允许用户 `open_id`、可选私聊 `chat_id` 都是 CloudFormation 参数；App Secret 只存 Secrets Manager。默认仅允许指定用户私聊，卡片按需开启。整机运维通过 SSM。
- 服务运行在专用非 sudo 用户下，不读取桌面 Codex 状态。两个 CLI 通过 IMDSv2 获取 EC2 实例角色的临时凭证并签名请求，无需 CLI 登录或长期密钥。
- AgentCore Web Search 默认启用，同一个本地 MCP 注册给两个机器人，沿用实例角色。无需搜索 API key、额外 Gateway 或一个自建 AgentCore Runtime。
- 可以在移动端阅读资料、维护代码、运行工具；项目文件保存在 EC2 的工作目录中。

## 架构

一个 cc-connect 进程可以运行多个 project。本仓库示例中，每个 project 对应一个 agent 和一个飞书 App，分别维护模型、管理员和访问名单。两个 agent 可以访问同一项目目录，Codex 的配置与会话状态使用独立 home。

```mermaid
flowchart LR
    User[飞书用户] --> Feishu[两个飞书 App]
    Feishu <-->|出站 WebSocket| CC[EC2 / cc-connect]
    CC --> Claude[Claude Code]
    CC --> Codex[Codex / 独立 CODEX_HOME]
    Claude -->|Invoke API| Bedrock[Amazon Bedrock Runtime]
    Codex -->|Responses API| Bedrock
    Claude --> MCP[本机 Web Search MCP]
    Codex --> MCP
    MCP -->|InvokeWebSearch| Search[AgentCore Web Search]
    Role[EC2 实例角色] -->|IMDSv2 临时凭证| CC
    Role -->|IMDSv2 临时凭证| MCP
    CC -->|启动时读取两条 Secret| Secrets[AWS Secrets Manager]
    CFN[CloudFormation 参数] --> SSM
    Local[本机 AWS CLI] --> SSM[Systems Manager]
    SSM --> Host[EC2 运维用户]
    Host -->|维护 systemd 服务| CC
```

## 版本基线

旧组合于 **2026-09-30** 完成集成验证，**2026-10-12** 复核了旧部署的版本和服务状态。新镜像基线固定到含卡片鉴权修复的 `1.5.4`，并使用 npm 锁文件和指定的 AL2023 仓库快照。此 AMI 方案仍需按部署说明完成 AWS/飞书端到端验收。版本记录见 [versions.json](versions.json)。

| 组件 | 版本 |
|---|---|
| cc-connect | 官方 Linux AMD64 发布包 `1.5.4`，校验 SHA-256 |
| Claude Code | `2.1.285` |
| Codex | `0.159.2` |
| Node.js | `22.x` |

AMI 用官方 `/opt/cc-connect/bin/cc-connect` 二进制，不需要编译。运行栈首启不执行 `dnf`、`npm` 或软件下载。

## 使用

### 先决条件

- 本机已安装 AWS CLI v2 和 Session Manager plugin，`aws sts get-caller-identity` 能确认身份。
- EC2 子网具备访问 SSM、CloudFormation、Secrets Manager、飞书和 AWS API 的 HTTPS 出站。只有 AMI 构建需要访问软件源、npm 和 GitHub。
- 账号在 `BedrockRegion`（默认 `us-east-1`）可用配置中的推理 profile，且 SCP 未阻断跨区域推理。实例角色和推理权限由模板创建。
- 创建两个飞书应用并启用机器人，准备各自的 App ID、App Secret 和授权用户 `open_id`。新 App 的长连接订阅可在 EC2 启动后保存并发布。

### 部署入口

1. 按[部署说明](docs/deployment.md)创建两条 Secrets Manager 槽位，各录入一次 App Secret。已符合要求的两条 Secret 可直接复用。
2. 构建或复用已验收、支持该功能的同区 AMI。用 `AmiId`、两组 App ID、Secret ARN 和 `open_id` 部署 EC2；SSM 自动配置并启动服务。
3. 在飞书完成长连接事件订阅，再对两个机器人分别测试 `/whoami`、`/model`、一次模型调用和一次 AgentCore 搜索。后续更改白名单更新栈，轮换 Secret 只需写入新值并重启服务。

无需登录 EC2 编辑凭证或白名单。已有环境先看[迁移说明](docs/security.md#现有主机迁移)。新栈默认 `EnableAgentCoreWebSearch=true`；设为 `false` 则既不注册 MCP，也不授权。`AgentCoreWebSearchRegion` 默认 `us-east-1`，可独立于 EC2 和 `BedrockRegion`。全局注册只作用于机器人服务用户。

### 在飞书中试用

分别给两个机器人发送以下消息，确认身份、模型列表和实际调用：

```text
/whoami
/model
hi
用 AgentCore 的 web_search 查找 EC2 Image Builder 用户指南，并列出引用链接。
```

配置各自的私聊 Chat ID 后可用 `/model` 卡片，也可以用 `/model switch <alias>` 切换模型。用户 `open_id` 需从对应 App 获取。

接下来可以直接指定 EC2 上的项目目录，例如：

```text
请阅读 /var/lib/cc-connect/workspaces/projects/aws-sap-02 中的学习资料，
先列出已有内容，再帮助我制定今天的学习计划。
```

开发任务也应明确文件放在哪里，例如“把项目放在 `/var/lib/cc-connect/workspaces/projects/my-app`”。

## 文件清单

| 文件 | 作用 |
|---|---|
| [feishu-secrets-stack.yaml](feishu-secrets-stack.yaml) | 创建两个可独立保留、轮换的 Secret，输出 ARN |
| [image-builder-stack.yaml](image-builder-stack.yaml) | 构建并测试版本化私有 AMI，输出 `AmiId` |
| [cc-connect-stack.yaml](cc-connect-stack.yaml) | 从 `AmiId` 部署 EC2、实例角色和 SSM 配置关联，接收飞书 ID 及 Secret ARN |
| [image/](image/) | 镜像安装、运行配置、锁文件、AgentCore Web Search MCP 与测试 |
| [versions.json](versions.json) | 软件版本基线与验证日期 |
| [examples/cc-connect.example.toml](examples/cc-connect.example.toml) | 双 project、默认模型和飞书字段占位符，不含实际值 |
| [examples/codex.example.toml](examples/codex.example.toml) | Codex 独立 home 中的内置 Bedrock Runtime provider 和权限示例 |
| [scripts/ssm-run.py](scripts/ssm-run.py) | 使用本机 AWS CLI 凭证提交已审阅的 SSM 脚本 |
| [scripts/set-feishu-secret.sh](scripts/set-feishu-secret.sh) | 在本机隐藏输入，将飞书 App Secret 写入指定槽位 |
| [scripts/inspect-host.sh](scripts/inspect-host.sh) | 只读检查版本、服务和配置摘要 |
| [docs/deployment.md](docs/deployment.md) / [docs/operations.md](docs/operations.md) | 部署、升级、恢复、模型、MCP 和 SSM 运维 |
| [docs/security.md](docs/security.md) | 加固边界、存量迁移、验收与剩余风险 |
| [legacy](legacy/README.md) | 已停用的早期初始化和修补脚本，保留追溯用途 |

## 配置边界

以下路径均位于 EC2：

| 路径 | 用途 |
|---|---|
| `/var/lib/cc-connect/.cc-connect/config.toml` | 不含凭证的基础配置；保留飞书占位符，持久化模型默认值 |
| `/run/cc-connect/config.toml` | 每次启动重建的临时配置，含明文，仅服务用户和 root 可读；不读取、不备份 |
| `/var/lib/cc-connect/.cc-connect/agents/codex/config.toml` | Codex 机器人 endpoint、MCP 和权限 |
| `/var/lib/cc-connect/.claude.json` | Claude Code 服务用户级 MCP（无需在每个项目注册） |
| 交互用户的 `~/.codex/` | 桌面 Codex 状态，不挂载给机器人 |
| `/etc/cc-connect/runtime.env` | State Manager 写入的 root 控制文件，包含 Region、ID 和 Secret ARN，不含明文凭证 |
| `/var/lib/cc-connect/workspaces/` | 机器人项目和调研资料 |

默认 Codex 使用 `global.openai.gpt-6.2-sol`，可切换到 `global.openai.gpt-6.2-astra`；Claude 使用 `us.anthropic.claude-opus-5-5`，快速模型为 `us.anthropic.claude-haiku-4-5-20251001-v1:0`。`BedrockRegion` 是请求入口，不是模型处理地域：`global.` 可以跨全球支持区域，`us.` 限美国地理范围。

两个飞书 App 的 `open_id` 独立，不能复制同一个 ID 到两个 project。两个机器人共享 Unix 身份和实例角色；独立 Codex home 不是权限隔离。模型菜单和 sandbox 都不是 IAM 边界，见[安全说明](docs/security.md)。

## 常见问题

| 现象 | 检查与处理 |
|---|---|
| 工作栈卡在 `HostConfiguration` | 查 SSM Association 执行记录，确认托管节点在线及两条 Secret 已有 `AWSCURRENT` |
| 退出 SSM 后机器人停止运行 | 确认运行的是系统服务 `sudo systemctl status cc-connect`，而不是旧的 user service |
| Claude Code 提示 `Not logged in / Please run /login` | 检查 `CLAUDE_CODE_USE_BEDROCK=1`、服务的 `AWS_REGION` 和附加的实例角色；无需运行 `/login` |
| 模型 API 返回 `The provided model identifier is invalid` | 检查账号、区域和 endpoint 支持的完整模型 ID；provider 的 `model` 写实际 ID，短别名用于 `/model` 切换 |
| Bedrock 返回 `AccessDeniedException` | 核对实例角色对 profile、底层模型和源区域默认 Bedrock project 的授权，以及账号模型访问和目标区域 SCP |
| 搜索不可用，但模型正常 | 核对 `EnableAgentCoreWebSearch`、搜索区域、实例角色及 SCP；用[搜索探针](docs/deployment.md#4-验收)区分工具注册和 AWS 调用问题 |
| `/model` 显示默认模型，而不是自己配置的列表 | 确认 `agent.options.provider` 指向正确 provider，并检查服务日志中的 provider 激活记录 |
| 改了配置，实际调用的模型却没变 | 只在活跃 provider 中维护默认模型，排查重复的 `options.model`、全局模型设置及 Claude 的过时 `availableModels` |
| Codex 机器人和其他 Codex 客户端相互影响 | 检查 `codex_home` 和服务 `CODEX_HOME` 均指向 `/var/lib/cc-connect/.cc-connect/agents/codex` |
| 同一个人的消息在另一个机器人中被拒绝 | 分别核对两个 App 的 `*FeishuAllowedOpenId`；卡片还需匹配各自私聊 Chat ID |

完整排查及恢复步骤见 [运维说明](docs/operations.md)。

## EC2 上的工作目录约定

这是个人使用中保留下来的习惯：开发项目、学习材料和临时调研分开放，方便在飞书里交代任务，也方便回头查找。

```text
/var/lib/cc-connect/workspaces/
├── projects/
│   ├── cc-connect-on-aws/       # 开发项目尽量与 GitHub 仓库同名
│   └── aws-sap-02/              # 学习资料也可以作为独立项目维护
└── research/
    ├── 2026-10-topic/           # 按日期组织调研、读仓库和笔记
    └── INDEX.md                # 每个调研一行摘要和目录链接
```

- 调研目录通常使用 `YYYY-MM-topic`；长期积累的主题可以用固定名称。
- 临时调研默认不 `git init`；需要持续开发和提交的内容放到 `projects/<repo>/`。
- 每增加一个调研，就在 `research/INDEX.md` 追加摘要。问“以前调研过什么”时，让 agent 先读索引。
- 把目录约定写进 agent 的指令或适用的 `AGENTS.md`，并在任务中明确目标路径。

新配置示例以 `/var/lib/cc-connect/workspaces/projects` 为初始 `work_dir`。cc-connect 不会按任务名称自动切换目录；两个 agent 协作时，避免同时修改同一文件。

## 工具与校验

通过本机 AWS CLI 进入实例：

```bash
INSTANCE_ID=$(aws cloudformation describe-stacks \
  --stack-name cc-connect-hardened --region us-east-1 \
  --query "Stacks[0].Outputs[?OutputKey=='InstanceId'].OutputValue" --output text)
aws ssm start-session --target "$INSTANCE_ID" --region us-east-1
```

也可以直接提交只读检查，或在本地校验仓库：

```bash
# 使用本机 AWS CLI 当前 profile 执行只读检查
python3 scripts/ssm-run.py scripts/inspect-host.sh --region us-east-1 --stack cc-connect-hardened

# 本地校验，需要 Python 3.11+、cfn-lint、ShellCheck 和 Node.js 22
python3 -m unittest discover -s tests -v
python3 -I image/feishu-preflight.test.py
cfn-lint cc-connect-stack.yaml feishu-secrets-stack.yaml image-builder-stack.yaml
shellcheck scripts/*.sh image/*.sh
npm --prefix image ci --ignore-scripts --no-audit --no-fund
npm --prefix image test
```

SSM 执行器会输出 command ID、状态和脚本结果。提交的脚本及输出会进入 SSM 记录，不要在脚本中嵌入密钥或输出完整配置、环境变量和聊天日志。

[legacy](legacy/README.md) 保存已停用的早期部署脚本，仅用于追溯。实例专属的迁移程序、备份、访问名单和审计记录不属于公共部署模板。

## 费用

费用来自 EC2、EBS、两条 Secrets Manager Secret、模型/搜索调用和网络资源，构建还会使用临时 EC2 和 AMI 快照。当前模板默认 `m8i.2xlarge`、50 GiB gp3，应按所选实例、区域和实际用量计算。删除栈不自动删除保留的 Secret。

不用时可停止实例；EBS、保留的公网 IPv4 地址等资源仍可能产生费用。删除实例前，先将项目与会话备份到实例之外。

## 参考

- [cc-connect 项目](https://github.com/chenhg5/cc-connect)
- [飞书自建应用接入指南（cc-connect 1.5.4）](https://github.com/chenhg5/cc-connect/blob/v1.5.4/docs/feishu.md)
- [Claude Code on Amazon Bedrock](https://code.claude.com/docs/en/amazon-bedrock)
- [Codex on Amazon Bedrock](https://learn.chatgpt.com/docs/amazon-bedrock)
- [Bedrock 跨区域推理](https://docs.aws.amazon.com/bedrock/latest/userguide/cross-region-inference.html)
- [AWS Systems Manager Session Manager](https://docs.aws.amazon.com/systems-manager/latest/userguide/session-manager.html)
- [AgentCore `InvokeWebSearch` API](https://docs.aws.amazon.com/bedrock-agentcore/latest/APIReference/API_InvokeWebSearch.html)
