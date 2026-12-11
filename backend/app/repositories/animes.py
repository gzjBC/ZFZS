"""番剧仓储：列表、季度、筛选项、标签批量取。

所有查询只返回 is_available=1 的番剧（除后台补录/同步场景）。
"""

from __future__ import annotations

from collections import defaultdict
from datetime import timedelta
import re
from typing import Iterable

from sqlalchemy import Select, distinct, func, or_, select
from sqlalchemy.orm import Session

from app.core.timeutil import current_quarter, local_today, quarter_end, quarter_start
from app.models.entities import Anime, AnimeExternalId, AnimeTag, Tag, UserTrack

SORT_BROADCAST = "broadcast_desc"

# 筛选项里要剔除的"非类型"标签：纯年份（2023 / 2023年10月）与纯拉丁
# （MAPPA、A-1Pictures、Netflix、TV 这类制作公司 / 形态 / 品牌）
_NOISE_TAG = re.compile(r"^(\d{4}|[A-Za-z0-9\-.+\s]+$)")
# 作品形态已有独立的 format 字段，不该出现在"类型"筛选里；
# 后面几个是 Bangumi 把导演 / 出版社也当 tag 写进来的历史脏数据，按名精确剔除。
# 长期解法是给 tags 表加 category 字段，这里先做最小闭环。
_BLOCKED_TAG_NAMES = {
    "TV", "剧场版", "OVA", "动画电影", "WEB", "真人版",
    "新海誠", "新海诚", "芳文社",
    # 全量收录 1.9 万部后 Bangumi 的 tag 噪声会成倍放大，下面几类明确不是"作品类型"
    "短片", "泡面番", "动态漫", "PV", "CM", "MV", "广播剧", "有声漫画",
    "欧美", "中国", "日本", "美国", "韩国", "法国", "英国", "德国", "国产",
    "3D", "2D", "定格动画", "水墨", "黑白",
    "童年", "怀旧", "完结", "连载中", "新番", "老番", "剧场版动画",
    "百合向", "女性向", "男性向", "成人向", "一般向",
}
# 「类型」筛选项改成白名单：只放真正的题材 / 风格 / 来源词。
# 黑名单永远追不上 Bangumi 的 tag 长尾（1.9 万部跑出来 1.1 万个 tag，
# 其中大量是地区、年代、媒介、制作公司），白名单才能保证筛选条干净。
_TYPE_VOCAB = {
    # 题材
    "奇幻", "科幻", "战斗", "冒险", "悬疑", "推理", "恋爱", "日常", "搞笑",
    "校园", "青春", "历史", "剧情", "公路片", "音乐", "偶像", "运动", "机甲",
    "美食", "萌系", "后宫", "猎奇", "恐怖", "惊悚", "犯罪", "职场", "军事",
    "战争", "童话", "亲子", "教育", "武侠", "仙侠", "玄幻", "灵异", "悬疑推理",
    # 风格
    "热血", "治愈", "百合", "轻百合", "致郁", "沙雕", "温情", "黑暗", "群像",
    # 来源
    "漫画改", "漫改", "原创", "轻小说改", "游戏改", "小说改", "影视改",
}
SORT_HOT = "hot"
SORT_SCORE = "score"

# 「新番速览」要的是当季正片：标题带这些词的衍生内容（特别篇、番外、总集篇）
# 在 Bangumi 里也算 TV，只按集数筛不掉，用标题兜底。
_SEASON_SKIP_TITLE_WORDS = (
    "特别篇", "特別篇", "番外篇", "总集篇", "總集篇", "剧场版", "劇場版",
)


def get(db: Session, anime_id: int) -> Anime | None:
    return db.get(Anime, anime_id)


def bangumi_id(db: Session, anime_id: int) -> str | None:
    return db.scalar(select(AnimeExternalId.external_id).where(
        AnimeExternalId.anime_id == anime_id, AnimeExternalId.provider == "bangumi"
    ))


def get_available(db: Session, anime_id: int) -> Anime | None:
    anime = db.get(Anime, anime_id)
    if anime is None or not anime.is_available:
        return None
    return anime


def tags_map(db: Session, anime_ids: Iterable[int]) -> dict[int, list[str]]:
    ids = [int(i) for i in anime_ids]
    if not ids:
        return {}
    rows = db.execute(
        select(AnimeTag.anime_id, Tag.name)
        .join(Tag, Tag.id == AnimeTag.tag_id)
        .where(AnimeTag.anime_id.in_(ids))
        .order_by(Tag.id)
    ).all()
    result: dict[int, list[str]] = defaultdict(list)
    for anime_id, name in rows:
        result[anime_id].append(name)
    return dict(result)


def hot_counts(db: Session, anime_ids: Iterable[int] | None = None, days: int = 7) -> dict[int, int]:
    """近 N 天新增追番人数（按 user_id 去重）。"""
    since = (local_today() - timedelta(days=days)).strftime("%Y-%m-%d")
    stmt = (
        select(UserTrack.anime_id, func.count(distinct(UserTrack.user_id)))
        .where(UserTrack.added_at >= since)
        .group_by(UserTrack.anime_id)
    )
    ids = [int(i) for i in anime_ids] if anime_ids is not None else None
    if ids is not None:
        if not ids:
            return {}
        stmt = stmt.where(UserTrack.anime_id.in_(ids))
    return {int(a): int(c) for a, c in db.execute(stmt).all()}


def _apply_tag_filters(stmt: Select, tag_names: list[str]) -> Select:
    """标签多选按「或」处理：勾了奇幻和战斗，返回奇幻**或**战斗的番。

    筛选器的通行语义是「同维度取并集、跨维度取交集」——类型之间是 or，
    类型与年份 / 状态之间仍是 and（各自独立 where）。原实现每个标签各加一个
    where，等于求交集，勾两个就几乎筛空，与「多选」的产品意图相反。
    """
    if not tag_names:
        return stmt
    sub = (
        select(AnimeTag.anime_id)
        .join(Tag, Tag.id == AnimeTag.tag_id)
        .where(Tag.name.in_(tag_names))
    )
    return stmt.where(Anime.id.in_(sub))


def _base_list_stmt(
    *,
    q: str | None = None,
    tag_names: list[str] | None = None,
    single_tag: str | None = None,
    year: int | None = None,
    status: str | None = None,
    formats: list[str] | None = None,
) -> Select:
    stmt = select(Anime).where(Anime.is_available == 1)
    if q:
        like = f"%{q.strip().lower()}%"
        stmt = stmt.where(Anime.title_norm.like(like))
    if tag_names:
        # 同维度多选 -> 并集
        stmt = _apply_tag_filters(stmt, tag_names)
    if single_tag:
        # tag 参数（发现页标签云）与 type 语义等价但单独出现，二者取交集
        stmt = _apply_tag_filters(stmt, [single_tag])
    if year:
        stmt = stmt.where(Anime.broadcast_year == year)
    if status:
        stmt = stmt.where(Anime.status == status)
    if formats:
        # 作品形态（tv / movie / ova），全量收录后短片与 OVA 太多，需要独立维度过滤
        stmt = stmt.where(Anime.type.in_(formats))
    return stmt


def _hot_subquery(days: int = 7):
    since = (local_today() - timedelta(days=days)).strftime("%Y-%m-%d")
    return (
        select(
            UserTrack.anime_id.label("anime_id"),
            func.count(distinct(UserTrack.user_id)).label("hot_count"),
        )
        .where(UserTrack.added_at >= since)
        .group_by(UserTrack.anime_id)
        .subquery()
    )


def list_animes(
    db: Session,
    *,
    q: str | None = None,
    tag_names: list[str] | None = None,
    single_tag: str | None = None,
    year: int | None = None,
    status: str | None = None,
    formats: list[str] | None = None,
    sort: str = SORT_BROADCAST,
    page: int = 1,
    page_size: int = 20,
) -> tuple[list[Anime], int, dict[int, int]]:
    """返回 (当页番剧, 总数, 当页热门数)。"""
    base = _base_list_stmt(
        q=q, tag_names=tag_names, single_tag=single_tag, year=year, status=status, formats=formats
    )
    total = int(db.scalar(select(func.count()).select_from(base.subquery())) or 0)

    hot: dict[int, int] = {}
    if sort == SORT_HOT:
        hot_sub = _hot_subquery()
        stmt = (
            select(Anime, func.coalesce(hot_sub.c.hot_count, 0))
            .outerjoin(hot_sub, hot_sub.c.anime_id == Anime.id)
            .where(Anime.is_available == 1)
        )
        if q:
            like = f"%{q.strip().lower()}%"
            stmt = stmt.where(Anime.title_norm.like(like))
        if tag_names:
            stmt = _apply_tag_filters(stmt, tag_names)
        if single_tag:
            stmt = _apply_tag_filters(stmt, [single_tag])
        if year:
            stmt = stmt.where(Anime.broadcast_year == year)
        if status:
            stmt = stmt.where(Anime.status == status)
        if formats:
            stmt = stmt.where(Anime.type.in_(formats))
        stmt = stmt.order_by(func.coalesce(hot_sub.c.hot_count, 0).desc(), Anime.id.desc())
        rows = db.execute(stmt.offset((page - 1) * page_size).limit(page_size)).all()
        items = [row[0] for row in rows]
        hot = {row[0].id: int(row[1]) for row in rows}
        return items, total, hot

    if sort == SORT_SCORE:
        stmt = base.order_by(Anime.score.is_(None), Anime.score.desc(), Anime.id.desc())
    else:
        stmt = base.order_by(Anime.broadcast_start_date.desc(), Anime.id.desc())

    items = list(db.scalars(stmt.offset((page - 1) * page_size).limit(page_size)).all())
    return items, total, hot


def list_by_season(
    db: Session,
    season: str,
    *,
    page: int = 1,
    page_size: int = 20,
    hide_stalled: bool = True,
    formats: list[str] | None = None,
) -> tuple[list[Anime], int]:
    cond = [Anime.season == season, Anime.broadcast_start_date.is_not(None), Anime.is_available == 1]
    if hide_stalled:
        cond.append(Anime.status != "stalled")
    if formats:
        # 「新番」是给人当追番清单看的：全量收录后当季会混进大量 OVA / PV / 短片，
        # 只留 TV 与剧场版，否则一季两百多部里一半是没人追的短片。
        cond.append(Anime.type.in_(formats))
    for word in _SEASON_SKIP_TITLE_WORDS:
        cond.append(Anime.title.not_like(f"%{word}%"))
    total = int(db.scalar(select(func.count(Anime.id)).where(*cond)) or 0)
    stmt = (
        select(Anime)
        .where(*cond)
        .order_by(Anime.broadcast_start_date.desc(), Anime.id.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
    )
    return list(db.scalars(stmt).all()), total


def season_options(db: Session) -> list[tuple[str, int]]:
    rows = db.execute(
        select(Anime.season, func.count(Anime.id))
        .where(
            Anime.season.is_not(None),
            Anime.broadcast_start_date.is_not(None),
            Anime.is_available == 1,
            # 与 list_by_season 同口径，否则季度下拉的部数和列表对不上
            Anime.type.in_(["tv", "movie"]),
        )
        .group_by(Anime.season)
        .order_by(Anime.season.desc())
    ).all()
    return [(str(season), int(count)) for season, count in rows if season]


def filter_options(db: Session) -> dict[str, list[tuple]]:
    years = db.execute(
        select(Anime.broadcast_year, func.count(Anime.id))
        .where(Anime.is_available == 1, Anime.broadcast_year.is_not(None))
        .group_by(Anime.broadcast_year)
        .order_by(Anime.broadcast_year.desc())
    ).all()
    statuses = db.execute(
        select(Anime.status, func.count(Anime.id))
        .where(Anime.is_available == 1)
        .group_by(Anime.status)
    ).all()
    tags = db.execute(
        select(Tag.id, Tag.name, func.count(AnimeTag.anime_id))
        .join(AnimeTag, AnimeTag.tag_id == Tag.id)
        .join(Anime, Anime.id == AnimeTag.anime_id)
        .where(Anime.is_available == 1)
        .group_by(Tag.id, Tag.name)
        .order_by(func.count(AnimeTag.anime_id).desc(), Tag.id.asc())
    ).all()
    formats = db.execute(
        select(Anime.type, func.count(Anime.id))
        .where(Anime.is_available == 1)
        .group_by(Anime.type)
    ).all()
    return {
        "years": [(int(y), int(c)) for y, c in years],
        "statuses": [(str(s), int(c)) for s, c in statuses],
        "formats": [(str(f), int(c)) for f, c in formats],
        "tags": [
            (int(i), str(n), int(c))
            for i, n, c in tags
            # 只留"作品类型"标签：第三方同步会把年份、制作公司、导演、地区、媒介
            # 一起塞进 tags（如 "2023年10月"、"MAPPA"、"TV"、"欧美"）。
            # 黑白名单叠加：白名单保证留下的是真类型词，黑名单挡住已知高频噪声。
            if int(c) >= 2
            and str(n) in _TYPE_VOCAB
            and not _NOISE_TAG.match(str(n))
            and str(n) not in _BLOCKED_TAG_NAMES
        ],
    }


def pick_new_and_airing(db: Session, limit: int = 20) -> list[Anime]:
    """已定档未放送（放送日升序）+ 近 30 天开播的放送中。"""
    today = local_today()
    upcoming = list(
        db.scalars(
            select(Anime)
            .where(
                Anime.is_available == 1,
                Anime.status == "upcoming",
                Anime.broadcast_start_date.is_not(None),
                Anime.broadcast_start_date >= today.strftime("%Y-%m-%d"),
            )
            .order_by(Anime.broadcast_start_date.asc(), Anime.id.asc())
        ).all()
    )
    recent = (today - timedelta(days=30)).strftime("%Y-%m-%d")
    airing = list(
        db.scalars(
            select(Anime)
            .where(
                Anime.is_available == 1,
                Anime.status == "airing",
                Anime.broadcast_start_date.is_not(None),
                Anime.broadcast_start_date >= recent,
            )
            .order_by(Anime.broadcast_start_date.desc(), Anime.id.desc())
        ).all()
    )
    merged: list[Anime] = []
    seen: set[int] = set()
    for anime in upcoming + airing:
        if anime.id in seen:
            continue
        seen.add(anime.id)
        merged.append(anime)
        if len(merged) >= limit:
            break
    return merged


def _season_filter(db: Session, season: str, status: str, limit: int | None = None) -> list[Anime]:
    """取某季某状态的番，按评分降序（无评分排后）。

    排序不用「开播日期倒序」：一期番通常集中在同几天开播，按日期排等于随机，
    首页会把「加菲猫」这类冷门排到「赛博朋克」前面。按评分排才符合「新番速览」的预期。
    同时滤掉两类"不是一季正片"的条目：
    - ``total_episodes <= 1`` 的单集特别篇；
    - 标题带「特别篇 / 番外 / 总集篇 / 剧场版」的衍生内容——它们在 Bangumi 里
      platform 同样是 TV，光靠集数筛不掉（例如「我的幸福婚姻 特别篇」）。
    """
    start, end = quarter_start(season).strftime("%Y-%m-%d"), quarter_end(season).strftime("%Y-%m-%d")
    stmt = (
        select(Anime)
        .where(
            Anime.is_available == 1,
            Anime.status == status,
            Anime.broadcast_start_date.between(start, end),
            or_(Anime.total_episodes.is_(None), Anime.total_episodes > 1),
        )
    )
    for word in _SEASON_SKIP_TITLE_WORDS:
        stmt = stmt.where(Anime.title.not_like(f"%{word}%"))
    stmt = stmt.order_by(Anime.score.is_(None), Anime.score.desc(), Anime.id.desc())
    if limit:  # None / 0 → 不限制，用于「按放送日」这种要全量的场景
        stmt = stmt.limit(limit)
    return list(db.scalars(stmt).all())


def pick_airing_of_season(db: Session, season: str, limit: int = 8) -> list[Anime]:
    return _season_filter(db, season, "airing", limit)


def pick_completed_of_season(db: Session, season: str, limit: int = 8) -> list[Anime]:
    return _season_filter(db, season, "completed", limit)


def pick_top_rated(db: Session, limit: int = 12) -> list[Anime]:
    """热门榜无数据时的兜底：按评分降序（无评分排后）。"""
    return list(
        db.scalars(
            select(Anime)
            .where(Anime.is_available == 1)
            .order_by(Anime.score.is_(None), Anime.score.desc(), Anime.id.desc())
            .limit(limit)
        ).all()
    )


def pick_hero(db: Session, limit: int = 4) -> list[Anime]:
    """首页主视觉：当季放送中评分最高 N 部（次席按评分，同一口径）。

    原来按放送开始日倒序，结果是"谁最后开播谁上头条"，接进 300 部真实数据后
    头条变成了「数字马戏团：杂耍番外」这种 0 分短片。改按评分降序（无评分排后），
    与「新番速览」保持同一标准。
    """
    season = current_quarter()
    start, end = quarter_start(season).strftime("%Y-%m-%d"), quarter_end(season).strftime("%Y-%m-%d")
    return list(
        db.scalars(
            select(Anime)
            .where(
                Anime.is_available == 1,
                Anime.status == "airing",
                Anime.broadcast_start_date.between(start, end),
                or_(Anime.total_episodes.is_(None), Anime.total_episodes > 1),
            )
            .order_by(Anime.score.is_(None), Anime.score.desc(), Anime.id.desc())
            .limit(limit)
        ).all()
    )
