"""第三方数据源适配器。

约定：
- 每个 provider 暴露 ``fetch_*`` 纯函数，返回可直接喂给 ``upsert_anime`` 的行：
  ``{"external_ids": {"bangumi": "123"}, "title": ..., "current_episodes": N, ...}``
- HTTP 细节（鉴权、重试、超时）封在本层，服务层只关心「拿到几行」。
- 上游异常一律转成 ``ProviderError``，由 ``services/sync.run_sync`` 落 sync_jobs(status=failed)。
- **不编造数据**：上游没给的字段就不写，绝不填默认剧情。
"""

from __future__ import annotations

from .base import ProviderError, ProviderUnavailable

__all__ = ["ProviderError", "ProviderUnavailable"]