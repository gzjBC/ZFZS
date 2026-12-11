"""统一配置出口：只从环境变量（或 backend/.env）读取，代码内不出现硬编码地址与密钥。

对应 CLAUDE.md §4「配置只从环境变量读，app/core/config.py 统一出口」。
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

# backend/ 目录（app/core/config.py -> core -> app -> backend）
BACKEND_DIR = Path(__file__).resolve().parents[2]
PROMPTS_DIR = Path(__file__).resolve().parents[1] / "prompts"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=str(BACKEND_DIR / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # --- 基础 ---
    app_name: str = "追番助手"
    env: str = "dev"
    debug: bool = True
    api_prefix: str = "/api/v1"
    log_level: str = "INFO"

    # --- 数据库 ---
    db_path: str = "star_dream.db"  # 相对 backend/；可用绝对路径覆盖
    sql_echo: bool = False

    # --- 会话 ---
    secret_key: str = "dev-secret-change-me-in-production"
    cookie_name: str = "zf_token"
    cookie_secure: bool = False
    cookie_samesite: str = "lax"
    cookie_max_age_days: int = 7

    # --- CORS：开发期前端 8080；file:// 直开时 Origin 为字符串 "null" ---
    cors_origins: str = (
        "http://localhost:8080,http://127.0.0.1:8080,http://localhost:3000,null"
    )

    # --- 限流 ---
    register_rate_limit: int = 10  # 次/分钟/IP
    login_rate_limit: int = 10
    ai_rate_limit: int = 20  # 次/分钟/用户

    # --- 内部接口 ---
    internal_token: str = "dev-internal-token"

    # --- 业务参数 ---
    stalled_after_days: int = 90
    current_season_override: str = ""  # 形如 2026Q4，留空按系统时间推导
    timezone_offset_hours: int = 8
    maintenance_enabled: bool = True
    notification_retention_days: int = Field(default=90, ge=1)
    # 每天几点跑「番剧数据更新」（本地时区，HH:MM）。到点才跑；当天错过会在下一轮补跑。
    daily_sync_at: str = "04:00"
    # 每日更新时是否按当前季度补番（走 Bangumi 季度检索，能自动把当季新番拉进库）
    daily_season_sync: bool = True

    # --- 个人媒体库，两个值均配置后开放给指定账号 ---
    media_root: str = ""
    media_owner_user_id: int = Field(default=0, ge=0)
    mikan_base_url: str = "https://mikanani.me"
    mikan_timeout: float = Field(default=6.0, gt=0, le=30)
    mikan_cache_seconds: int = Field(default=900, ge=60)

    # --- 第三方数据源：Bangumi（默认关闭；开启需 Access Token，见 README） ---
    bangumi_enabled: bool = False
    bangumi_token: str = ""
    bangumi_base_url: str = "https://api.bgm.tv"
    bangumi_user_agent: str = "zhuifan-assistant/1.0 (local dev)"
    bangumi_timeout: float = 20.0
    bangumi_max_subjects: int = 30  # 单次同步最多处理多少部，防打爆上游
    # 上游需要走代理才能访问时填这里（如 http://127.0.0.1:7890）。
    # 留空则直连；httpx 仍会自动读取 HTTP_PROXY / HTTPS_PROXY 环境变量。
    bangumi_proxy: str = ""
    # full 模式额外按这些关键词去搜新番（逗号分隔）；留空则 full 等同 incremental。
    bangumi_full_keywords: str = ""

    # --- AI（P1，默认关闭） ---
    ai_enabled: bool = False
    deepseek_api_key: str = ""
    deepseek_base_url: str = "https://api.deepseek.com"
    deepseek_model: str = "deepseek-chat"
    deepseek_timeout: float = 60.0

    @property
    def db_file(self) -> Path:
        p = Path(self.db_path)
        return p if p.is_absolute() else (BACKEND_DIR / p)

    @property
    def database_url(self) -> str:
        return f"sqlite:///{self.db_file.as_posix()}"

    @property
    def cors_origin_list(self) -> list[str]:
        return [x.strip() for x in self.cors_origins.split(",") if x.strip()]


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
