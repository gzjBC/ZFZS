"""密码哈希与会话凭证签名。

- 密码：bcrypt（含随机盐），不可逆
- 会话：双凭证
  * ``zf_at`` access —— 无状态 HMAC 签名串，默认 30 分钟，HttpOnly + SameSite=Lax
  * ``zf_rt`` refresh —— 不透明随机串，默认 7 天，库里只存 sha256
  * 两者都带 credential_version 比对，改密后旧凭证立即失效
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import re
import secrets
import time

import bcrypt

from app.core.config import settings

TOKEN_VERSION = "v2"
_PASSWORD_MIN = 6
_PASSWORD_MAX = 20
_USERNAME_RE = re.compile(r"^[A-Za-z0-9_]{3,20}$")
_EMAIL_RE = re.compile(r"^[^@\s]{1,64}@[^@\s.]+(\.[^@\s.]+)+$")


# ---------------- 密码 ----------------
def hash_password(password: str) -> str:
    raw = password.encode("utf-8")[:72]
    return bcrypt.hashpw(raw, bcrypt.gensalt(rounds=12)).decode("ascii")


def verify_password(password: str, password_hash: str) -> bool:
    if not password_hash:
        return False
    try:
        return bcrypt.checkpw(password.encode("utf-8")[:72], password_hash.encode("ascii"))
    except (ValueError, TypeError):
        return False


def check_password_format(password: str) -> str | None:
    """返回错误提示，None 表示通过。

    规则：6-20 个可见字符；允许空格但不可全为空格（接口文档 API-01）。
    """
    if password is None:
        return "请输入密码"
    if password.strip() == "":
        return "密码不能全为空格"
    if not (_PASSWORD_MIN <= len(password) <= _PASSWORD_MAX):
        return f"密码长度需为 {_PASSWORD_MIN}-{_PASSWORD_MAX} 位"
    if any(ch.isspace() and ch != " " for ch in password):
        return "密码不能包含换行等不可见字符"
    return None


def check_username_format(username: str) -> str | None:
    if not username:
        return "请输入用户名"
    if not _USERNAME_RE.match(username):
        return "用户名需为 3-20 位字母、数字或下划线"
    return None


def check_email_format(email: str) -> str | None:
    if not email:
        return "请输入邮箱"
    if len(email) > 120 or not _EMAIL_RE.match(email):
        return "请输入正确的邮箱地址"
    return None


# ---------------- 会话 Token ----------------
#
# 双凭证模型：
#   access  —— 短期无状态签名串（默认 30 分钟），每次请求都验，过期即失效
#   refresh —— 长期不透明随机串（默认 7 天），只在 /auth/refresh 与网关续期时用，
#              库内存 sha256，泄库也无法直接冒用
# access 载荷形如 ``v2.at.<uid>.<cred_version>.<issued>.<expire>.<sig>``；
# 老版本单 token ``v1.<uid>.<cred_version>.<issued>.<sig>`` 仍能被识别（按 7 天有效），
# 让升级前发出去的 cookie 自然过渡，不会把所有人当场踢下线。

ACCESS = "at"
REFRESH = "rt"


def _sign(payload: str) -> str:
    digest = hmac.new(
        settings.secret_key.encode("utf-8"), payload.encode("ascii"), hashlib.sha256
    ).digest()
    return base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")


def issue_access_token(
    user_id: int, credential_version: int, ttl_seconds: int | None = None
) -> str:
    now = int(time.time())
    ttl = settings.access_token_seconds if ttl_seconds is None else int(ttl_seconds)
    payload = f"{TOKEN_VERSION}.{ACCESS}.{user_id}.{credential_version}.{now}.{now + ttl}"
    return f"{payload}.{_sign(payload)}"


def decode_access_token(token: str | None) -> tuple[int, int] | None:
    """校验签名与过期，返回 (user_id, credential_version)。"""
    if not token:
        return None
    parts = token.split(".")
    if len(parts) == 7 and parts[0] == TOKEN_VERSION and parts[1] == ACCESS:
        payload, signature = ".".join(parts[:6]), parts[6]
        if not hmac.compare_digest(_sign(payload), signature):
            return None
        try:
            user_id, cred_version, expire = int(parts[2]), int(parts[3]), int(parts[5])
        except ValueError:
            return None
        if time.time() > expire:
            return None
        return user_id, cred_version
    return _decode_legacy_token(token)


def _decode_legacy_token(token: str) -> tuple[int, int] | None:
    """兼容 v1 单 token（升级前发的 zf_token），有效期沿用 cookie_max_age_days。"""
    parts = token.split(".")
    if len(parts) != 5 or parts[0] != "v1":
        return None
    payload, signature = ".".join(parts[:4]), parts[4]
    if not hmac.compare_digest(_sign(payload), signature):
        return None
    try:
        user_id = int(parts[1])
        cred_version = int(parts[2])
        issued = int(parts[3])
    except ValueError:
        return None
    if settings.cookie_max_age_days > 0:
        if time.time() - issued > settings.cookie_max_age_days * 86400:
            return None
    return user_id, cred_version


def new_refresh_token() -> str:
    """refresh 明文只回给客户端，库里存它的 sha256。"""
    return secrets.token_urlsafe(32)


def hash_refresh_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def access_max_age_seconds() -> int:
    return settings.access_token_seconds


def refresh_max_age_seconds() -> int:
    return settings.refresh_token_days * 86400


def cookie_max_age_seconds() -> int:
    """老单 token 的兼容有效期（仅供兼容读取逻辑使用）。"""
    return settings.cookie_max_age_days * 86400


def random_token(nbytes: int = 24) -> str:
    return secrets.token_urlsafe(nbytes)