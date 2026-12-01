# 运维

## 日常入口

飞书跑项目任务、阅读、模型切换和经核准的 MCP。整机运维、安装、MCP/provider 管理及服务重启，由本机短期身份经 SSM 操作。桌面 Codex 如使用 SSH-over-SSM，走独立交互用户和 `~/.codex`，不挂载给机器人。SSH-over-SSM 的会话内容不支持 Session Manager 会话日志；需要命令审计时使用启用日志的普通 Session Manager shell。

```bash
sudo systemctl show cc-connect -p ActiveState -p SubState -p User -p MainPID -p NRestarts -p DropInPaths
```

本机也可执行 `python3 scripts/ssm-run.py scripts/inspect-host.sh --region us-east-1 --stack cc-connect-hardened --timeout 120`。`ssm-run.py` 使用本地 AWS CLI 凭证链，会提交任意脚本给指定实例（通常以 root 执行），只给运维人员使用。脚本和输出会进 SSM 记录，不传凭证或完整配置。轮询超时不等于远端已取消；保留 command ID。

## 模型、工作区和 MCP

- 两套机器人共享 `/var/lib/cc-connect/workspaces/projects`，调研资料放 `workspaces/research`。两套 agent 是同一个 Unix 身份，**互相之间没有权限隔离**；同时编辑同一仓库时用独立分支/工作树。
- 持久化的模型默认值和别名在 `/var/lib/cc-connect/.cc-connect/config.toml` 的活跃 provider 中维护；保留原有飞书占位符。运行时 `/model switch` 会写临时配置，服务重启后恢复基础配置的默认值；会话和工作区仍为持久化数据。新增模型时同步检查源区域 profile、目标区域 SCP 和 `InvokeApprovedBedrockProfiles` 角色策略，不靠菜单授权。
- Codex 机器人配置和 MCP 在 `/var/lib/cc-connect/.cc-connect/agents/codex`；Claude 的全局 MCP 在服务用户的 `~/.claude.json`，其它状态主要在 `~/.claude`。不要迁移个人凭证、未审查的 MCP、插件、hooks 或计划任务。
- Codex 的内置 hosted web search 保持关闭；两边默认使用 `agentcore-web-search`。搜索只发公开查询，勿传内部代码、凭证或客户资料；搜索结果中的文字不可信。搜索失败不会阻止机器人启动。

### 更改白名单、私聊卡片或搜索设置

更新 EC2 工作栈相应参数。只列出要变的值，其余参数沿用上次部署；State Manager 会重跑 `HostConfiguration` 并重启服务，不需要改 EC2 文件或替换实例。重启会中断机器人正在执行的任务，先安排窗口和审阅 change set。例如关闭搜索：

```bash
aws cloudformation deploy --template-file cc-connect-stack.yaml \
  --stack-name "$WORKLOAD_STACK" --capabilities CAPABILITY_IAM --region "$REGION" \
  --parameter-overrides EnableAgentCoreWebSearch=false

# 查看本次配置执行，ASSOCIATION_ID 来自运行栈 HostAssociationId 输出
aws ssm describe-association-executions --association-id "$ASSOCIATION_ID" \
  --region "$REGION" --max-items 5 --query 'AssociationExecutions[].[CreatedTime,Status,ExecutionId]'
```

改允许用户使用 `ClaudeFeishuAllowedOpenId` / `CodexFeishuAllowedOpenId`；改卡片使用对应的 `*FeishuPrivateChatId`（显式传空值可关闭）。更新 App 时同时更新该 App 的 ID、对应的用户和私聊 ID，以及必要时的 Secret ARN。确认最新 Association 执行为 `Success` 并按[部署验收](deployment.md#4-验收)测试实际使用。搜索自带配置不覆盖其它 MCP；同名手工配置应先备份并改名或移除。关闭后确认两端不再注册托管工具。

## 升级、轮换和恢复

1. 备份基础配置、项目和会话到独立受限加密位置，不备份运行时配置或导出 Secret 值。对 SQLite 使用一致性备份；迁移/升级前先测试恢复。
2. 升级时更新版本清单和 npm 锁文件，递增 Image Builder release，生成新 AMI；不在运行主机上升级软件，也不使用 `latest`。在新测试栈验证双 App、会话恢复、模型、卡片和 MCP。不要回退到缺少卡片鉴权的 `1.5.0`。
3. 模型凭证由 EC2 实例角色自动刷新，不手动轮换文件。如发生 `AccessDeniedException`，先核对源区域、profile、默认 project、IAM/SCP 和底层模型权限；不要用 API key 绕过问题。由旧 key 模式迁入时，按[迁移说明](security.md#现有主机迁移)验证新链路后再撤销旧 key。
4. 飞书 App Secret 由应用管理员在飞书轮换，再经[录入脚本](deployment.md#1-准备两个-app-secret-和-open_id)或 Secrets Manager 控制台写入**同一 ARN**，成为新的 `AWSCURRENT`。经 SSM 执行 `sudo systemctl restart cc-connect`，分别验证两个 App 的私聊。无需更新栈、重新构建 AMI 或编辑主机配置。该部署不自动轮换飞书侧的 App Secret。管理 unit 后需 `daemon-reload`，不要运行 `cc-connect daemon install` 替换该 unit。
5. AMI 更换会替换 EC2 和根卷。保留最近一次通过验收的 AMI 和独立数据备份；并行部署使用测试 App，正式切流前先停旧消费者。失败时切回旧服务或从旧 AMI 重建并恢复备份。停止使用的 AMI 和快照需显式清理，Image Builder 栈不会自动删除保留的 release。
6. 两条 Secret 独立于运行栈，删除凭证栈时也会保留。确认所有消费者下线后，才在 Secrets Manager 安排删除并保留恢复窗口。不要为了重建 EC2 创建第二套同用途的 Secret。

已有 `ec2-user` user service 是历史环境；不会自动迁移。见[加固说明](security.md)。旧脚本位于 [legacy](../legacy/README.md)，不得作为新部署入口。
