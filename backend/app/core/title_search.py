"""供番剧库和个人追番共用的标题搜索规则。"""

import re
import unicodedata
from functools import lru_cache

from app.core.pinyin_search import is_pinyin_term, numeric_pinyin, pinyin_matches
from app.core.series_alias import expand_query
from app.core.title_synonyms import expand_synonyms
from app.services.title_match import normalize

_DIGITS = str.maketrans("零〇一二两兩三四五六七八九", "0012223456789")
_NUMBER = re.compile(r"[一二三四五六七八九]?十[一二三四五六七八九]?|[零〇一二两兩三四五六七八九]+")
_SEASON = re.compile(
    r"第\s*(\d{1,3})\s*[季期]|(?<![a-z])(?:season|s)\s*(\d{1,3})(?![a-z0-9])|"
    r"(?<!\d)(\d{1,3})\s*季"
)
_PARTICLE = re.compile(r"(?<=[\u3040-\u30ff\u3400-\u9fff\d])[的の](?=[\u3040-\u30ff\u3400-\u9fff])")
_SEASON_SUFFIX = re.compile(r"(.+?)(?:第(\d{1,3})季|(?<!\d)([0-9]{1,2}))")


def _number(match: re.Match[str]) -> str:
    digits = match[0].translate(_DIGITS)
    if "十" in digits:
        tens, ones = digits.split("十")
        return (tens or "1") + (ones or "0")
    return digits


def _variants(text: str) -> str:
    text = unicodedata.normalize("NFKC", text).lower()
    text = _NUMBER.sub(_number, text)
    return _SEASON.sub(lambda m: f"第{int(m[1] or m[2] or m[3])}季", text)


@lru_cache(maxsize=32768)
def title_search_key(title: str, original: str | None) -> tuple[str, frozenset[str]]:
    """分别处理中文名和原名；分隔符防止两个名字的首尾拼成命中。"""
    forms = []
    numbers = set()
    for name in (title, original):
        if name:
            variant = _variants(name)
            numbers.update(re.findall(r"\d+", variant))
            key = normalize(variant)
            forms.extend((key, _PARTICLE.sub("", key)))
    return "\x1f".join(forms), frozenset(numbers)


@lru_cache(maxsize=128)
def _search_terms(query: str) -> tuple[str, ...]:
    terms = dict.fromkeys(key for part in _variants(query).split() if (key := normalize(part)))
    # 纯符号仍由 SQL 原文查找，避免把 "%_" 折叠为 "%"。
    return tuple(terms) if any(ch.isalnum() for ch in query) else ()


@lru_cache(maxsize=512)
def _term_parts(term: str) -> tuple[str, str, str]:
    """拆出可选的季号，同时保留原关键词供字面匹配。"""
    match = _SEASON_SUFFIX.fullmatch(term)
    name, season = term, ""
    if match:
        name = match[1]
        season = f"第{int(match[2] or match[3])}季"
    pinyin = numeric_pinyin(name)
    return name, season, pinyin if is_pinyin_term(pinyin) else ""


def title_matches(title: str, original: str | None, query: str) -> bool:
    key, numbers = title_search_key(title, original)
    groups = expand_query(query)
    if groups:
        # 「系列 + 部数」：组内任一关键词命中即可，所有组都要满足
        return all(any(term in key for term in group) for group in groups)
    terms = _search_terms(query)
    # 每个词独立匹配，允许同一查询里混用拼音、中文、原名和季号。
    for term in terms:
        if term.isdigit():
            if term not in numbers:
                return False
            continue
        if term in key:
            continue
        name, season, pinyin = _term_parts(term)
        if season and season not in key:
            return False
        if name in key or _synonym_hit(name, key):
            continue
        if not pinyin or not pinyin_matches(title, pinyin):
            return False
    return bool(terms)


def _synonym_hit(term: str, key: str) -> bool:
    """`电锯人` 也能搜到《链锯人》：译名不同的同一部番算命中。"""
    expanded = expand_synonyms(term)
    if not expanded:
        return False
    groups, rest = expanded
    if rest and rest not in key:
        return False
    return all(any(alias in key for alias in group) for group in groups)
