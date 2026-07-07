class DevOpsAgentError(Exception):
    """项目内统一基类异常。"""


class ExecutionError(DevOpsAgentError):
    """命令执行失败。"""


class UnsupportedOSError(DevOpsAgentError):
    """暂不支持的操作系统类型。"""


class ConfigurationError(DevOpsAgentError):
    """配置缺失或格式错误。"""


class FixPlanError(DevOpsAgentError):
    """修复计划生成或执行失败。"""
