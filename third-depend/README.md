# third-depend 说明

该目录用于存放外部依赖与连接信息。

当前 V1 约定：

- SSH 或跳板机连接信息使用 JSON 文件保存。
- CLI 可通过 `--connection-file` 指向该目录下的文件名。

示例：

```json
{
  "mode": "ssh",
  "host": "10.0.0.2",
  "user": "root",
  "port": 22,
  "password": "rootpass",
  "jump_host": {
    "host": "10.0.0.1",
    "user": "jump",
    "port": 2222,
    "password": "jumppass"
  }
}
```

补充说明：

- 当前 V1 默认通过密码完成 SSH 登录
- 连接时遇到主机指纹确认提示会自动接受
- 如果通过 jumpserver 连接，需同时提供跳板机密码和目标机密码
- 远端执行 `sudo` 命令时，会使用目标机密码自动完成提权

## 集群巡检配置（check-k8s）

`check-k8s --config <文件名>` 从本目录读取集群配置（也支持绝对路径），脱敏示例见 `k8s-cluster.example.json`。

- `entry_mode` 支持 `master_ssh`、`direct_api`、`auto`（默认）；`master_ssh` 需配置 `master` 与 `kubeconfig`，`direct_api` 需配置 `api_server` 与 `api_token_ref`
- `api_token_ref` 仅接受本地 token 文件路径或 `env:VAR` 环境变量引用，不写明文 token
- `node_scope` 默认 `none`，仅执行通道 A 集群级只读检查；设为 `all` 或 `explicit`（配合 `explicit_nodes`）时启用通道 B 节点检查，节点数超过 `max_nodes`（默认 50）会拒绝执行
- `node_ssh_template` 配置节点统一 SSH 凭证：`user`、`port`、可选 `password` 或 `password_ref`（`env:VAR` 或本目录下密码文件，推荐避免明文入库），以及可选 `jump_host`（内联对象或本目录连接配置文件名）
- `node_credential_exceptions` 按节点名（或 IP）映射到本目录连接配置文件名，命中后覆盖模板凭证；连接时 host 使用集群节点的 `internal_ip`
- `thresholds` 可选，按业务场景覆盖默认阈值（键见 `docs/k8s-cluster-check-design.md` 第 2 节，如 `{"disk_usage_percent": {"warn": 80, "fail": 90}}`）；配置错误会直接报错，不会静默回落；单机 `check` 用 `--thresholds-file` 传入同结构 JSON
- `tool_whitelist` 可选，如 `{"smartctl": true}` 表示用户已确认该工具可安装；巡检阶段仅在规则结果与 `collection_errors` 中输出缺失与确认状态；`apply-fix-cluster --install-confirmed-tools` 时按该确认状态自动安装 `ethtool`、`smartctl`、`dmidecode`、`ipmitool` 对应包（GPU 驱动不自动安装）
- 真实连接信息、密码与 token 不纳入版本管理
