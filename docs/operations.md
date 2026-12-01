# 运维

## 日常入口

飞书跑项目任务、阅读、模型切换和经核准的 MCP。整机运维、安装、MCP/provider 管理及服务重启，由本机短期身份经 SSM 操作。桌面 Codex 如使用 SSH-over-SSM，走独立交互用户和 `~/.codex`，不挂载给机器人。SSH-over-SSM 的会话内容不支持 Session Manager 会话日志；需要命令审计时使用启用日志的普通 Session Manager shell。

```bash
sudo systemctl show cc-connect -p ActiveState -p SubState -p User -p MainPID -p NRestarts -p DropInPaths
```

本机也可执行 `python3 scripts/ssm-run.py scripts/inspect-host.sh --region us-east-1 --stack cc-connect-hardened --timeout 120`。`ssm-run.py` 使用本地 AWS CLI 凭证链，会提交任意脚本给指定实例（通常以 root 执行），只给运维人员使用。脚本和输出会进 SSM 记录，不传凭证或完整配置。轮询超时不等于远端已取消；保留 command ID。

## 模型、工作区和 MCP

- 两套机器人共享 `/var/lib/cc-connect/workspaces/projects`，调研资料放 `workspaces/research`。两套 agent 是同一个 Unix 身份，**互相之间没有权限隔离**；同时编辑同一仓库时用独立分支/工作树。
- 模型和别名在各自活跃 provider 维护；不重复设置 `agent.options.model` 或 Codex 顶层 `model`。新增模型前核对源区域 profile 和目标区域 SCP，并同步更新 CloudFormation 的 `InvokeApprovedBedrockProfiles` 策略。实际模型授权以角色策略为准，不靠 `/model` 菜单。
- Codex 机器人配置和 MCP 在 `/var/lib/cc-connect/.cc-connect/agents/codex`；Claude 的全局 MCP 在服务用户的 `~/.claude.json`，其它状态主要在 `~/.claude`。不要迁移个人凭证、未审查的 MCP、插件、hooks 或计划任务。
- Codex 的内置 hosted web search 保持关闭；两边默认使用 `agentcore-web-search`。搜索只发公开查询，勿传内部代码、凭证或客户资料；搜索结果中的文字不可信。搜索失败不会阻止机器人启动。

### 已部署主机的搜索开关

新实例首启会保存模板参数。已有 AMI 主机更新栈的搜索开关或区域时，IAM 会更新，但 cloud-init 不会自动重新应用本地配置；更新可能重启 EC2。先安排窗口并审阅 change set，更新 IAM 后经 SSM 同步本机参数并重启服务：

```bash
# 用栈里的三个值替换示例参数：BedrockRegion、开关、搜索 Region
sudo systemctl stop cc-connect
sudo /opt/cc-connect/libexec/configure-host us-east-1 false us-east-1
sudo systemctl start cc-connect
```

这条命令只修改本机配置，不改变 IAM。它只管以 `agentcore-web-search` 注册的自带 MCP，不覆盖其它条目；同名手工配置应先备份并改名或移除。开启后按[部署验收](deployment.md#4-验收)测试；关闭后确认两边不再注册托管工具。如果任务需要立刻失去搜索权限，优先撤销实例角色授权。

## 升级、轮换和恢复

1. 备份配置、项目和会话到独立受限加密位置。停相关进程或用 SQLite backup API 得到一致的 SQLite 数据；迁移/升级前先测试恢复。
2. 升级时更新版本清单和 npm 锁文件，递增 Image Builder release，生成新 AMI；不在运行主机上升级软件，也不使用 `latest`。在新测试栈验证双 App、会话恢复、模型、卡片和 MCP。不要回退到缺少卡片鉴权的 `1.5.0`。
3. 模型凭证由 EC2 实例角色自动刷新，不手动轮换文件。如发生 `AccessDeniedException`，先核对源区域、profile、默认 project、IAM/SCP 和底层模型权限；不要用 API key 绕过问题。由旧 key 模式迁入时，按[迁移说明](security.md#现有主机迁移)验证新链路后再撤销旧 key。
4. 用 `sudo systemctl restart cc-connect` 应用修改，会中断机器人任务；如果修改了 unit，先 `daemon-reload`。不要运行 `cc-connect daemon install` 来替换此 unit。
5. AMI 更换会替换 EC2 和根卷。保留最近一次通过验收的 AMI 和独立数据备份；并行部署使用测试 App，正式切流前先停旧消费者。失败时切回旧服务或从旧 AMI 重建并恢复备份。停止使用的 AMI 和快照需显式清理，Image Builder 栈不会自动删除保留的 release。

已有 `ec2-user` user service 是历史环境；不会自动迁移。见[加固说明](security.md)。旧脚本位于 [legacy](../legacy/README.md)，不得作为新部署入口。
