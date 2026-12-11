"""provider 层的公共异常与协议。"""

from __future__ import annotations


class ProviderError(RuntimeError):
    """上游调用失败（网络 / 鉴权 / 5xx）。服务层据此把 sync_jobs 标记为 failed。"""


class ProviderUnavailable(ProviderError):
    """未启用或未配置凭证——这种情况不算失败，同步任务按「取不到数据」正常结束。"""