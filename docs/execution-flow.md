# DevOps Agent V1 执行流程

## check

1. 解析目标与连接配置。
2. 采集系统基础信息，单项采集失败记入 `collection_errors` 而不中断。
3. 按显式指定的 `target_role` 装配并执行规则集，`environment_type` 统一使用探测事实。
4. 输出 JSON 结果，顶层附带 `target_role` 与 `environment_type`。
5. 记录巡检日志。

## check-k8s（通道 A，集群级只读）

1. 读取 `third-depend/` 下的集群配置，解析入口模式（`master_ssh` / `direct_api` / `auto`）。
2. 校验 `node_scope=none`（节点枚举与逐节点执行属于后续阶段）。
3. 执行集群事实采集，8 个采集组按段返回；单项失败记入 `collection_errors`，不中断。
4. 装配并执行 9 条集群级只读规则，输出 `scope=k8s-cluster` 的结果 JSON 与操作日志。
5. 集群结果中的 `results` 可与现有 `plan-fix` 对接；因集群级规则全部只读，修复计划为空。

## plan-fix

1. 读取 `check` 输出结果。
2. 过滤存在修复定义的问题项。
3. 生成待确认修复计划。

## apply-fix

1. 读取修复计划。
2. 检查是否携带 `--confirm`。
3. 校验整份计划：先匹配黑名单，再要求命令与 `remediations/` 中已定义的完整命令一致；任一不通过则在创建执行器前停止。
4. 逐项执行修复动作：sysctl 类先将现有配置文件备份为 `<原路径>.devops-agent.bak`，再立即生效并持久化。
5. 记录日志并沉淀经验，日志与结果输出前对密码等敏感字段脱敏，同时记录 `risk_level`、`backup_files` 与 `rollback_command`。
6. 任一修复失败时停止并报错。
