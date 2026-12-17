"""标题匹配打分：把库里的人工番剧名对齐到上游候选（校准 external_id 用）。

纯函数，不碰数据库、不发请求，便于单测。

打分口径
--------
- 名字归一化后完全相同 → 1.0
- 一方是另一方的子串（「芙莉莲」/「葬送的芙莉莲」）→ 0.9
- 其余按 ``difflib`` 相似度
- 类型不一致扣 0.2，年份差 ≥2 年扣 0.2，扣完不低于 0

之所以不直接用「搜索第一条」，是因为上游排序按热度，续作 / 外传 / 同人常排在正传前面
（真实搜索「葬送的芙莉莲」时，第 2、4、6 条都是外传和同人）。
"""

from __future__ import annotations

import difflib
import re
import unicodedata
from typing import Any, Mapping, Sequence

_PUNCT = re.compile(r"[\s\-—–_·・,，.。:：;；!！?？\"'“”‘’()（）\[\]【】《》<>/\\|~〜]+")

# 上游 platform（原始值）→ 库里的 anime.type
_PLATFORM_TO_TYPE = {
    "tv": "tv",
    "web": "tv",
    "ova": "ova",
    "剧场版": "movie",
    "movie": "movie",
    "动画电影": "movie",
}


def series_keyword(title: str) -> str:
    """只为上游搜索去掉末尾的季号。匹配和绑定仍使用原始标题与作品标识。"""
    base = re.sub(
        r"\s*(?:第\s*[0-9一二三四五六七八九十百两]+\s*[季期]|\bseason\s*\d+|\s+S\d+)\s*$",
        "", title, flags=re.I,
    ).strip()
    return base if len(base) >= 2 else title


def normalize(title: Any) -> str:
    """全角转半角、转小写、去标点空格。中文字符本身不受影响。"""
    text = unicodedata.normalize("NFKC", str(title or "")).lower()
    return _PUNCT.sub("", text)


def similarity(left: Any, right: Any) -> float:
    a, b = normalize(left), normalize(right)
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    if a in b or b in a:
        return 0.9
    return difflib.SequenceMatcher(None, a, b).ratio()


def year_of(raw: Any) -> int | None:
    text = str(raw or "")[:4]
    return int(text) if text.isdigit() else None


def candidate_names(candidate: Mapping[str, Any]) -> list[str]:
    """兼容上游原始 subject（name_cn / name）和 provider 解析后的行（title）。"""
    names = [candidate.get("name_cn"), candidate.get("name"), candidate.get("title")]
    return [str(n) for n in names if n]


def _candidate_type(candidate: Mapping[str, Any]) -> str | None:
    mapped = candidate.get("type")
    if mapped:
        return str(mapped)
    platform = str(candidate.get("platform") or "").strip().lower()
    return _PLATFORM_TO_TYPE.get(platform)


def _candidate_date(candidate: Mapping[str, Any]) -> Any:
    return candidate.get("date") or candidate.get("broadcast_start_date")


def score_candidate(
    query_title: str,
    candidate: Mapping[str, Any],
    *,
    query_type: str | None = None,
    query_year: int | None = None,
) -> tuple[float, list[str]]:
    """返回 ``(分数, 扣分原因)``。"""
    best = max((similarity(query_title, n) for n in candidate_names(candidate)), default=0.0)
    notes: list[str] = []

    cand_type = _candidate_type(candidate)
    if query_type and cand_type and cand_type != query_type:
        best -= 0.2
        notes.append(f"类型不同({cand_type}≠{query_type})")

    cand_year = year_of(_candidate_date(candidate))
    if query_year and cand_year and abs(cand_year - query_year) >= 2:
        best -= 0.2
        notes.append(f"年份差{abs(cand_year - query_year)}年")

    return max(0.0, min(1.0, best)), notes


def pick_best(
    query_title: str,
    candidates: Sequence[Mapping[str, Any]],
    *,
    query_type: str | None = None,
    query_year: int | None = None,
) -> tuple[Mapping[str, Any] | None, float, list[str]]:
    """挑分数最高的候选；同分取先出现的（上游排序靠前，通常更主流）。"""
    best: Mapping[str, Any] | None = None
    best_score = 0.0
    best_notes: list[str] = []
    for item in candidates:
        score, notes = score_candidate(query_title, item, query_type=query_type, query_year=query_year)
        if score > best_score:
            best, best_score, best_notes = item, score, notes
    return best, best_score, best_notes


def fallback_keywords(title: str) -> list[str]:
    """整标题搜不到时依次退化的关键词：去括号副标题 → 首个空格分段。"""
    base = re.split(r"[（(【\[]", str(title or ""))[0].strip()
    parts = base.split()
    first = parts[0] if parts else ""
    out: list[str] = []
    for key in (base, first):
        if key and key != str(title or "").strip() and key not in out:
            out.append(key)
    return out
