# 运维

## 日常入口

飞书跑项目任务、阅读、模型切换和经核准的 MCP。整机运维、安装、MCP/provider 管理及服务重启，由本机短期身份经 SSM 操作。桌面 Codex 如使用 SSH-over-SSM，走独立交互用户和 `~/.codex`，不挂载给机器人。SSH-over-SSM 的会话内容不支持 Session Manager 会话日志；需要命令审计时使用启用日志的普通 Session Manager shell。

```bash
sudo systemctl show cc-connect -p ActiveState -p SubState -p User -p MainPID -p NRestarts -p DropInPaths
```

本机也可执行 `python3 scripts/ssm-run.py scripts/inspect-host.sh --region us-east-1 --stack cc-connect-hardened --timeout 120`。`ssm-run.py` 使用本地 AWS CLI 凭证链，会提交任意脚本给指定实例（通常以 root 执行），只给运维人员使用。脚本和输出会进 SSM 记录，不传凭证或完整配置。轮询超时不等于远端已取消；保留 command ID。

## 模型、工作区和 MCP

- 两套机器人共享 `/var/lib/cc-connect/workspaces/projects`，调研资料放 `workspaces/research`。两套 agent 是同一个 Unix 身份，**互相之间没有权限隔离**；同时编辑同一仓库时用独立分支/工作树。
- 模型和别名在各自活跃 provider 维护；不重复设置 `agent.options.model` 或 Codex 顶层 `model`。换 endpoint 与认证方式要一起验证。实际模型授权以服务侧策略为准，不靠 `/model` 菜单。
- Codex 机器人配置和 MCP 在 `/var/lib/cc-connect/.cc-connect/agents/codex`；Claude 状态在服务账号的 `~/.claude`。通过 SSM 安装可信版本并校验来源。不要迁移个人凭证、未审查的 MCP、插件、hooks 或计划任务。
- 公开搜索可保留 AgentCore Web Search/Tavily 等工具，但按实际认证另行开最小权限。AWS MCP 的文档查询与账号操作分开；端点自己的执行角色不受本机 IMDS 限制，不给机器人通用写权限。私有代码/客户信息不作为公开搜索查询发送。

## 升级、轮换和恢复

1. 备份配置、项目和会话到独立受限加密位置。停相关进程或用 SQLite backup API 得到一致的 SQLite 数据；迁移/升级前先测试恢复。
2. 升级前审查版本和安全修复，在测试主机验证双 App、会话恢复、模型返回、卡片和 MCP。不要用不受控的 `latest`，不要回退到缺少卡片鉴权的 `1.5.0`。沿用非 root 安装、root 控制最终目录的方式，不让机器人自更新。切换版本后同步模板、`versions.json` 和测试。
3. 用 `sudoedit` 修改 `/etc/cc-connect.env`，确认仍为 `root:root 0600`，重启验证后撤销旧凭证。模型凭证仍对服务进程可见，文件权限不替代权限约束和轮换。
4. 用 `sudo systemctl restart cc-connect` 应用修改，会中断机器人任务；如果修改了 unit，先 `daemon-reload`。不要运行 `cc-connect daemon install` 来替换此 unit。
5. 若失败，不覆盖桌面 `~/.codex`，也不恢复旧的飞书整机权限。保留最近一次通过验收的受限版本供回滚；并行部署时使用测试 App，正式切流前先停旧消费者。

已有 `ec2-user` user service 是历史环境；不会自动迁移。见[加固说明](security.md)。旧脚本位于 [legacy](../legacy/README.md)，不得作为新部署入口。
