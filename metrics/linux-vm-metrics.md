# Linux VM 附加采集清单

本文档定义当目标被识别为 VM 时，额外关注的性能相关指标。默认前提是先完成 Linux 宿主机清单中的全部采集。

## VM 性能敏感项

| 指标 | 说明 | 版本要求 |
| --- | --- | --- |
| `vm_insights.cpu_model_name` | 客体机看到的 CPU 型号 | 依赖 `/proc/cpuinfo` |
| `vm_insights.hypervisor_vendor` | 虚拟化厂商线索 | 依赖 `/sys/class/dmi/id` 或 `/proc/cpuinfo` |
| `vm_insights.numa_enabled` | 是否暴露 NUMA 拓扑 | 依赖 `lscpu` 或 `/sys/devices/system/node` |
| `vm_insights.numa_nodes` | NUMA 节点数量 | 依赖 `lscpu` 或 `/sys/devices/system/node` |

## 说明

- VM 场景下 CPU 类型差异会显著影响性能，采集阶段只记录事实，不在当前阶段做自动判定。
- NUMA 是否启用同样先作为事实采集项保留，供后续规则判断使用。
