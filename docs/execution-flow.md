# DevOps Agent V1 执行流程

## check

1. 解析目标与连接配置；可选 `--thresholds-file` 合并到默认阈值并注入执行上下文。
2. 采集系统基础信息（含分区、GPU、网卡链路/吞吐、节点插件、物理机硬件与工具存在性），单项采集失败记入 `collection_errors` 而不中断。
3. 按显式指定的 `target_role` 与探测到的 `environment_type` 装配并执行规则集：VM 时不装配硬件巡检；`k8s-node` 追加节点插件协同规则。`environment_type` 统一使用探测事实。
4. 输出 JSON 结果，顶层附带 `target_role` 与 `environment_type`。
5. 记录巡检日志。

## check-k8s（通道 A + 可选通道 B）

1. 读取 `third-depend/` 下的集群配置，解析入口模式（`master_ssh` / `direct_api` / `auto`）。
2. 执行集群控制面事实采集，8 个采集组按段返回；单项失败记入 `collection_errors`，不中断。
3. 解析 `thresholds` 与 `tool_whitelist` 并注入执行上下文；装配并执行 9 条集群级只读规则，输出 `scope=k8s-cluster` 的结果 JSON 与操作日志。
4. `node_scope=none` 时跳过节点层；`all` 从集群节点列表枚举全部节点，`explicit` 按 `explicit_nodes` 匹配名称或 IP（API 不可达时按显式值独立执行），节点数超过 `max_nodes` 时拒绝执行。
5. 逐节点按例外连接配置（`node_credential_exceptions`）优先、否则 `node_ssh_template` 构造 SSH 目标，复用单机 `check()` 与 `k8s-node` 规则集，并注入相同阈值、工具确认状态与控制面 `pod_cidr`；节点失败在 `nodes[].error` 与 `node_collection_errors` 记录脱敏后的错误，`check` 为 `null`，继续处理其他节点。
6. 汇总 `summary`（`total_nodes`、`checked_nodes`、`unreachable_nodes`、`issue_nodes`），节点结果挂在 `nodes[].check.results`；通道 A 与通道 B 结论互相独立。

## plan-fix

1. 读取 `check` 或 `check-k8s` 输出结果。
2. `scope=k8s-cluster` 时用 `parse_cluster_check_results()` 聚合集群级 `results` 与 `nodes[].check.results`，否则按单机结果解析。
3. 过滤存在修复定义的问题项。
4. 生成待确认修复计划；节点级计划保留节点 IP 作为 `target`，可用单机 `apply-fix` 逐节点执行，或交由 `apply-fix-cluster` 批量路由执行。

## apply-fix

1. 读取修复计划。
2. 检查是否携带 `--confirm`。
3. 校验整份计划：先匹配黑名单，再要求命令与 `remediations/` 中已定义的完整命令一致；任一不通过则在创建执行器前停止。
4. 逐项执行修复动作：sysctl 类先将现有配置文件备份为 `<原路径>.devops-agent.bak`，再立即生效并持久化。
5. 记录日志并沉淀经验，日志与结果输出前对密码等敏感字段脱敏，同时记录 `risk_level`、`backup_files` 与 `rollback_command`。
6. 任一修复失败时停止并报错。

## apply-fix-cluster

1. 读取集群配置、`plan-fix` 输出的聚合修复计划；启用 `--install-confirmed-tools` 时必须同时提供 `check-k8s` 输出。
2. 检查 `--confirm`、`--batch-size`、`--max-failure` 参数合法性；校验整份计划命令策略（含会被风险过滤跳过的条目），任一违规立即停止且不执行。
3. 按 `FixPlanItem.target` 分组；`--unattended` 时过滤非 `low` 风险项到 `skipped_items`（`risk_level_not_allowed`），节点无可执行项记为 `skipped`。
4. 逐节点复用 `build_node_target()` 解析 SSH 目标与凭证；可选先执行工具安装（`--install-confirmed-tools` 且 `tool_whitelist.<tool>=true` 双控，仅 4 个包，失败记录后继续）。
5. 调用 `AgentService.apply_fix_node()` 串行执行节点条目：逐项执行、记录 `modify-fix-*` 日志与经验，遇到失败项立即停止该节点并返回已执行结果。
6. 控制策略：`--canary` 首节点失败即停、成功自动继续；`--batch-size` 拆分批次；失败节点数达到 `--max-failure` 后停止，未执行节点与条目进入 `pending_items`。
7. 输出 `summary`、`tool_install`、`nodes`（含逐项结果与回滚信息）、`skipped_items`、`pending_items`，并将批量摘要写入 `oplog/modify-apply-fix-batch-*.log`。
