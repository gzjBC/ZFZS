"""对称加解密：用来存用户自己填的 AI API Key。

为什么不能只存哈希：哈希不可逆，调用上游时需要明文还原出 Key 放进 Authorization 头。
所以这里用可逆的 Fernet（AES-128-CBC + HMAC），密钥由 ``settings.secret_key`` 派生，
不额外引入必须单独保管的密钥文件；换 SECRET_KEY 等于让所有已存 Key 失效（重新填一次即可）。

安全边界：Key 只在后端内存里解密，任何接口一律只回脱敏串（``sk-****abcd``）。
"""

from __future__ import annotations

import base64
import hashlib
import logging

from cryptography.fernet import Fernet, InvalidToken

from app.core.config import settings

logger = logging.getLogger("app.crypto")

_SALT = b"zhuifan-ai-key-v1"


def _fernet() -> Fernet:
    """由 SECRET_KEY 稳定派生 32 字节密钥（同一次部署内始终一致）。"""
    digest = hashlib.pbkdf2_hmac(
        "sha256", settings.secret_key.encode("utf-8"), _SALT, 120_000
    )
    return Fernet(base64.urlsafe_b64encode(digest))


def encrypt(plain: str) -> str:
    if not plain:
        return ""
    return _fernet().encrypt(plain.encode("utf-8")).decode("ascii")


def decrypt(token: str) -> str:
    """解不开时返回空串（例如换过 SECRET_KEY），调用方按「未配置」处理。"""
    if not token:
        return ""
    try:
        return _fernet().decrypt(token.encode("ascii")).decode("utf-8")
    except (InvalidToken, ValueError):
        logger.warning("AI Key 解密失败，可能是 SECRET_KEY 变更，需重新填写")
        return ""


def mask(secret: str) -> str:
    """脱敏展示：sk-1234567890abcd -> sk-1****abcd"""
    if not secret:
        return ""
    if len(secret) <= 8:
        return "*" * len(secret)
    return f"{secret[:4]}****{secret[-4:]}"