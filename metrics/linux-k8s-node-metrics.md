# Linux K8s Node 采集清单

本文档定义显式指定 `k8s-node` 角色时需要额外采集的最小指标。默认前提是先完成 Linux 宿主机清单中的全部采集。

## 角色约束

- `k8s node` 身份不自动推断。
- 仅当用户显式传入 `--target-role k8s-node` 时，按本清单补充采集。

## 当前生效参数

| 指标 | 说明 | 版本要求 |
| --- | --- | --- |
| `sysctl.net.netfilter.nf_conntrack_tcp_be_liberal` | 减少乱序包被 conntrack 拦截的风险 | 内核启用 `nf_conntrack` |
| `sysctl.net.netfilter.nf_conntrack_max` | conntrack 表容量 | 内核启用 `nf_conntrack` |
| `sysctl.net.bridge.bridge-nf-call-iptables` | bridge 流量进入 iptables | 依赖 `br_netfilter` |
| `sysctl.net.bridge.bridge-nf-call-ip6tables` | bridge 流量进入 ip6tables | 依赖 `br_netfilter` |

## 配置来源

| 指标 | 说明 | 版本要求 |
| --- | --- | --- |
| `config_values.sysctl_files` | `/etc/sysctl.conf` 与 `/etc/sysctl.d/*.conf` 中 K8s 相关配置项 | 无 |

## 说明

- 若目标不是显式指定的 `k8s-node`，则不采集本清单中的额外项。
- `bridge-nf-call-iptables`、`bridge-nf-call-ip6tables`、`nf_conntrack_tcp_be_liberal` 期望值为 `1`，参与规则判定，并在显式确认后支持自动修复与持久化；`nf_conntrack_max` 无固定期望值，仅作为事实采集项保留。
- 该清单只覆盖当前确认的最小必需项，不额外扩展其它 Kubernetes 参数。
