"""用户自己的模型服务配置：读取（脱敏）/ 保存 / 连通性测试。

对外只暴露三件东西：预设列表、当前配置（Key 只回脱敏串）、一次真实的小请求探活。
明文 Key 不出后端。
"""

from __future__ import annotations

import time

import httpx
from sqlalchemy.orm import Session

from app.core import crypto, errors
from app.core.config import settings
from app.core.errors import AppError
from app.models.entities import User
from app.repositories import ai_configs as repo
from app.services import ai_providers

_PROBE_MESSAGES = [{"role": "user", "content": "只回复两个字：收到"}]
_PROBE_TIMEOUT = 20.0


def _row_or_default(db: Session, user_id: int) -> dict:
    row = repo.get(db, user_id)
    if row is None:
        preset = ai_providers.PROVIDER_MAP[ai_providers.DEFAULT_PROVIDER]
        return {
            "provider": preset.id,
            "base_url": preset.base_url,
            "model": preset.model,
            "has_key": False,
            "key_masked": "",
            "updated_at": None,
        }
    key = crypto.decrypt(row.api_key_enc)
    return {
        "provider": row.provider,
        "base_url": row.base_url,
        "model": row.model,
        "has_key": bool(key),
        "key_masked": crypto.mask(key),
        "updated_at": row.updated_at,
    }


def overview(db: Session, user: User) -> dict:
    cfg = ai_providers.resolve(db, user)
    return {
        "providers": ai_providers.provider_list(),
        "config": _row_or_default(db, user.id),
        "active": {
            "enabled": cfg is not None,
            "source": cfg.source if cfg else None,  # user = 用自己的 Key，global = 用服务器默认
            "model": cfg.model if cfg else None,
            "provider": cfg.provider if cfg else None,
        },
        "global_fallback": bool(settings.ai_enabled and settings.deepseek_api_key),
    }


def save(
    db: Session,
    user: User,
    *,
    provider: str,
    base_url: str = "",
    model: str = "",
    api_key: str | None = None,
    clear_key: bool = False,
) -> dict:
    provider_id = (provider or ai_providers.DEFAULT_PROVIDER).strip()
    if provider_id not in ai_providers.PROVIDER_MAP:
        raise errors.invalid("不支持的服务商")
    preset = ai_providers.PROVIDER_MAP[provider_id]

    base = ai_providers._normalize_base(base_url or preset.base_url)
    if not base:
        raise errors.invalid("请填写接口地址 Base URL")
    if not base.startswith(("http://", "https://")):
        raise errors.invalid("接口地址必须以 http:// 或 https:// 开头")

    name = (model or preset.model).strip()
    if not name:
        raise errors.invalid("请填写模型名")

    key: str | None
    if clear_key:
        key = ""
    elif api_key is None or api_key == "":
        key = None  # 留空 = 沿用已存的 Key，避免每次改模型都重填
    else:
        key = api_key.strip()

    if key is not None and key and len(key) > 256:
        raise errors.invalid("API Key 过长，请检查是否粘贴错了")

    repo.save(
        db,
        user.id,
        provider=provider_id,
        base_url=base,
        model=name,
        api_key=key,
    )
    db.commit()
    return overview(db, user)


def _probe(cfg: ai_providers.AIConfig) -> dict:
    """向配置的服务商发一次最小请求，把常见失败翻译成人话。"""
    url = f"{cfg.base_url}/chat/completions"
    headers = {"Content-Type": "application/json"}
    if cfg.api_key:
        headers["Authorization"] = f"Bearer {cfg.api_key}"
    payload = {"model": cfg.model, "messages": _PROBE_MESSAGES, "stream": False}
    started = time.perf_counter()
    try:
        with httpx.Client(timeout=_PROBE_TIMEOUT) as client:
            resp = client.post(url, json=payload, headers=headers)
    except httpx.TimeoutException:
        return {"ok": False, "code": errors.AI_TIMEOUT, "message": "连接超时，检查网络或接口地址"}
    except httpx.HTTPError as exc:
        return {
            "ok": False,
            "code": errors.AI_FAILED,
            "message": f"无法连接该地址：{type(exc).__name__}",
        }

    latency = int((time.perf_counter() - started) * 1000)
    if resp.status_code in (401, 403):
        return {"ok": False, "code": errors.AI_FAILED, "message": "API Key 无效或没有权限"}
    if resp.status_code == 404:
        return {
            "ok": False,
            "code": errors.AI_FAILED,
            "message": "接口地址或模型名不存在（404），检查 Base URL 是否带 /v1",
        }
    if resp.status_code == 429:
        return {"ok": False, "code": errors.AI_UPSTREAM_LIMITED, "message": "Key 有效但被限流了，稍后再试"}
    if resp.status_code >= 400:
        detail = ""
        try:
            body = resp.json()
            err = body.get("error")
            detail = (err.get("message") if isinstance(err, dict) else str(err) or "") or ""
        except Exception:  # noqa: BLE001 - 上游返回非 JSON 时只要状态码
            detail = (resp.text or "")[:120]
        return {
            "ok": False,
            "code": errors.AI_FAILED,
            "message": f"上游返回 {resp.status_code}" + (f"：{detail[:120]}" if detail else ""),
        }

    try:
        body = resp.json()
        text = (body.get("choices", [{}])[0].get("message", {}).get("content") or "").strip()
        used_model = body.get("model") or cfg.model
    except Exception:  # noqa: BLE001 - 有的网关回非标准 JSON，能 200 就算通
        text, used_model = "", cfg.model

    if not text:
        return {
            "ok": False,
            "code": errors.AI_FAILED,
            "message": "接口可访问但没返回内容，可能模型名不支持 chat 接口",
        }
    return {"ok": True, "latency_ms": latency, "model": used_model, "reply": text[:40]}


def test(
    db: Session,
    user: User,
    *,
    provider: str | None = None,
    base_url: str = "",
    model: str = "",
    api_key: str | None = None,
) -> dict:
    """先用「还没保存的输入」测，缺的字段回落到已存的配置。"""
    cfg = None
    if provider:
        provider_id = provider.strip()
        preset = ai_providers.PROVIDER_MAP.get(provider_id)
        if preset is None:
            raise errors.invalid("不支持的服务商")
        base = ai_providers._normalize_base(base_url or preset.base_url)
        name = (model or preset.model).strip()
        key = api_key.strip() if isinstance(api_key, str) and api_key.strip() else None
        if key is None:
            row = repo.get(db, user.id)
            key = crypto.decrypt(row.api_key_enc) if row else ""
        if not base or not name:
            raise errors.invalid("请先填写接口地址和模型名")
        cfg = ai_providers.AIConfig(
            provider=provider_id, base_url=base, model=name, api_key=key or "", source="user"
        )
    else:
        cfg = ai_providers.resolve(db, user)
        if cfg is None:
            raise AppError(errors.AI_DISABLED, "还没有可用的配置", data={"enabled": False})

    result = _probe(cfg)
    result["provider"] = cfg.provider
    result["base_url"] = cfg.base_url
    result["model"] = cfg.model
    return result