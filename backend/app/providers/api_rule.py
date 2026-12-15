"""API 型 Kazumi 规则的声明式适配层。

有一部分规则不走 XPath，而是直接打源站的 JSON 接口（`searchMode` / `chapterMode`
为 `api`）。这类规则不需要浏览器或 JS 运行时，本质是「按 JSONPath 取字段 + 按
分隔符拆分 + 按模板拼 URL」，所以在这里用一份确定性实现覆盖：

- 搜索：`searchApiConfig.request`（GET/POST、query/body）+ `listPath` /
  `namePath` / `sourcePath` / `sourceTemplate`。
- 分集：`chapterApiConfig`
  - `format="delimited"`：`roadNamesPath` 与 `roadEpisodesPath` 各是一个字符串，
    按 `roadSeparator`(`$$$`) 切线路、`episodeSeparator`(`#`) 切集、
    `fieldSeparator`(`$`) 切「集名 / 集地址」。
  - `format="nested"`：`episodesPath` 是数组，逐项取 `episodeNamePath` /
    `episodeUrlPath`；`roadsPath` 为空时视为单线路。
  两种格式都用 `episodePage`（url + query 模板）拼出分集页地址，
  占位符支持 `@keyword`、`@source`、`@roadNumber`、`@episodeNumber`、`@episodeUrl`。

分集页怎么出播放地址不归本模块管：拼出来的分集页地址交给上层，交给静态嗅探
（`rule_engine.extract_video_candidates`）或嵌入播放器解析（`embed_resolver`）。
"""

from __future__ import annotations

import json
from urllib.parse import urlencode, urljoin, urlsplit, urlunsplit

from app.services import online_net
from app.providers.rule_engine import _episode, _text

_MAX_SEARCH = 30
_MAX_EPISODES = 200


def supports(rule: dict) -> bool:
    """规则是否走 API 模式（搜索或分集任一为 api）。"""
    raw = rule.get("raw") if isinstance(rule.get("raw"), dict) else rule
    return (
        str(raw.get("searchMode") or "xpath").lower() == "api"
        or str(raw.get("chapterMode") or "xpath").lower() == "api"
    )


def _raw(rule: dict) -> dict:
    raw = rule.get("raw")
    return raw if isinstance(raw, dict) else rule


def _subst(value, mapping: dict[str, str]):
    """把模板里的 @keyword / @source 等占位符换成实际值（递归处理 dict/list）。"""
    if isinstance(value, str):
        for key, replacement in mapping.items():
            value = value.replace("@" + key, replacement)
        return value
    if isinstance(value, dict):
        return {key: _subst(item, mapping) for key, item in value.items()}
    if isinstance(value, list):
        return [_subst(item, mapping) for item in value]
    return value


def json_path(payload, path: str) -> list:
    """取 JSONPath 子集：`$.a.b`、`$.a[*].b`、`$.a[*]`；返回命中值列表。"""
    text = (path or "").strip()
    if not text or text == "$":
        return [payload]
    if text.startswith("$."):
        text = text[2:]
    tokens = [token for token in text.split(".") if token]

    def walk(node, todo):
        if not todo:
            return [node]
        head, rest = todo[0], todo[1:]
        found = []
        if head.endswith("[*]"):
            key = head[:-3]
            target = node.get(key) if key else node
            if isinstance(target, list):
                for item in target:
                    found.extend(walk(item, rest))
        elif isinstance(node, dict) and head in node:
            found.extend(walk(node[head], rest))
        return found

    return walk(payload, tokens)


def _first(payload, path: str):
    values = json_path(payload, path)
    return values[0] if values else None


def _request(method: str, url: str, query: dict | None, body, body_type: str, headers: dict) -> online_net.FetchResult:
    parts = urlsplit(url)
    pairs = [(key, str(value)) for key, value in (query or {}).items()]
    target = urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(pairs), parts.fragment))
    if method.upper() == "POST":
        if body_type == "json" or isinstance(body, (dict, list)):
            return online_net.fetch(target, method="POST", headers=headers, json_body=body, max_bytes=4_000_000)
        return online_net.fetch(target, method="POST", headers=headers, data={k: str(v) for k, v in (body or {}).items()})
    return online_net.fetch(target, headers=headers, max_bytes=4_000_000)


def _payload(result: online_net.FetchResult, what: str):
    if result.status >= 400:
        raise online_net.UpstreamError(f"{what}请求失败", status=result.status)
    try:
        return json.loads(online_net.decode_text(result))
    except (ValueError, TypeError) as exc:
        raise online_net.UpstreamError(f"{what}返回的不是 JSON") from exc


def search(rule: dict, keyword: str) -> list[dict]:
    """按 searchApiConfig 搜索，返回 [{title, url}]。"""
    raw = _raw(rule)
    config = raw.get("searchApiConfig")
    if not isinstance(config, dict):
        raise online_net.UpstreamError("规则缺少 searchApiConfig")
    request = config.get("request") if isinstance(config.get("request"), dict) else {}
    mapping = {"keyword": keyword}
    headers = {**online_net.default_headers(rule), **(request.get("headers") or {})}
    result = _request(
        str(request.get("method") or "GET"),
        _subst(str(request.get("url") or ""), mapping),
        _subst(request.get("query") or {}, mapping),
        _subst(request.get("body"), mapping),
        str(request.get("bodyType") or "form"),
        headers,
    )
    payload = _payload(result, "搜索")
    items = []
    seen: set[str] = set()
    for node in json_path(payload, str(config.get("listPath") or ""))[:_MAX_SEARCH]:
        title = _text(_first(node, str(config.get("namePath") or "")))
        source = _first(node, str(config.get("sourcePath") or ""))
        if not title or source in (None, ""):
            continue
        url = _entry_url(raw, str(source))
        if not url or url in seen:
            continue
        seen.add(url)
        items.append({"title": title[:200], "url": url})
    return items[:_MAX_SEARCH]


def _entry_url(raw: dict, source: str) -> str:
    """把搜索命中的 source 变成条目地址；没有 sourceTemplate 时按 baseURL 拼。"""
    config = raw.get("searchApiConfig") if isinstance(raw.get("searchApiConfig"), dict) else {}
    template = str(config.get("sourceTemplate") or "").strip()
    if template:
        return _subst(template, {"source": source, "keyword": ""})
    base = str(raw.get("baseURL") or "").strip()
    return urljoin(base if base.endswith("/") else base + "/", source) if base else ""


def source_of(entry_url: str) -> str:
    """从条目地址里取回 source（末尾那段数字）；取不到就返回空串。"""
    path = urlsplit(entry_url).path.rstrip("/")
    tail = path.rsplit("/", 1)[-1]
    tail = tail.split(".")[0]
    digits = "".join(ch for ch in tail if ch.isdigit())
    return digits or tail


def _page_url(config: dict, mapping: dict[str, str]) -> str:
    page = config.get("episodePage") if isinstance(config.get("episodePage"), dict) else {}
    url = _subst(str(page.get("url") or ""), mapping)
    query = _subst(page.get("query") or {}, mapping)
    if not query:
        return url
    parts = urlsplit(url)
    pairs = [(key, str(value)) for key, value in query.items()]
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(pairs), parts.fragment))


def chapters(rule: dict, entry_url: str) -> dict:
    """按 chapterApiConfig 取分集，返回 {"roads": [...]}（结构同 XPath 分支）。"""
    raw = _raw(rule)
    config = raw.get("chapterApiConfig")
    if not isinstance(config, dict):
        raise online_net.UpstreamError("规则缺少 chapterApiConfig")
    request = config.get("request") if isinstance(config.get("request"), dict) else {}
    mapping = {"source": source_of(entry_url)}
    headers = {**online_net.default_headers(rule), **(request.get("headers") or {})}
    result = _request(
        str(request.get("method") or "GET"),
        _subst(str(request.get("url") or ""), mapping),
        _subst(request.get("query") or {}, mapping),
        _subst(request.get("body"), mapping),
        str(request.get("bodyType") or "form"),
        headers,
    )
    payload = _payload(result, "分集")
    fmt = str(config.get("format") or "delimited").lower()
    if fmt == "nested":
        roads = _nested_roads(config, payload, mapping)
    else:
        roads = _delimited_roads(config, payload, mapping)
    return {"roads": roads}


def _road(index: int, name: str, episodes: list[dict]) -> dict:
    return {"index": index, "name": (name or f"线路{index + 1}")[:40], "episodes": episodes}


def _delimited_roads(config: dict, payload, mapping: dict) -> list[dict]:
    names_raw = _first(payload, str(config.get("roadNamesPath") or ""))
    episodes_raw = _first(payload, str(config.get("roadEpisodesPath") or ""))
    road_sep = str(config.get("roadSeparator") or "$$$")
    ep_sep = str(config.get("episodeSeparator") or "#")
    field_sep = str(config.get("fieldSeparator") or "$")
    names = [part.strip() for part in str(names_raw or "").split(road_sep)]
    road_chunks = [part for part in str(episodes_raw or "").split(road_sep)]
    roads = []
    for road_index, chunk in enumerate(road_chunks):
        used: set[str] = set()
        episodes = []
        for position, item in enumerate(chunk.split(ep_sep)[:_MAX_EPISODES]):
            if not item.strip():
                continue
            fields = item.split(field_sep)
            label = fields[0].strip() if len(fields) > 1 else ""
            address = fields[-1].strip()
            if not address:
                continue
            url = _page_url(
                config,
                {
                    **mapping,
                    "roadNumber": str(road_index + 1),
                    "episodeNumber": str(position + 1),
                    "episodeUrl": address,
                },
            )
            episodes.append(_episode(label or f"第{position + 1}集", url, used))
        if episodes:
            name = names[road_index] if road_index < len(names) else ""
            roads.append(_road(len(roads), name, episodes))
    return roads


def _nested_roads(config: dict, payload, mapping: dict) -> list[dict]:
    roads_path = str(config.get("roadsPath") or "")
    name_path = str(config.get("roadNamePath") or "")
    episodes_path = str(config.get("episodesPath") or "")
    name_field = str(config.get("episodeNamePath") or "")
    url_field = str(config.get("episodeUrlPath") or "")
    groups = []
    if roads_path:
        for node in json_path(payload, roads_path):
            groups.append((_text(_first(node, name_path)), json_path(node, episodes_path)))
    else:
        groups.append(("", json_path(payload, episodes_path)))
    roads = []
    for road_index, (name, nodes) in enumerate(groups):
        used: set[str] = set()
        episodes = []
        for position, node in enumerate(nodes[:_MAX_EPISODES]):
            label = _text(_first(node, name_field))
            address = _first(node, url_field)
            if address in (None, ""):
                continue
            url = _page_url(
                config,
                {
                    **mapping,
                    "roadNumber": str(road_index + 1),
                    "episodeNumber": str(position + 1),
                    "episodeUrl": str(address),
                },
            )
            episodes.append(_episode(label or f"第{position + 1}集", url, used))
        if episodes:
            roads.append(_road(len(roads), name, episodes))
    return roads
