# 安全边界与迁移

这是个人单机部署基线，不是多租户隔离，也不是对线上主机的审计结论。

| 边界 | 默认 |
|---|---|
| 飞书入口 | 两个 App、各自一个 `open_id`；不进群，卡片只用于各 App 的私聊。`1.5.4` 包含 [卡片发送者校验修复](https://github.com/chenhg5/cc-connect/blob/v1.5.4/platform/feishu/feishu.go#L1064-L1074)。 |
| 主机管理 | SSM 专用实例角色；限定人类 `StartSession` / `SendCommand` 的实例、会话文档和操作者。机器人非 sudo，`NoNewPrivileges`、系统只读、隐藏 `/home` 和 `/root`。 |
| 云权限 | 实例要求 IMDSv2；机器人服务阻断 IMDS、隐藏 SSM 状态，角色显式拒绝 Parameter Store 数据读取。机器人用专用模型凭证；不注入操作者的 AWS profile 或 AWS MCP 写权限。 |
| 会话和数据 | 两个机器人共享 UID/项目，只与交互用户、系统管理分开。令牌仍可能被同服务的进程读取；高敏项目或多用户使用应独立运行、配独立身份及数据目录。 |
| 网络和发布 | 无入站，SG 仅 IPv4 TCP/443 出站。不是域名白名单，仍可能通过 HTTPS 外发；安装脚本非 root，但版本固定不等于签名验证或完全可复现。 |

## 现有主机迁移

不要把新模板直接覆盖旧栈：角色会收权，安全组描述变化可能导致替换，UserData 不会迁移已运行的服务，实例替换可能删除旧根卷。先看 change set；优先新栈+测试 App。

1. 先经 SSM 确认旧环境**实际**运行版本、服务用户、两种模型的认证方式、AWS MCP 的执行身份。只记录状态和位置，不输出凭证。旧版仍要运行时，先移除群内机器人，并从飞书开放平台撤下卡片回调；临时使用 `/model switch <alias>`。在保留原模型认证的情况下，先把飞书 Codex 的 bridge 模式和自身 sandbox 分别恢复为 `auto-edit` / `workspace-write`，整机运维改走 SSM。降模式是临时止血，不解决同 UID 或 sudo 边界。
2. 做加密快照或实例外备份，并测试恢复。只迁移机器人工作区、审查过的机器人配置和会话；保留目录映射关系，老的工作目录和绑定记录不一定能自动映射。不要复制桌面 `~/.codex`、个人 GitHub/AWS 凭证或整份旧 HOME。对 SQLite 做一致性备份，检查旧 cron/hooks/插件不会被无意恢复。
3. 如果已用实例角色做 Bedrock SigV4，不要为了迁移默认放行 IMDS。可以先用受限、可轮换的模型凭证验证新主机。若希望维持无 key：在**单独环境**验证 SSM Default Host Management Configuration（DHMC）与仅允许指定 Bedrock Runtime 模型/推理配置，以及 Mantle Project 的实例推理角色；确认 SSM 不再使用实例角色、验证固定版两个 CLI 的 SigV4，再设计受控的凭证访问。这是替代方案，本模板不创建它，也不自动打开 DHMC。
4. 使用测试 App 预验收；正式切换前暂停旧服务，避免同一 App 同时有新旧消费者。只在通过验收后撤销旧凭证；不复用曾放进运维环境的宽权限模型 key。如未通过，使用上一套通过安全验收的配置/版本，不恢复飞书 root 通道。

## 上线验收

- 两个 App 分别验证 `/whoami`、文本 `/model switch`、私聊卡片、实际模型回复和所需 MCP；测试 App 验证群聊及未列入白名单的普通用户无法使用功能。旧卡片回调不应保留在旧环境。
- 在 **服务边界内**确认有效 UID 非 root、`NoNewPrivileges` 已生效，桌面用户 HOME/SSM 状态不可读，普通工作区可写，IMDS 不可达。`systemctl show` 只能说明配置；`IPAddressDeny` 依赖内核的 cgroup BPF 支持，查 systemd 日志并进行运行态验证。若验证不通过，不接真实 App。
- 检查 AWS 权限：模型凭证只允许所需推理，不给通用 AWS 写能力；检查远程 MCP 执行权限。通过 SSM 使用短期运维身份，监控 `StartSession`、`SendCommand` 和异常请求；需要保留会话日志时使用加密、限权及有保留期的目标。
- 项目、会话和日志都可能有敏感内容。只给必要人员访问，确认日志保留与备份策略。root-only 环境文件不等于进程内隔离；发现疑似泄露应停用凭证并轮换。

参考：[AWS IAM 安全实践](https://docs.aws.amazon.com/IAM/latest/UserGuide/best-practices.html) · [EC2 IMDS 配置](https://docs.aws.amazon.com/AWSEC2/latest/UserGuide/configuring-instance-metadata-options.html) · [SSM DHMC](https://docs.aws.amazon.com/systems-manager/latest/userguide/fleet-manager-default-host-management-configuration.html) · [SSM 会话日志](https://docs.aws.amazon.com/systems-manager/latest/userguide/session-manager-logging.html)。
