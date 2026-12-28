# 修复确认流程说明

## 原则

- `check` 不执行修复。
- `plan-fix` 只生成计划。
- `apply-fix` 与 `apply-fix-cluster` 必须要求显式确认（`--confirm`）。

## 执行要求

- 仅允许执行已经定义在 `remediations/` 中的修复动作；`src/remediations/command_policy.py` 默认启用黑名单 + 白名单双控，白名单为已定义的完整修复命令与受控工具安装命令，整条命令必须完全一致。
- 每个修复动作都需要记录命令、影响说明、失败处理方式、`risk_level`（`low`/`medium`/`high`）、`backup_files` 与 `rollback_command`。
- 修改配置文件前先备份原文件为 `<原路径>.devops-agent.bak`；备份失败立即停止，确保每次变更都有回滚副本。回滚命令随修复计划给出，按备份文件与检查时的实际值恢复，需人工确认后执行；若某文件无备份则说明修复前该文件不存在，需人工确认新增配置是否需要清理。
- SSH 密码与敏感字段在 `CommandResult`、操作日志、经验记录和结果 JSON 输出前统一脱敏，不写入明文凭据。
- 单机 `apply-fix` 中任一修复失败后立即停止，避免继续扩大影响面；单机行为保持不变。
- 风险分级用于无人值守模式的准入门槛（仅允许 `low` 级白名单项）；显式 `--confirm` 模式不按风险等级拦截。

## 集群批量修复（apply-fix-cluster）

- 入口固定为 `apply-fix-cluster --config <集群配置> --input <plan-fix 输出> --output <结果> --confirm`，不改动单机 `apply-fix` 参数与行为。
- 整份计划在执行前统一通过命令策略校验（含会被风险过滤跳过的条目）；任一违规立即终止，不执行任何命令、不写 `oplog/`。
- 节点按 `FixPlanItem.target` 分组，凭证复用集群配置的 `node_ssh_template` 与 `node_credential_exceptions`；固定串行执行，不做并发。
- `--unattended`：只执行 `risk_level=low` 的条目，其余进入 `skipped_items`（`reason=risk_level_not_allowed`）；`--confirm` 仍为必填，不因无人值守放宽确认要求。
- `--canary`：首个可执行节点先灰度；成功自动继续，失败立即停止，剩余节点与条目进入 `pending_items`，需人工复核后重跑（不提供失败后自动/交互继续）。
- `--batch-size N`（`0` 表示不拆分）与 `--max-failure N`（默认 `1`，按失败节点计数）：达到最大失败节点数后停止，未执行节点与同节点未执行条目进入 `pending_items`。
- `--install-confirmed-tools` 需要同时提供 `--check-result <check-k8s 输出>`，并与 `tool_whitelist.<tool>=true` 构成双控：仅自动安装 `ethtool`、`smartmontools`、`dmidecode`、`ipmitool` 对应包，按节点 `os_profile.package_manager` 选择 `apt-get`/`yum`/`dnf`，GPU 驱动（`nvidia-smi`/`rocm-smi`）永不自动安装；安装命令同样受命令策略白名单约束，单包安装失败记录到 `tool_install.failed` 后继续修复流程，不中断节点。
- 审计：单条修复写 `modify-fix-*.log`，工具安装写 `modify-install-tool-<tool>-*.log`，批量摘要写 `modify-apply-fix-batch-*.log`（含 `run_mode`、参数、`summary`、逐节点状态、跳过与未完成清单、工具安装结果）；日志文件名使用微秒级时间戳避免同秒覆盖。输出包含逐项 `rollback_command` 与 `backup_files`，失败信息脱敏。
