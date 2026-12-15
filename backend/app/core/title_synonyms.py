"""同一部番的不同译名 → 关键词组（搜索用）。

为什么需要
----------
库里的番名来自上游，同一部作品常有多种中文译名：《电锯人》和《链锯人》是同一部，
《海贼王》和《航海王》也是。用户按自己记得的叫法搜，另一条记录就搜不到，
看起来像「没有收录」。

做法
----
维护若干「同义组」，组内任一名字命中就等价于命中该组。例如搜「电锯人」时会展开成
`电锯人 | 链锯人 | チェンソーマン`，组内任一出现即算命中。

收录口径
--------
只收敛**库里确实并存、且互相不是子串**的叫法（`电锯人` / `链锯人`）；
像「辉夜大小姐想让我告白」与「辉夜大小姐」本身互为子串，不需要进表。
名字一律写归一化形式（小写、无空格标点），与 `title_search.title_search_key` 同一口径；
日文原名可以一并写进来，因为搜到的记录常常只有原名匹配。

新增同义组时按同样结构追加即可，匹配逻辑不用改。
"""

from __future__ import annotations

from functools import lru_cache

from app.core.pinyin_search import title_pinyin

# 每个 tuple 是一组等价叫法；至少 3 个字的名字单独成条，避免短词到处误命中
SYNONYM_GROUPS: tuple[tuple[str, ...], ...] = (
    ("电锯人", "链锯人", "チェンソーマン", "chainsawman"),
    ("海贼王", "航海王", "onepiece"),
    ("宝可梦", "精灵宝可梦", "ポケットモンスター", "pokemon"),
    ("转生史莱姆", "关于我转生变成史莱姆这档事", "転生したらスライムだった件"),
)

# 别名 → 所属组；同一组内多个别名指向同一个 tuple
_ALIASES: tuple[tuple[str, tuple[str, ...]], ...] = tuple(
    sorted(
        ((alias, group) for group in SYNONYM_GROUPS for alias in group),
        key=lambda item: len(item[0]),
        reverse=True,  # 长名优先，避免短名先把长名切碎
    )
)
_PINYIN_ALIASES = {
    index[0]: group for alias, group in _ALIASES if (index := title_pinyin(alias))
}


@lru_cache(maxsize=4096)
def expand_synonyms(term: str) -> tuple[tuple[tuple[str, ...], ...], str] | None:
    """把归一化后的单个关键词展开成「若干必含组 + 剩余文字」。

    返回 `None` 表示这个词没有任何同义组。剩余文字是被别名占掉之后剩下的部分，
    例如「剧场版电锯人」→ (组[电锯人,链锯人,…], "剧场版")，两段都要命中。
    """
    if not term:
        return None
    if term in _PINYIN_ALIASES:
        return (_PINYIN_ALIASES[term],), ""
    groups: list[tuple[str, ...]] = []
    rest = term
    for alias, group in _ALIASES:
        if alias not in rest:
            continue
        rest = rest.replace(alias, "")
        if group not in groups:
            groups.append(group)
    if not groups:
        return None
    return tuple(groups), rest
