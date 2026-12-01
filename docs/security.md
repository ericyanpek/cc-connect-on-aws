# 安全边界与迁移

这是个人单机部署基线，不是多租户隔离，也不是对线上主机的审计结论。

| 边界 | 默认 |
|---|---|
| 飞书入口 | 两个 App、各自一个 `open_id`，均通过栈参数设置；默认拒绝所有群聊、不开卡片。可选 `oc_…` 必须是各自私聊 ID，前缀不区分群和私聊。不要把 Bot 加入群或授予群消息权限。`1.5.4` 包含[卡片发送者校验修复](https://github.com/chenhg5/cc-connect/blob/v1.5.4/platform/feishu/feishu.go#L1064-L1074)。 |
| 凭证 | 两条 Secret 各自独立。实例角色只允许读取这两个完整 ARN 的 `AWSCURRENT`，不授予列表、写入或轮换权限。CloudFormation、SSM、AMI 和持久化配置中没有 App Secret 值；服务只在 `/run/cc-connect/` 写启动所需的临时 TOML（目录 `0700`、文件 `0600`）。不要把临时目录纳入备份、诊断采集或日志。 |
| 主机管理 | 角色保留 SSM 托管节点权限。能修改 State Manager Association、运行栈或调用 `SendCommand` 的部署身份等同于实例的运维权限，应限定操作者和目标。机器人非 sudo，`NoNewPrivileges`、系统只读、隐藏 `/home` 和 `/root`。 |
| 云权限 | 工作实例要求 IPv4 IMDSv2（hop limit 1）。除 SSM 托管节点和两条 Secret 读取外，只允许模板列出的 Bedrock profile、底层模型、源区域默认 project，以及开启时所选区域的 `bedrock-agentcore:InvokeWebSearch`（AWS 管理的 `web-search.v1`）。显式拒绝读取 Parameter Store；构建角色无飞书 Secret、模型或搜索授权。 |
| 会话和数据 | 两个机器人共享 UID、项目和实例角色。能访问 IMDS 或临时配置的同机工具可能读取这两个 App Secret；这不是两个 bot 之间的安全边界。高敏或多用户场景应使用独立主机、角色和数据目录。 |
| 网络和发布 | 无入站，SG 仅 IPv4 TCP/443 出站，不是域名白名单。构建阶段校验发布归档和 cc-connect 二进制发布包的 SHA-256；npm 部署使用锁文件、跳过生命周期脚本并在无 IMDS 的非 root 单元中运行。版本固定不等于签名验证或逐字节可复现。 |

## 现有主机迁移

不要把新模板直接覆盖旧栈：角色授权和服务的 IMDS 边界都会变化；UserData 不会迁移已运行的服务，实例替换可能删除旧根卷。先看 change set；优先新栈+测试 App。

1. 先经 SSM 确认旧环境**实际**运行版本、服务用户、两种模型的认证方式、AWS MCP 的执行身份。只记录状态和位置，不输出凭证。旧版仍要运行时，先移除群内机器人，并从飞书开放平台撤下卡片回调；临时使用 `/model switch <alias>`。在保留原模型认证的情况下，先把飞书 Codex 的 bridge 模式和自身 sandbox 分别恢复为 `auto-edit` / `workspace-write`，整机运维改走 SSM。降模式是临时止血，不解决同 UID 或 sudo 边界。
2. 做加密快照或实例外备份，并测试恢复。只迁移工作区、会话和审查过的非密配置；不要从旧备份恢复含明文的 `config.toml` 或复制整份旧 HOME。保留目录映射，避免带入桌面 `~/.codex`、个人凭证、cron/hooks 或插件。对 SQLite 做一致性备份。
3. 已用实例角色的主机迁移时，核对角色权限，保留 IMDSv2，迁移到受限系统服务与独立 Codex home；不要复制旧角色的宽权限。旧 API key/Mantle 主机则需一起切换实例 profile、systemd 单元和机器人配置：不迁移旧凭证文件 `/etc/cc-connect.env` 或禁用 IMDS 的设置，Codex 改用内置 `amazon-bedrock-runtime` 和跨区域 profile。只合并审查过的配置，保留由新镜像管理的 MCP，不要动交互用户的配置。
4. 先构建新 AMI、用独立测试 App 和 Secrets 预验收。正式切换前暂停旧服务，避免同一 App 同时有新旧消费者；通过飞书与凭证栈录入生产 Secret，并将生产 App ID、白名单和 ARN 传给新栈。确认通过后撤销旧凭证，必要时轮换曾写在旧磁盘或配置里的飞书 Secret；不复用旧模型 key。

## 上线验收

- 两个 App 分别验证 `/whoami`、文本 `/model switch`、私聊卡片、实际模型回复和所需 MCP；测试 App 验证群聊及未列入白名单的普通用户无法使用功能。旧卡片回调不应保留在旧环境。
- 确认服务有效 UID 非 root、`NoNewPrivileges` 已生效，桌面用户 HOME/SSM 状态不可读，工作区可写。确认 EC2 拒绝 IMDSv1，安装进程不能访问 IMDS，机器人使用实例角色完成实际推理。`systemctl show` 只能说明配置；`IPAddressDeny` 依赖内核 cgroup BPF 支持，检查 systemd 日志及运行态效果。
- 确认运行实例只读取两个已配置 Secret 的 `AWSCURRENT`；用 IAM policy simulator 或 CloudTrail 事件核对，不输出 Secret 值。检查 `/run/cc-connect` 和生成的文件权限；确认模板、栈输入、SSM 输出和持久化配置无明文。
- 检查 AWS 权限：确认角色没有 `AmazonBedrockFullAccess`、模型范围外的调用或通用 AWS 写权限；验证搜索只使用指定地域的管理工具。搜索查询会发往公开 Web Search 服务，禁止私有代码、凭证和客户数据；把结果视为不可信外部内容。通过 SSM 使用短期运维身份，监控 `StartSession`、`SendCommand` 和异常请求。
- 项目、会话和日志都可能有敏感内容。只给必要人员访问，确认日志保留与备份策略；怀疑角色会话泄露时先隔离主机并撤销或限制会话权限。

参考：[AWS IAM 安全实践](https://docs.aws.amazon.com/IAM/latest/UserGuide/best-practices.html) · [EC2 IMDS 配置](https://docs.aws.amazon.com/AWSEC2/latest/UserGuide/configuring-instance-metadata-options.html) · [Bedrock Global CRIS 的 IAM 资源](https://docs.aws.amazon.com/bedrock/latest/userguide/global-cross-region-inference.html) · [Runtime Responses 的 project 权限](https://docs.aws.amazon.com/bedrock/latest/userguide/inference-responses-api.html) · [SSM 会话日志](https://docs.aws.amazon.com/systems-manager/latest/userguide/session-manager-logging.html)。
