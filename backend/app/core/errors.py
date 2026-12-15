"""错误码、统一响应与业务异常。

错误码表见 开发文档/接口文档.md §5；新增错误码必须先登记到本文件与接口文档。
"""

from __future__ import annotations

from typing import Any

# ---------------- 错误码 ----------------
OK = 0
INVALID_PARAM = 1001         # 参数不合法
NOT_FOUND = 1002             # 资源不存在或不属于当前用户（越权一律 404）
CONFLICT = 1003              # 状态冲突 / 版本过期
RATE_LIMITED = 1004          # 触发限流
EPISODE_OUT_OF_RANGE = 1005  # 集数超出总集数

UNAUTHORIZED = 1100          # 未登录
BAD_CREDENTIALS = 1101       # 用户名或密码错误
USERNAME_TAKEN = 1102        # 用户名已存在
EMAIL_TAKEN = 1103           # 邮箱已被注册
# 1104 已废弃：重复加入追番按幂等成功处理
CREDENTIAL_STALE = 1105      # 凭证失效（改密后旧 Cookie）
CURRENT_PASSWORD_WRONG = 1106
SAME_PASSWORD = 1107

AI_FAILED = 2000
AI_UPSTREAM_LIMITED = 2001
AI_TIMEOUT = 2002
AI_UNPARSABLE = 2003
AI_DISABLED = 2100

# 在线看番（M7）
ONLINE_DISABLED = 2200
ONLINE_RULE_INVALID = 2201
ONLINE_SOURCE_UNREACHABLE = 2202
ONLINE_SOURCE_REJECTED = 2203
ONLINE_RESOLVE_FAILED = 2204
ONLINE_PROXY_REJECTED = 2205
ONLINE_HLS_INVALID = 2206
ONLINE_LINK_EXPIRED = 2207

SERVER_ERROR = 5000
DB_BUSY = 5001

MESSAGES: dict[int, str] = {
    OK: "ok",
    INVALID_PARAM: "参数不合法",
    NOT_FOUND: "资源不存在",
    CONFLICT: "状态冲突",
    RATE_LIMITED: "操作过于频繁，请稍后再试",
    EPISODE_OUT_OF_RANGE: "集数超出范围",
    UNAUTHORIZED: "请先登录",
    BAD_CREDENTIALS: "用户名或密码错误",
    USERNAME_TAKEN: "用户名已存在",
    EMAIL_TAKEN: "邮箱已被注册",
    CREDENTIAL_STALE: "登录状态已失效，请重新登录",
    CURRENT_PASSWORD_WRONG: "当前密码不正确",
    SAME_PASSWORD: "新密码不能与当前密码相同",
    AI_FAILED: "AI 服务暂时不可用",
    AI_UPSTREAM_LIMITED: "AI 服务繁忙，请稍后再试",
    AI_TIMEOUT: "AI 服务响应超时",
    AI_UNPARSABLE: "AI 结果无法解析",
    AI_DISABLED: "该功能暂未开放",
    ONLINE_DISABLED: "在线看番未启用",
    ONLINE_RULE_INVALID: "看番规则不可用",
    ONLINE_SOURCE_UNREACHABLE: "源站暂时不可用",
    ONLINE_SOURCE_REJECTED: "源站拒绝了请求",
    ONLINE_RESOLVE_FAILED: "未找到播放地址",
    ONLINE_PROXY_REJECTED: "播放地址不可用或已过期",
    ONLINE_HLS_INVALID: "播放清单格式异常",
    ONLINE_LINK_EXPIRED: "播放地址已过期，请重新解析",
    SERVER_ERROR: "服务器内部错误",
    DB_BUSY: "数据库繁忙，请稍后重试",
}

# 默认 HTTP 状态：业务失败仍可能 200，只有这几类映射到真实状态码
_DEFAULT_HTTP_STATUS: dict[int, int] = {
    UNAUTHORIZED: 401,
    CREDENTIAL_STALE: 401,
    NOT_FOUND: 404,
    RATE_LIMITED: 429,
    SERVER_ERROR: 500,
    DB_BUSY: 500,
}


class AppError(Exception):
    """业务异常：由全局异常处理器转换为 {code,message,data}。"""

    def __init__(
        self,
        code: int,
        message: str | None = None,
        *,
        http_status: int | None = None,
        data: Any = None,
    ) -> None:
        self.code = code
        self.message = message or MESSAGES.get(code, "请求失败")
        self.http_status = http_status or _DEFAULT_HTTP_STATUS.get(code, 200)
        self.data = data
        super().__init__(self.message)

    def payload(self) -> dict[str, Any]:
        return {"code": self.code, "message": self.message, "data": self.data}


def ok(data: Any = None, message: str = "ok") -> dict[str, Any]:
    """成功响应体。"""
    return {"code": OK, "message": message, "data": data if data is not None else {}}


def fail(code: int, message: str | None = None, data: Any = None) -> dict[str, Any]:
    return {
        "code": code,
        "message": message or MESSAGES.get(code, "请求失败"),
        "data": data,
    }


def invalid(message: str = "参数不合法") -> AppError:
    return AppError(INVALID_PARAM, message)


def not_found(message: str = "资源不存在") -> AppError:
    return AppError(NOT_FOUND, message)


def conflict(message: str = "数据已更新，请刷新后重试", *, http_status: int = 409) -> AppError:
    return AppError(CONFLICT, message, http_status=http_status)