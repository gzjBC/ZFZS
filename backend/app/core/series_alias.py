"""「系列 + 部数」→ 关键词的别名表（搜索用）。

为什么需要
----------
长篇系列的第 N 部经常另有独立标题：JOJO 第 7 部叫《飙马野郎》（原名
`スティール・ボール・ラン`），库里这条记录里**根本没有数字 7**。
用户输入 `jojo7` / `jojo 第七部` 时纯字面匹配永远 0 条，会被当成「搜不到」。

做法
----
维护一张小表：系列别名 → {部数: 该部标题里必然出现的关键词}。
命中「别名 + 部数」的查询就展开成若干「必含关键词组」，逐组校验：
组内任一命中即可，所有组都要满足。

只收录「部名与系列名不同 / 部名不带数字」的系列，正常带数字的续作
（`石之海 第2部分`、`进击的巨人 最终季 Part.2`）靠既有的数字归一化就能命中，
不需要进表。新增系列时按同样结构追加即可，匹配逻辑不用改。
"""

from __future__ import annotations

import re
import unicodedata
from functools import lru_cache

_CN_DIGITS = str.maketrans("〇零一二两三四五六七八九", "001223456789")
_PART_SUFFIX = re.compile(r"^第?([0-9]{1,2}|[〇零一二两三四五六七八九]{1,2})[部季期]?$")
_SEPARATORS = re.compile(r"[\s\-—_·・]+")

_JOJO_PARTS = {
    1: ("幻影血脉", "ファントムブラッド", "phantomblood"),
    2: ("战斗潮流", "バトルテンデンシー", "battletendency"),
    3: ("星尘斗士", "スターダストクルセイダース", "stardustcrusaders"),
    4: ("不灭钻石", "ダイヤモンドは砕けない", "diamondisunbreakable"),
    5: ("黄金之风", "黄金の風", "goldenwind"),
    6: ("石之海", "ストーンオーシャン", "stoneocean"),
    7: ("飙马野郎", "スティール・ボール・ラン", "steelballrun"),
    8: ("jojolion", "福音"),
    9: ("jojolands",),
}

# 键是归一化后的系列别名（小写、无空格），值是 {部数: 关键词组}
SERIES_PARTS: dict[str, dict[int, tuple[str, ...]]] = {
    "jojo": _JOJO_PARTS,
    "ジョジョ": _JOJO_PARTS,
}

# 系列本身在标题里的常见写法（组 1：任一命中即可）
SERIES_NAMES: dict[str, tuple[str, ...]] = {
    "jojo": ("jojo", "ジョジョ", "飙马野郎"),
    "ジョジョ": ("ジョジョ", "jojo", "飙马野郎"),
}


def _compact(text: str) -> str:
    return _SEPARATORS.sub("", unicodedata.normalize("NFKC", text or "").lower())


@lru_cache(maxsize=128)
def expand_query(query: str) -> tuple[tuple[str, ...], ...] | None:
    """把「系列 + 部数」展开成若干必含关键词组；不像这类查询就返回 None。

    支持的写法：`jojo7`、`jojo 7`、`JOJO第七部`、`jojo 第 7 部`、`jojo S7`。
    """
    compact = _compact(query)
    if not compact:
        return None
    for alias, parts in SERIES_PARTS.items():
        if not compact.startswith(alias):
            continue
        rest = compact[len(alias):]
        if rest.startswith("season"):
            rest = rest[len("season"):]
        elif rest.startswith("s") and rest[1:].isdigit():
            rest = rest[1:]
        match = _PART_SUFFIX.match(rest)
        if not match:
            continue
        raw = match.group(1)
        number = int(raw.translate(_CN_DIGITS)) if not raw.isdigit() else int(raw)
        keywords = parts.get(number)
        if not keywords:
            # 部数没收录：交给普通匹配，不要凭猜测返回一堆无关结果
            return None
        names = SERIES_NAMES.get(alias, (alias,))
        return (tuple(dict.fromkeys(names)), tuple(keywords))
    return None
