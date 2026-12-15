"""解析常见剧集编号。标题歧义交由用户确认。"""

import re
import unicodedata

_RANGE = re.compile(
    r"(?<!\d)(?:S\d{1,2}E|EP?)?(\d{1,3})\s*(?:-|~|—|至)\s*"
    r"(?:S\d{1,2}E|EP?)?(\d{1,3})(?!\d)",
    re.I,
)
_COMBINED = re.compile(
    r"(?:S\d{1,2}E|\bEP?\s*|第\s*|(?<![\w.]))(\d{1,3})\s*\+\s*"
    r"(?:S\d{1,2}E|EP?)?(\d{1,3})(?![\da-z])",
    re.I,
)
_COLLECTION = re.compile(r"合集|全集|全[ ]*\d{1,3}[ ]*[话集]|(?:\b(?:batch|complete)\b)", re.I)
_EXPLICIT = re.compile(
    r"(?:\bS\d{1,2}E|\bEP?\s*|\bEpisode\s+|第\s*)(\d{1,3})(?!\d)|"
    r"\[(\d{1,3})(?:v\d+)?\]|(?:\s-\s)(\d{1,3})(?!\d)",
    re.I,
)


def identify(title: str) -> tuple[int | None, bool]:
    """返回单集编号和是否为合集。"""
    text = unicodedata.normalize("NFKC", title)
    if _COLLECTION.search(text) or any(
        int(a) < int(b) for pattern in (_RANGE, _COMBINED) for a, b in pattern.findall(text)
    ):
        return None, True
    numbers = {int(value) for fields in _EXPLICIT.findall(text) for value in fields if value and int(value)}
    if not numbers and re.fullmatch(r"\d{1,3}", text.strip()) and int(text):
        numbers.add(int(text))
    return (numbers.pop() if len(numbers) == 1 else None), False
