## 项目概览
这是一个针对物理机,VM,k8s环境的检查，监测，自动修复问题的agent项目

## 项目主要能力
物理机/VM:
- 检查是否有硬件问题
- 检查资源（cpu,内存,磁盘,gpu,网络带宽等）使用率,超过阈值给出提示
- 检查内核参数设置
- 检查网络配置参数
- 对内核和网络参数,不合理的给出提示和修改方式,生效方式,修改影响
- 按用户确认信息，进行参数调整并使之生效

k8s:
- 检查k8s集群配置（包括etcd,apiserver）是否合理
- 检查各种系统插件（CNI,CRI等）是否配置正确

## 技术栈与环境
- python3.11 
- shell
- ansible

## subagents:
整个实现划分以下多个subagents来处理
- 实现整体框架,按不同入口调用不同实现subagent
- 物理机实现subagent
- vm实现subagent,注意复用物理机subagent的服务器检查/处理部分,对于vmware/proxmox等虚拟化平台需要增加额外的检查
- k8s实现subagent
- 测试subagent,需要针对每种资源类型进行核查发现问题是否真实,处理方式是否有效，处理方式的影响是否对正在运行的应用有影响

## 注意事项
- 针对物理机/vm 首先获取操作系统种类和版本
- 针对k8s 首先获取主要版本信息和网络插件种类等
- 检查配置任务信息采集,不因某一单项采集报错而终止,把采集报错信息在最后和结果一起汇报
- 物理机/vm 至少需要考虑debian,centos7,centos9,ubuntu等os
- 修改配置时注意多个参数是否协同起作用,此类参数尽量保证一起修改，如果出现部分成功部分失败必须提示并说明影响
- 部分采集指令默认没有需要在目标机安装包的,先给出提示用户确认可以安装再安装,对于常用需要安装的包生成一个白名单，这部分默认可以安装，无需用户确认

## 目录结构与约束
- '/models/' json记录的依赖大模型需要的url, modelname, api种类(resource/chat), apikey等信息. 
- '/oplog/' 所有改动记录,以modify-{object}-datetime.log 文件记录
- '/experience/' 之前所有处理问题的积累经验按对象种类分别记录 physical.exp, vm.exp, k8s.exp 内容为:问题序号,problem,deal-method 持续积累，可以人工干预
- '/docs/' 文档目录
- '/plan/' 计划放置目录,保存plan信息
- '/src' 源码目录
- '/src/shell' 放置可以提前封装的shell操作脚本,命名提现适用环境以及
- '/src/rag' 本地rag,如果需要的话
- '/src/mem' 本地存储,如果需要的话
- '/third-depend/' 放置外部依赖依赖，如数据库，redis等,包括ssh连接物理机/vm/k8s/jumpserver的方式(ip,port,user,password等)
- 'requiements.txt' 放置需要依赖的python包,含版本

## 测试规范
- 测试文件应放在被测试文件同级的 `__tests__` 目录下，或使用 `*.test.ts` / `*.spec.ts` 后缀。
- 修改公共组件或核心业务逻辑后，必须补充或更新相应的单元测试。

## 操作确认与限制
- 代码风格: 优先使用项目中已有的模式和风格，保持一致性。
- 文档更新: 修改公共 API 或核心功能时，需同步更新 `docs/` 目录下的对应文档。

## 参考文档
- 项目详细架构: [链接到 `docs/architecture.md`]
- API 设计规范: [链接到 `docs/api-guidelines.md`]
- 部署流程: [链接到 `docs/deployment.md`]