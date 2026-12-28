# DevOps Agent V1 架构说明

## 总体结构

V1 采用统一执行框架，分为以下层次：

- `src/main.py`：CLI 入口，负责 `check`、`check-k8s`、`plan-fix`、`apply-fix` 参数解析和命令分发
- `src/core/`：领域模型、异常、主服务编排
- `src/executors/`：本地执行与 SSH/跳板执行抽象，SSH 默认走密码认证
- `src/detectors/`：系统识别与环境采集
- `src/checks/`：规则定义与规则执行
- `src/remediations/`：修复动作定义
- `src/storage/`：日志、经验、连接、模型配置读写
- `src/shell/`：可复用 shell 采集脚本，`collect_system_info.sh` 是 local 与 SSH 模式共用的唯一采集逻辑来源

## 主流程

1. CLI 接收 `check`、`check-k8s`、`plan-fix`、`apply-fix` 命令。
2. 根据执行模式构造执行器。
3. 系统识别模块采集主机信息。
4. 规则模块输出结构化检查结果。
5. 修复模块根据结果生成修复计划。
6. 在显式确认后执行修复动作。
7. 操作日志写入 `oplog/`，经验记录写入 `experience/`。

## 设计原则

- 检查与修复解耦。
- 规则层不直接执行修复。
- 大模型能力预留但不进入核心判定回路。
- 仅支持 Linux 主机，本地与 SSH 两种执行方式。
- SSH 连接默认自动接受主机指纹提示，jumpserver 场景通过双段密码登录完成转发。
- SSH 模式下的系统采集使用内联命令执行，避免向远端写入脚本文件。
- `target_role` 表示用户显式指定的目标角色，驱动规则集装配；`environment_type` 表示系统探测得到的环境类型，用于表达事实，不替代 `target_role`。
- 采集单项失败记录在 `collection_errors`，规则层据此输出 `error` 状态与 `suggested_fix=unknown`，不将失败回落值当作正常值判定。
- 修复命令采用黑名单与白名单双控，动作附带 `risk_level`、修改前备份与回滚命令；SSH 密码等敏感字段在命令结果、日志、经验与结果 JSON 输出前脱敏。
- K8s 集群巡检分两层：当前已落地通道 A（单 master 或直连 API 的 9 条集群级只读规则，默认 `node_scope=none`）；通道 B 节点枚举与复用 `k8s-node` 单机链路为后续阶段。
