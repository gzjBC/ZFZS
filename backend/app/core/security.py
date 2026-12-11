"""密码哈希与会话 Cookie 签名。

- 密码：bcrypt（含随机盐），不可逆
- 会话：无状态签名 Cookie ``zf_token``，载荷 = user_id + credential_version + 签发时间
  * HttpOnly + SameSite=Lax，7 天不续期（CLAUDE.md §6）
  * 每次请求比对 credential_version，改密后旧 Cookie 立即失效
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

TOKEN_VERSION = "v1"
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
def _sign(payload: str) -> str:
    digest = hmac.new(
        settings.secret_key.encode("utf-8"), payload.encode("ascii"), hashlib.sha256
    ).digest()
    return base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")


def issue_token(user_id: int, credential_version: int) -> str:
    issued = int(time.time())
    payload = f"{TOKEN_VERSION}.{user_id}.{credential_version}.{issued}"
    return f"{payload}.{_sign(payload)}"


def decode_token(token: str | None) -> tuple[int, int] | None:
    """校验签名与有效期，返回 (user_id, credential_version)。"""
    if not token:
        return None
    parts = token.split(".")
    if len(parts) != 5 or parts[0] != TOKEN_VERSION:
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


def cookie_max_age_seconds() -> int:
    return settings.cookie_max_age_days * 86400


def random_token(nbytes: int = 24) -> str:
    return secrets.token_urlsafe(nbytes)