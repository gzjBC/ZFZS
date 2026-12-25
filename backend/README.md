# 从空目录启动追番助手

需要 Python 3.11 或更高版本和 uv。后端同时提供 API、页面和静态资源。先在本机跑通一次注册、查番和回读，再按需接入外部服务。

## 第一次启动

从仓库根目录打开 PowerShell。如果已有数据库，先看下方的升级说明。以下命令会在配置指向的库上执行迁移。

```powershell
Set-Location backend
uv sync --frozen
if (-not (Test-Path -LiteralPath .env)) {
    Copy-Item -LiteralPath .env.example -Destination .env
}
$env:MAINTENANCE_ENABLED = 'false'
uv run python db/migrate.py upgrade head
uv run python db/migrate.py current
```

检查版本与 [迁移目录](migrations/versions) 的末版一致。全新库只有表结构。需要试用数据时，在**空的演示库**上执行下面的命令。示例假定使用默认路径。`seed_data.py` 的默认目标独立于 `DB_PATH`，自定义库务必传入实际路径。`--reset` 会清空业务数据。

```powershell
uv run python db/seed_data.py --db ./star_dream.db
```

在 `backend` 下启动服务，保留这个终端。

```powershell
uv run uvicorn app.main:app --host 127.0.0.1 --port 8000
```

1. 打开 [健康检查](http://127.0.0.1:8000/api/v1/health)，确认返回成功且数据库正常。访问 [首页](http://127.0.0.1:8000/)。
2. 注册一个测试账号，登录后在「全部番剧」选一部。加到想看，把进度改为 1。刷新后在「我的追番」确认状态为在看。
3. 没看到作品时核对迁移、播种和运行进程的库路径是否相同。页面能打开但接口报错时，查看同一端口的健康检查和 [响应约定](../开发文档/接口文档.md)。

[本地看番启动器](../启动本地看番.cmd) 使用已安装的虚拟环境和 8012 端口，不负责建库。示例在当前终端关闭定时任务。恢复常规运行时另开终端启动，确认只有一个实例负责维护。

## 配置一次，明确影响谁

环境变量覆盖 `backend/.env`。字段和代码默认值见 [Settings](app/core/config.py)，示例见 [.env.example](.env.example)。进程缓存设置，改完重启目标实例。以下数字为代码默认值。

| 用途 | 设置与检查 |
| --- | --- |
| 数据库 | `DB_PATH=star_dream.db`。相对路径从 backend 起算。`SQL_ECHO` 默认关闭 |
| 会话 | `ACCESS_TOKEN_MINUTES=30`、`REFRESH_TOKEN_DAYS=7`。浏览器持有 HttpOnly 的 `zf_at` 和 `zf_rt`。本地 HTTP 的 `COOKIE_SECURE=false`，`COOKIE_SAMESITE=lax`。跨域开发要核对 `CORS_ORIGINS` |
| 密钥 | 显式保存独立的 `SECRET_KEY` 和 `INTERNAL_TOKEN`。未指定签名密钥时会尝试读取 `.cache/secret.key`，首次回退值兼容旧开发环境。迁移时保留原密钥，否则会话和已加密的个人 AI 凭证可能失效 |
| 限流 | 注册和登录各按 IP 每分钟 10 次，AI 按用户每分钟 20 次。通过 `REGISTER_RATE_LIMIT`、`LOGIN_RATE_LIMIT`、`AI_RATE_LIMIT` 调整 |
| 时间 | `TIMEZONE_OFFSET_HOURS=8`，`STALLED_AFTER_DAYS=90`，已读提醒保留 `NOTIFICATION_RETENTION_DAYS=90` 天。季度测试可临时设 `CURRENT_SEASON_OVERRIDE=2026Q4`，结束后清空 |
| 本地媒体 | `MEDIA_OWNER_USER_ID` 填登录后个人接口中的数字 ID，`MEDIA_ROOT` 填后端可读目录。都配置后才能使用。`MEDIA_VIEW_SCOPE` 默认 `owner`；改为 `all` 后所有登录账号共享 owner 的媒体目录/来源/剧集，续播进度仍按账号隔离。蜜柑由 `MIKAN_BASE_URL`、`MIKAN_TIMEOUT` 和 `MIKAN_CACHE_SECONDS` 控制，默认超时 6 秒、缓存 900 秒 |
| 在线播放 | `ONLINE_ENABLED` 默认关闭，开启时指定 `ONLINE_OWNER_USER_ID`。值为 0 时回退到媒体库所有者。`ONLINE_VIEW_SCOPE` 默认 `owner`；改为 `all` 后其他登录用户只读复用 owner 的规则，规则仍由 owner 管理，绑定与进度按用户隔离 |
| 在线资源限制 | `ONLINE_TIMEOUT` 为 15 秒，`ONLINE_RESOLVE_TTL` 为 300 秒，`ONLINE_CHAPTER_TTL` 为 600 秒。`ONLINE_MAX_RULES` 为 200，`ONLINE_RATE_LIMIT` 为 20，`ONLINE_PROXY_MAX_BYTES` 为 64 MiB |

### 让新番和提醒自动更新

常规实例默认启用 `MAINTENANCE_ENABLED`。按本地时间 `DAILY_SYNC_AT=04:00` 运行每日更新，错过时补跑。`DAILY_SEASON_SYNC` 控制当季补番。在播集数还会每 6 小时刷新。检查 [维护服务](app/services/maintenance.py) 和 [每日任务](db/daily_update.py) 的日志，区分没有更新和上游不可用。

启用 Bangumi 需设 `BANGUMI_ENABLED=true`、`BANGUMI_TOKEN` 和可识别的 `BANGUMI_USER_AGENT`。默认超时 20 秒，`BANGUMI_MAX_SUBJECTS` 为 30。按需配置 `BANGUMI_PROXY`、`BANGUMI_BASE_URL` 和全量模式的 `BANGUMI_FULL_KEYWORDS`。允许访问外网后再用 `uv run python db/check_bangumi.py --search 芙莉莲` 检查。手动更新前先看 `uv run python db/daily_update.py --help`，按需跳过季度、集数、封面、缩略图或排期。更新会写库。

### 开启个性化推荐

优先使用用户保存的模型地址、模型名和加密凭证。关闭全局 AI 仍需单独检查个人配置。需要服务端兜底时设置 `AI_ENABLED=true` 与 `DEEPSEEK_API_KEY`，按需指定 `DEEPSEEK_BASE_URL`、`DEEPSEEK_MODEL` 和 `DEEPSEEK_TIMEOUT`。先确认调用费用和发送的数据。不可用时按 [推荐需求](../需求文档/发现与推荐-需求描述.md) 验证降级。

### 验证两种播放方式

- [本地入库](../需求文档/项目内看番-PRD.md) 用两集已下载的 MP4 和一个同名 VTT 验证。扫描后必须确认关联。
- [在线观看](../需求文档/在线看番-PRD.md) 在头像菜单的「看番规则」导入自己的 Kazumi JSON。XPath 规则检查 `name`、`version`、`baseURL`、`searchURL`、`searchList`、`searchName`、`searchResult`、`chapterRoads`、`chapterResult`。直链提取可用 `videoURL` 或 `videoURLs`。先测搜索，再到详情试播。
- 只有额外的 HTTPS 嵌入页可以通过 `ONLINE_EMBED_HTTPS_HOSTS` 逐项指定主机和端口，多项用英文逗号分隔。示例为 `player.example.org:8443`。证书和公网地址检查仍然执行。该设置不放宽搜索、媒体和手贴地址限制。

## 升级和排查

已有数据库先做可打开的 SQLite 一致性快照，再在副本上跑 `current` 和 `upgrade head`。没有版本记录的旧库先核对 [表和约束](../开发文档/数据库设计.md)，不能直接标记成最新版。用旧账号在副本回读追番、提醒和播放位置。通过后再安排正式切换。

[应用入口](app/main.py) · [本地测试方法](../test/接口连通报告.md) · [部署与恢复](../服务器/上云部署手册.md)
