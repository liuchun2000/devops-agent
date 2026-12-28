# 修复确认流程说明

## 原则

- `check` 不执行修复。
- `plan-fix` 只生成计划。
- `apply-fix` 必须要求显式确认。

## 执行要求

- 仅允许执行已经定义在 `remediations/` 中的修复动作；当前先通过 `src/remediations/command_policy.py` 的黑名单拦截明确危险命令，白名单双控按 `docs/k8s-cluster-check-design.md` 第 7.1 节后续启用。
- 每个修复动作都需要记录命令、影响说明和失败处理方式。
- 任一修复失败后立即停止，避免继续扩大影响面。
