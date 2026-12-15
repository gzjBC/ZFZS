"""标题拼音检索：把中文标题转成全拼与首字母，支持 `dianjuren` / `djr` 这类输入。"""

import re
import unicodedata
from functools import lru_cache

from pypinyin import lazy_pinyin

# 只把「至少两个字母的纯英文词」当作拼音候选，避免把 jojo、86 之类误当拼音处理
_PINYIN_TERM = re.compile(r"^[a-z]{2,}$")
# 只给汉字注音：英文/假名/标点原样留在标题里，不能被当成拼音音节
_HAN_RUN = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]+")
_NUMBER_PREFIX = re.compile(r"(?<!\d)([1-9]\d?)(?=[\u3400-\u9fff]|[a-z])")
_DIGITS = "零一二三四五六七八九"


def _spoken_number(match: re.Match[str]) -> str:
    tens, ones = divmod(int(match[1]), 10)
    prefix = ""
    if tens:
        prefix = (_DIGITS[tens] if tens > 1 else "") + "十"
    return prefix + (_DIGITS[ones] if ones else "")


def numeric_pinyin(term: str) -> str:
    """让 3yue 和 sanyue 使用相同的拼音。"""
    return _NUMBER_PREFIX.sub(lambda m: "".join(lazy_pinyin(_spoken_number(m))), term)


def is_pinyin_term(term: str) -> bool:
    return bool(_PINYIN_TERM.match(term))


def _syllables(title: str) -> tuple[str, ...]:
    """把标题里的汉字串逐段转拼音；非汉字部分直接丢掉。

    早先版本让 `errors` 把非汉字原样返回，结果英文标题被拆成单个字母当音节，
    `uren` 能命中 `You're Next`——所以这里先切出汉字串再注音。
    """
    if not title:
        return ()
    items = []
    spoken = _NUMBER_PREFIX.sub(_spoken_number, unicodedata.normalize("NFKC", title))
    for run in _HAN_RUN.findall(spoken):
        for item in lazy_pinyin(run):
            token = item.strip().lower()
            if token.isascii() and token.isalpha():
                items.append(token)
    return tuple(items)


@lru_cache(maxsize=65536)
def title_pinyin(title: str) -> tuple[str, str, tuple[int, ...]] | None:
    """返回（全拼串、首字母串、每个音节在全拼串里的起点）。

    「电锯人 第二季」→ full=`dianjurendierji`、initials=`djrdej`、starts=(0,4,6,8,11,14)。
    """
    words = _syllables(title)
    if not words:
        return None
    full = "".join(words)
    starts = []
    offset = 0
    for word in words:
        starts.append(offset)
        offset += len(word)
    return full, "".join(word[0] for word in words), tuple(starts)


def pinyin_matches(title: str, term: str) -> bool:
    """全拼按子串命中，但必须从某个音节开头起算（`juren` 命中「巨人」，`uren` 不行）；
    首字母只认开头，否则 `djr` 会在长标题中间乱撞（「前哨基地，今日无战事」里就有一段 d-j-r）。"""
    index = title_pinyin(title)
    if index is None:
        return False
    full, initials, starts = index
    if len(term) >= 2 and initials.startswith(term):
        return True
    return term in full and any(full.startswith(term, offset) for offset in starts)
