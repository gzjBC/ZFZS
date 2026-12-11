"""回填 animes.broadcast_time（每周几点更新）与 broadcast_weekday。

两个数据源，取长补短：

1. **B站番剧时间表**（`api.bilibili.com/pgc/web/timeline`）—— 直接给「周几 + 北京时间几点」，
   中文名也是国内通行译名，优先用它。
2. **yuc.wiki 季度番表**（長門番堂）—— 覆盖日本全部新番（含 B站没买的），但时刻是日本时间，
   要减 1 小时换成北京时间；标题排版带 `<br>`，需要拼回来。

匹配靠标题归一化：把「第二季 / 第2期 / Part.2 / Season 2」统一成同一个季号标记，
去掉括号注释和全部标点后比相似度；两边季号都有且不同时直接判为不同番，
避免「第二季」被错配到「第一季」。

用法
----
    $env:PYTHONPATH="F:\\science yjs\\work\\ZFJB\\backend"
    & "D:\\software\\anaconda3\\python.exe" backend/db/sync_airtimes.py            # 写库
    & "D:\\software\\anaconda3\\python.exe" backend/db/sync_airtimes.py --dry-run  # 只看匹配
    & "D:\\science yjs\\work\\ZFJB\\backend" ...
"""

from __future__ import annotations

import argparse
import difflib
import re
import sys
import unicodedata
from dataclasses import dataclass

import httpx
from sqlalchemy import select

from app.core.config import settings
from app.core.db import SessionLocal
from app.models.entities import Anime

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
MIN_SCORE = 0.72

_CN_DIGIT = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "七": 7, "八": 8, "九": 9, "十": 10}
_WEEKDAY_CN = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5, "六": 6, "日": 7, "天": 7}
_DAY_RE = re.compile(r'class="date2">\s*周([一二三四五六日天])')
_ITEM_RE = re.compile(
    r'<p class="imgtext4">\s*(\d{1,2}:\d{2})[^<]*</p>.*?class="date_title_+">(.*?)</td>',
    re.S,
)
_TAG_RE = re.compile(r"<[^>]+>")
_BRACKET_RE = re.compile(r"[（(\[【].*?[)）\]】]")
_SEASON_CN_RE = re.compile(r"第\s*([0-9]+|[一二三四五六七八九十]+)\s*(?:季|期|部分|章|篇|部)")
_SEASON_EN_RE = re.compile(r"(?:season|part|s)\s*\.?\s*([0-9]+)")
_NOISE_RE = re.compile(r"[\s\-—–_·・,，.。:：;；!！?？\"'“”‘’《》<>/\\|~〜★☆]+")


@dataclass
class Slot:
    weekday: int  # 1=周一 … 7=周日，北京时间口径
    time: str  # HH:MM 北京时间
    title: str
    source: str  # bili / yuc


# --------------------------------------------------------------------- 归一化与匹配
def _cn_to_int(raw: str) -> str:
    if raw.isdigit():
        return raw.lstrip("0") or "0"
    return str(_CN_DIGIT.get(raw, raw))


def norm_title(title: str) -> str:
    """去括号注释、季号统一成 @N、去标点，只剩核心名 + 季号标记。"""
    text = unicodedata.normalize("NFKC", str(title or "")).lower()
    text = _BRACKET_RE.sub("", text)
    text = _SEASON_CN_RE.sub(lambda m: "@" + _cn_to_int(m.group(1)), text)
    text = _SEASON_EN_RE.sub(lambda m: "@" + m.group(1), text)
    return _NOISE_RE.sub("", text)


def _season_token(text: str) -> str | None:
    found = re.search(r"@([0-9]+)", text)
    return found.group(1) if found else None


def title_score(left: str, right: str) -> float:
    """归一化后的相似度。

    季号都有且不同 → 0（避免第二季串到第一季）。
    库里有季号、源没有（源泛指同一部）→ 0.95，时间表只列当季在播，可以认；
    源有季号、库里没有 → 0.6，源更可能是新一季，宁可不认。
    """
    a, b = norm_title(left), norm_title(right)
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    sa, sb = _season_token(a), _season_token(b)
    if sa and sb and sa != sb:
        return 0.0
    core_a = re.sub(r"@[0-9]+", "", a)
    core_b = re.sub(r"@[0-9]+", "", b)
    if not core_a or not core_b:
        return 0.0
    if sa and not sb:
        return 0.6
    if core_a == core_b:
        return 0.95 if sb else 0.98  # 只有季号写法不同（第二季 vs 第2期）
    if core_a in core_b or core_b in core_a:
        return 0.9
    return difflib.SequenceMatcher(None, core_a, core_b).ratio()


# --------------------------------------------------------------------- 时间换算
def to_beijing(weekday: int, clock: str) -> tuple[int, str]:
    """日本时间 (周几, HH:MM) → 北京时间；`24:00` 这类跨日写法也吃。"""
    hour, minute = (int(part) for part in clock.split(":"))
    total = (weekday - 1) * 1440 + hour * 60 + minute - 60
    total %= 7 * 1440
    return total // 1440 + 1, f"{total % 1440 // 60:02d}:{total % 60:02d}"


def normalize_clock(clock: str) -> tuple[int, str]:
    """北京时间口径的 `24:00` → (1, '00:00')（跨到第二天，调用方负责加一天）。"""
    hour, minute = (int(part) for part in clock.split(":"))
    shift, hour = divmod(hour, 24)
    return shift, f"{hour:02d}:{minute:02d}"


# --------------------------------------------------------------------- B站时间表
def parse_bili(data: dict) -> list[Slot]:
    """把 timeline 响应转成 Slot；13 天窗口里同一部会重复出现，按 (标题, 周几) 去重。"""
    slots: list[Slot] = []
    seen: set[tuple[str, int]] = set()
    for day in data.get("result") or []:
        weekday = day.get("day_of_week")
        if not isinstance(weekday, int) or not 1 <= weekday <= 7:
            continue
        for episode in day.get("episodes") or []:
            title = str(episode.get("title") or "").strip()
            clock = str(episode.get("pub_time") or "").strip()
            if not title or not re.fullmatch(r"\d{1,2}:\d{2}", clock):
                continue
            shift, clock = normalize_clock(clock)
            weekday_shifted = (weekday - 1 + shift) % 7 + 1
            key = (norm_title(title), weekday_shifted)
            if key in seen:
                continue
            seen.add(key)
            slots.append(Slot(weekday=weekday_shifted, time=clock, title=title, source="bili"))
    return slots


def fetch_bili_slots(*, timeout: float = 25.0, types: tuple[int, ...] = (1, 4)) -> list[Slot]:
    """types=1 番剧、4 国创，两路合并去重。"""
    url = "https://api.bilibili.com/pgc/web/timeline"
    headers = {"User-Agent": UA, "Referer": "https://www.bilibili.com/"}
    slots: list[Slot] = []
    with httpx.Client(timeout=timeout, headers=headers) as client:
        for kind in types:
            try:
                data = client.get(url, params={"types": kind, "before": 6, "after": 6}).json()
            except Exception:  # noqa: BLE001 - 一类失败不影响另一类
                continue
            slots.extend(parse_bili(data))
    return slots


# --------------------------------------------------------------------- yuc.wiki
def season_path(season: str) -> str:
    """2026Q4 → /202610/；季度首月是 1/4/7/10。"""
    year, q = season.upper().split("Q")
    month = {"1": "01", "2": "04", "3": "07", "4": "10"}[q]
    return f"/{year}{month}/"


def previous_season(season: str) -> str:
    year, q = season.upper().split("Q")
    y, qn = int(year), int(q)
    return f"{y - 1}Q4" if qn == 1 else f"{y}Q{qn - 1}"


def _join_title(fragment: str) -> str:
    """`<br>` 是排版硬折行：中文直接接上，中英之间补一个空格。"""
    text = re.sub(r"<br\s*/?>", "\x00", fragment, flags=re.I)
    text = _TAG_RE.sub("", text)
    text = text.replace("&amp;", "&").replace("&nbsp;", " ")
    out = ""
    for part in (p.strip() for p in text.split("\x00")):
        if not part:
            continue
        if out and out[-1].isascii() and part[0].isascii():
            out += " "
        out += part
    return out.strip()


def parse_yuc(html: str) -> list[Slot]:
    marks = [(m.start(), _WEEKDAY_CN[m.group(1)]) for m in _DAY_RE.finditer(html)]
    if not marks:
        return []
    slots: list[Slot] = []
    for m in _ITEM_RE.finditer(html):
        day = [wd for pos, wd in marks if pos < m.start()]
        title = _join_title(m.group(2))
        if not day or not title:
            continue
        weekday, clock = to_beijing(day[-1], m.group(1))
        slots.append(Slot(weekday=weekday, time=clock, title=title, source="yuc"))
    return slots


def fetch_yuc_slots(season: str, *, timeout: float = 25.0) -> list[Slot]:
    url = "https://yuc.wiki" + season_path(season)
    with httpx.Client(proxy=settings.bangumi_proxy or None, timeout=timeout, follow_redirects=True) as client:
        resp = client.get(url, headers={"User-Agent": UA})
        resp.raise_for_status()
        return parse_yuc(resp.text)


# --------------------------------------------------------------------- 写库
def match_and_apply(slots: list[Slot], *, dry_run: bool) -> dict[str, int]:
    stat = {"slots": len(slots), "matched": 0, "updated": 0, "ambiguous": 0, "missed": 0}
    with SessionLocal() as db:
        animes = list(db.scalars(select(Anime).where(Anime.status.in_(("airing", "upcoming")))))
        used: set[int] = set()
        for slot in slots:
            scored = sorted(
                (
                    (max(title_score(slot.title, a.title), title_score(slot.title, a.title_orig or "")), a)
                    for a in animes
                    if a.id not in used
                ),
                key=lambda pair: pair[0],
                reverse=True,
            )
            if not scored or scored[0][0] < MIN_SCORE:
                stat["missed"] += 1
                continue
            if len(scored) > 1 and scored[1][0] >= MIN_SCORE and scored[0][0] - scored[1][0] < 0.03:
                stat["ambiguous"] += 1
                print(f"  [歧义] {slot.title} → {scored[0][1].title} / {scored[1][1].title}")
                continue
            score, anime = scored[0]
            used.add(anime.id)
            stat["matched"] += 1
            if anime.broadcast_time == slot.time and anime.broadcast_weekday == slot.weekday:
                continue
            print(f"  [{slot.source}] {slot.title} → {anime.title} 周{slot.weekday} {slot.time} ({score:.2f})")
            if not dry_run:
                anime.broadcast_time = slot.time
                anime.broadcast_weekday = slot.weekday
                stat["updated"] += 1
        if not dry_run:
            db.commit()
    return stat


def main(argv: list[str] | None = None) -> int:
    from app.core.timeutil import current_quarter

    parser = argparse.ArgumentParser(description="回填每周更新时间（B站时间表 + yuc.wiki）")
    parser.add_argument("--season", help="yuc 只抓指定季度，如 2026Q4；默认当季 + 上季")
    parser.add_argument("--dry-run", action="store_true", help="只打印匹配结果，不写库")
    parser.add_argument("--source", choices=("both", "bili", "yuc"), default="both")
    args = parser.parse_args(argv)

    slots: list[Slot] = []
    if args.source in ("both", "bili"):
        try:
            got = fetch_bili_slots()
            print(f"[INFO] B站时间表 {len(got)} 条")
            slots.extend(got)
        except Exception as exc:  # noqa: BLE001 - 单个源失败不影响整体
            print(f"[WARN] B站时间表抓取失败：{exc}")
    if args.source in ("both", "yuc"):
        seasons = [args.season] if args.season else [current_quarter(), previous_season(current_quarter())]
        for season in seasons:
            try:
                got = fetch_yuc_slots(season)
            except Exception as exc:  # noqa: BLE001
                print(f"[WARN] yuc {season} 抓取失败：{exc}")
                continue
            print(f"[INFO] yuc {season} {len(got)} 条")
            slots.extend(got)

    if not slots:
        print("[WARN] 没有拿到任何时间表")
        return 1

    # B站先来，占位更准；yuc 后面补它没覆盖的（同番已被 used 挡掉）
    stat = match_and_apply(slots, dry_run=args.dry_run)
    print(
        f"[{'DRY' if args.dry_run else 'OK'}] 条目 {stat['slots']} / 匹配 {stat['matched']} / "
        f"写入 {stat['updated']} / 歧义 {stat['ambiguous']} / 库内无对应 {stat['missed']}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())