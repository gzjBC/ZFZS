"""启动后在后台把全库标题的拼音索引算一遍。

`pinyin_matches` 是逐行懒算并挂在 `lru_cache` 上的，19k 部番第一次拼音搜索要现场
转换约两秒。这里在服务起来后开一个后台任务预热，用户第一次搜拼音就只剩字符串比对。
"""

from __future__ import annotations

import logging
from asyncio import to_thread

from sqlalchemy import select

from app.core.db import SessionLocal
from app.core.pinyin_search import title_pinyin
from app.core.title_search import title_search_key
from app.models.entities import Anime

logger = logging.getLogger("app.pinyin")


def warm_pinyin_cache() -> int:
    with SessionLocal() as db:
        titles = db.execute(select(Anime.title, Anime.title_orig)).all()
    for title, original in titles:
        title_search_key(title, original)
        title_pinyin(title)
    return len(titles)


async def warm_in_background() -> None:
    try:
        count = await to_thread(warm_pinyin_cache)
    except Exception:  # 预热失败不影响搜索，退化成首次查询时现场计算
        logger.warning("拼音索引预热失败", exc_info=True)
        return
    logger.info("拼音索引预热完成：%d 部标题", count)
