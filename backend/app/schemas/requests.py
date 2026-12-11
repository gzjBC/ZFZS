"""请求体模型：只做类型与结构校验，业务校验一律在 services 层（保证错误码与文案一致）。"""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class _In(BaseModel):
    model_config = ConfigDict(extra="ignore", str_strip_whitespace=False)


class RegisterIn(_In):
    username: str = ""
    password: str = ""
    password_confirm: str | None = None
    email: str = ""


class LoginIn(_In):
    username: str = ""
    password: str = ""


class ChangePasswordIn(_In):
    current_password: str = ""
    new_password: str = ""
    new_password_confirm: str | None = None


class ChangeEmailIn(_In):
    current_password: str = ""
    email: str = ""


class SettingsPatchIn(_In):
    notify_enabled: bool | None = None


class AiConfigIn(_In):
    """api_key 留空（None）表示沿用已存的 Key；clear_key=True 表示清空。"""

    provider: str = "deepseek"
    base_url: str = ""
    model: str = ""
    api_key: str | None = None
    clear_key: bool = False


class AiConfigTestIn(_In):
    provider: str | None = None
    base_url: str = ""
    model: str = ""
    api_key: str | None = None


class TrackCreateIn(_In):
    anime_id: int | None = None
    status: str | None = "wanted"
    watched_episodes: int | str | float | None = 0


class TrackPatchIn(_In):
    version: int | str | None = None
    status: str | None = None
    watched_episodes: int | str | float | None = None


class AiSummaryIn(_In):
    anime_id: int | None = None
    force: bool = False


class AiReasonIn(_In):
    anime_id: int | None = None
    seed_track_id: int | None = None


class AiTasteIn(_In):
    limit: int = 5
    page: int = 1
    force: bool = False


class AiSearchIn(_In):
    query: str = ""
    page: int = 1
    page_size: int = 20


class AnimeUpsertIn(_In):
    anime: dict[str, Any] = Field(default_factory=dict)
    tags: list[str] | None = None
    external_ids: dict[str, str] | None = None


class SyncRunIn(_In):
    job_type: str = "incremental"
    provider: str = "bangumi"