"""异常类型。"""


class PhoneAssistantError(Exception):
    """所有 荧荧手机助手 异常的基类。"""


class ADBError(PhoneAssistantError):
    """adb 命令执行失败。"""


class DeviceError(PhoneAssistantError):
    """手机设备状态异常（未连接、未授权、离线等）。"""


class ProviderError(PhoneAssistantError):
    """调用大模型 API 失败。"""


class SafetyError(PhoneAssistantError):
    """安全策略拦截。"""
