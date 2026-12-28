# Linux K8s 集群控制面采集清单

本文档定义通道 A（集群级只读检查）的采集项。通道 A 只需一个可访问 apiserver 的入口，不要求 SSH 到每个 node。

## 入口形态

| 入口 | 事实来源 | 覆盖范围 |
| --- | --- | --- |
| `master_ssh` | 复用 SSH 执行器登录 master，读取 kubeconfig 认证信息后调用 apiserver REST API，并读取 master 本机静态 Pod manifest 与证书 | 全部 8 个采集组 |
| `direct_api` | 从本地直连 `api_server`，凭证来自 `api_token_ref`（本地文件路径或 `env:VAR` 环境变量引用） | 仅 apiserver REST API 提供的采集组；master 本机文件类采集组记为 `requires_master_ssh` |
| `auto` | 配置了 `master` 走 `master_ssh`，否则走 `direct_api` | 按解析结果 |

认证信息只在执行期通过文件引用或 kubeconfig 读取，不写入命令文本、采集结果、操作日志或示例配置。

## 采集组

| 采集组 | 事实来源 | 关键字段 |
| --- | --- | --- |
| `api_status` | `/readyz`、`/livez`、`/version` | `ready`、`live`、`git_version` |
| `nodes` | `/api/v1/nodes` | `name`、`internal_ip`、`ready`、`kubelet_version`、`os_image`、`container_runtime_version`、`taints`、`unschedulable`、`conditions` |
| `control_plane` | `/apis/coordination.k8s.io/v1/namespaces/kube-system/leases` + `/etc/kubernetes/manifests/*.yaml` | `scheduler_lease`、`controller_manager_lease`、`apiserver_flags`、`controller_manager_flags`、`scheduler_flags`、`etcd_flags` |
| `etcd` | `etcdctl endpoint health/status`（可用时）或 master 静态 Pod manifest 中的 etcd 参数 | `members`、`healthy_members`、`leader`、`db_size`、`db_quota`、`snapshot_interval`、`peer_client_cert_auth`、`data_dir_usage` |
| `workloads` | `/apis/apps/v1/namespaces/kube-system/daemonsets`、`/api/v1/namespaces/kube-system/pods` | `daemonsets`（`desired`/`ready`/`available`）、`pod_phases` |
| `events` | `/api/v1/namespaces/kube-system/events` | 近期 Warning 事件按 `reason` 聚合，保留 top N |
| `certificates` | master 证书文件有效期（`/etc/kubernetes/pki/*.crt`） | `component`、`not_after` |
| `networking` | `/api/v1/namespaces/kube-system/configmaps`、`/apis/apps/v1/daemonsets` 中 CNI DaemonSet | `pod_cidr`、`service_cidr`、`cni_plugin`、`vxlan_or_ipip_mode` |

## 容错与边界

- 任一采集组失败只记入 `collection_errors[group]`，不中断后续采集；缺字段按同样方式记录，不抛 `KeyError`。
- `direct_api` 模式下 master 本机文件类采集组记为 `requires_master_ssh`，相关规则输出 `status=error` 与 `suggested_fix=unknown`，不猜测；细粒度错误键为 `control_plane.manifests`、`certificates`、`etcd`、`environment_type`，而 `control_plane.leases` 等 API 采集组仍可独立判定。
- `environment_type` 使用 master 的 `classify_environment()` 探测事实；无 master 入口时记为 `unknown` 并记录 `collection_errors["environment_type"]="requires_master_ssh"`。
- 本清单只定义通道 A 事实采集，不含规则阈值与修复动作；规则判定见 `src/checks/k8s_cluster/cluster_checks.py`。
