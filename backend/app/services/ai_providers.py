"""模型服务商预设 + 运行时配置解析。

适配口径：绝大多数国内/外服务商都提供 **OpenAI 兼容** 的
``POST {base_url}/chat/completions``（Bearer 鉴权、messages 数组、choices 回包），
所以这里不写多套协议分支，只要求 (base_url, model, api_key) 三件套，
DeepSeek / 通义百炼 / 智谱 / Kimi / OpenAI / 硅基流动 / OpenRouter / 本地 Ollama
都能走同一条调用链；用户也可以选「自定义」填任何兼容网关。

优先级：用户自己填的 Key > .env 里的全局 Key（保留给旧数据和看板演示用）。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from sqlalchemy.orm import Session

from app.core import crypto
from app.core.config import settings
from app.models.entities import User
from app.repositories import ai_configs as ai_config_repo

logger = logging.getLogger("app.ai.providers")

UNLIMITED = "unlimited"


@dataclass(frozen=True)
class Provider:
    id: str
    name: str
    base_url: str
    model: str
    key_hint: str
    needs_key: bool = True

    def as_dict(self) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "base_url": self.base_url,
            "model": self.model,
            "key_hint": self.key_hint,
            "needs_key": self.needs_key,
        }


PROVIDERS: tuple[Provider, ...] = (
    Provider(
        "deepseek",
        "DeepSeek",
        "https://api.deepseek.com",
        "deepseek-chat",
        "platform.deepseek.com 创建，形如 sk- 开头",
    ),
    Provider(
        "dashscope",
        "通义千问（阿里云百炼）",
        "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "qwen-plus",
        "阿里云百炼控制台创建，形如 sk- 开头",
    ),
    Provider(
        "zhipu",
        "智谱 GLM",
        "https://open.bigmodel.cn/api/paas/v4",
        "glm-4-flash",
        "bigmodel.cn 创建，常见为 id.secret 形式",
    ),
    Provider(
        "moonshot",
        "Kimi（月之暗面）",
        "https://api.moonshot.cn/v1",
        "moonshot-v1-8k",
        "platform.moonshot.cn 创建",
    ),
    Provider(
        "openai",
        "OpenAI",
        "https://api.openai.com/v1",
        "gpt-4o-mini",
        "platform.openai.com 创建（国内需自备代理）",
    ),
    Provider(
        "siliconflow",
        "硅基流动 SiliconFlow",
        "https://api.siliconflow.cn/v1",
        "Qwen/Qwen2.5-7B-Instruct",
        "cloud.siliconflow.cn 创建，有免费额度",
    ),
    Provider(
        "openrouter",
        "OpenRouter（聚合）",
        "https://openrouter.ai/api/v1",
        "deepseek/deepseek-chat",
        "openrouter.ai 创建，可调各家模型",
    ),
    Provider(
        "ollama",
        "本地 Ollama",
        "http://127.0.0.1:11434/v1",
        "qwen2.5:7b",
        "本地部署，Key 可留空",
        needs_key=False,
    ),
    Provider(
        "custom",
        "自定义（OpenAI 兼容）",
        "",
        "",
        "任何兼容 /chat/completions 的服务",
    ),
)

PROVIDER_MAP: dict[str, Provider] = {p.id: p for p in PROVIDERS}
DEFAULT_PROVIDER = "deepseek"


def provider_list() -> list[dict]:
    return [p.as_dict() for p in PROVIDERS]


@dataclass(frozen=True)
class AIConfig:
    provider: str
    base_url: str
    model: str
    api_key: str
    source: str  # "user" | "global"

    @property
    def timeout(self) -> float:
        return settings.deepseek_timeout


def _normalize_base(url: str) -> str:
    """去掉末尾斜杠；用户把 /chat/completions 也粘进来时剥掉，只留根路径。"""
    value = (url or "").strip().rstrip("/")
    for suffix in ("/chat/completions", "/completions"):
        if value.endswith(suffix):
            value = value[: -len(suffix)].rstrip("/")
    return value


def resolve(db: Session, user: User | None) -> AIConfig | None:
    """取该用户实际可用的模型配置；都不可用时返回 None（调用方转 2100）。"""
    if user is not None:
        row = ai_config_repo.get(db, user.id)
        if row is not None:
            key = crypto.decrypt(row.api_key_enc)
            provider = PROVIDER_MAP.get(row.provider)
            needs_key = provider.needs_key if provider else True
            if key or not needs_key:
                base = _normalize_base(row.base_url)
                if base and row.model:
                    return AIConfig(
                        provider=row.provider,
                        base_url=base,
                        model=row.model,
                        api_key=key,
                        source="user",
                    )
    if settings.ai_enabled and settings.deepseek_api_key:
        return AIConfig(
            provider="deepseek",
            base_url=_normalize_base(settings.deepseek_base_url),
            model=settings.deepseek_model,
            api_key=settings.deepseek_api_key,
            source="global",
        )
    return None