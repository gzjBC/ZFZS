# 追番助手 · 后端

FastAPI + SQLAlchemy 2.0 + SQLite（`star_dream.db`），按 `开发文档/接口文档.md` v1.1 实现 33 个接口。
分层：`api（路由/依赖）→ services（业务规则）→ repositories（SQL）→ models（表映射）`，
所有响应统一 `{code, message, data}`，越权一律 `404 + code 1002`。

## 一、目录

```
backend/
├── app/
│   ├── main.py               # create_app()：CORS、中间件、路由挂载、异常处理
│   ├── core/                 # config / errors / security / db / timeutil / ratelimit / logging
│   ├── models/entities.py    # 12 张表的 SQLAlchemy 映射
│   ├── schemas/              # dto（出参数）+ requests（入参结构）
│   ├── repositories/         # 纯 SQL 层，所有语句带 user_id 过滤
│   ├── services/             # 业务规则：auth / me / catalog / tracks / notifications
│   │                         #          calendar / discover / home / ai_client / sync
│   ├── prompts/meta.py       # AI 提示词与 PROMPT_VERSION
│   └── api/
│       ├── deps.py           # get_current_user / get_optional_user / client_ip
│       └── v1/               # 10 个路由模块，api_router 汇总
├── db/
│   ├── schema.sql            # 建表 DDL（12 表 / 20 索引）
│   ├── init_db.py            # 按 schema.sql 建库
│   ├── verify_db.py          # 70 项结构与索引校验
│   ├── seed_data.py          # 示例数据（27 部番剧 + 标签 + 热门快照）
│   ├── import_history.py     # 全量收录 2000 年至今（Bangumi 列表翻页，可中断续跑）
│   ├── download_covers.py    # 封面本地化（多线程，幂等）
│   ├── make_thumbs.py        # 240px 缩略图
│   ├── sync_airtimes.py      # 每周更新时间（B站 + yuc.wiki 双源）
│   └── smoke_check.py        # 真实库副本主流程自检
├── tests/                    # 83 个用例（services 层 + 路由契约）
├── star_dream.db             # SQLite 库文件
├── .env.example
└── pyproject.toml
```

## 二、启动

```bash
cd backend
uv sync                      # 或 pip install -e . / 用已有环境装 pyproject 内依赖
python db/migrate.py upgrade head  # 首次建库或升级已有 Alembic 库
python db/seed_data.py       # 可选：播种示例番剧
uv run uvicorn app.main:app --reload --port 8000
```

接口文档：`http://127.0.0.1:8000/docs`；健康检查：`GET http://127.0.0.1:8000/api/v1/health`。

打开 `http://127.0.0.1:8000/` 使用同源前端、API 和播放器。

Windows 上已安装后端虚拟环境时，也可以双击根目录的 `启动本地看番.cmd`，在浏览器打开
`http://127.0.0.1:8012/`。此入口仅监听本机，共用已有账号、数据库与媒体目录。它不重复运行
番剧库定时更新，观看期间请保留窗口。若已启动，可直接打开链接。

## 三、环境变量（`backend/.env`）

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `DB_PATH` | `star_dream.db` | 库文件，相对 `backend/`；可给绝对路径 |
| `SECRET_KEY` | `dev-secret-change-me-in-production` | token 签名密钥，上线必须改 |
| `CORS_ORIGINS` | 见 config.py | 逗号分隔的允许来源 |
| `INTERNAL_TOKEN` | `dev-internal-token` | 内部接口 `X-Internal-Token` 校验值 |
| `AI_ENABLED` | `false` | 关闭时四个 AI 接口返回 `2100` + `data.enabled=false` |
| `DEEPSEEK_API_KEY` | 空 | 开启 AI 后必填 |
| `CURRENT_SEASON_OVERRIDE` | 空 | 形如 `2026Q4`，留空按系统时间推导 |
| `STALLED_AFTER_DAYS` | `90` | 连更停滞多少天标记 `stalled` |
| `BANGUMI_ENABLED` | `false` | 开启后才走 Bangumi 同步（关闭时任务仍 success、`fetched=0`） |
| `BANGUMI_TOKEN` | 空 | Bangumi Access Token，与 `BANGUMI_ENABLED` 同时具备才可用 |
| `BANGUMI_BASE_URL` | `https://api.bgm.tv` | 上游地址，测试用 `MockTransport` 覆盖 |
| `BANGUMI_USER_AGENT` | `zhuifan-assistant/1.0 (local dev)` | Bangumi 要求带可识别 UA |
| `BANGUMI_TIMEOUT` | `20` | 单次请求超时（秒） |
| `BANGUMI_MAX_SUBJECTS` | `30` | 单次同步最多处理多少部番剧，防止一轮跑太久 |
| `BANGUMI_PROXY` | 空 | 上游需走代理时填，如 `http://127.0.0.1:7890`；留空直连 |
| `BANGUMI_FULL_KEYWORDS` | 空 | `job_type=full` 时按这些关键词（逗号分隔）补搜新番；留空则 full 等同 incremental |
| `DAILY_SYNC_AT` | `04:00` | 每日番剧数据更新的时间点（`HH:MM`，本地时区） |
| `DAILY_SEASON_SYNC` | `true` | 每日更新时是否按当前季度补番（开=自动把当季新番拉进库） |

## 三之一、每日自动更新

一次更新做六件事，实现在 `db/daily_update.py` 的 `run_daily_update()`：

1. **按当前季度补番**：走 `sync_season()` 调 Bangumi 季度检索，把当季新番 upsert 进库
2. **刷新集数**：`run_sync(job_type="incremental", statuses=("airing",))`
3. **封面本地化**：新番封面下到 `static/covers/` 并改写 `cover_url`
4. **首页 hero 高清图**：`db/fetch_hero_covers.py` 按 subject 详情重取原图（约 1400px），
   压到宽 1200 存 `static/covers/large/`。列表卡片用 400px 够，hero 要铺 900px 宽，400px 拉上去会糊
5. **列表缩略图**：`db/make_thumbs.py` 把 400px 压成 240px / q78 存 `static/covers/thumb/`
6. **每周更新时间**：`db/sync_airtimes.py` 抓 B站番剧时间表 + yuc.wiki（当季与上季），
   按标题匹配写入 `animes.broadcast_time`（北京时间 `HH:MM`），首页周分栏据此显示「下午1:00 更新」。
   匹配成功时会用源里的星期一并覆盖 `broadcast_weekday`，保证分栏位置和显示时间一致；
   抓不到的番（多为欧美动画、特别企划）保持 null，前端只显示集数

三种触发方式共用同一实现：

| 方式 | 说明 |
| --- | --- |
| 后端内置调度 | 服务常开时，每天到 `DAILY_SYNC_AT` 自动跑（`app/services/maintenance.py`）；当天错过会在下一轮补跑 |
| Windows 计划任务 | `ZFJB Daily Anime Sync`，每天 **04:10** 跑 `db/daily_update.bat`，服务没开也能更新 |
| 手动补跑 | `python db/daily_update.py --force`（`--skip-season` / `--skip-episodes` / `--skip-covers` / `--skip-hero-covers` / `--skip-thumbs` / `--skip-airtimes` 可分段） |

去重靠标记文件 `backend/.cache/daily_update.date`（记当天日期）：两条自动线撞车时，后跑的那条直接跳过当天。
计划任务日志在 `backend/logs/daily_update.log`。改时间点：内置改 `.env` 的 `DAILY_SYNC_AT`，计划任务改
`Get-ScheduledTask` 的触发器（或用 `Set-ScheduledTask`）。

## 三之二、AI 场景一览

四个接口都走 `app/services/ai_client.py`，共用 `ai_generations` 表按
`scene + prompt_version + input_hash` 缓存；失败统一返回 2xxx。

| 接口 | 用途 | scene | prompt_version |
| --- | --- | --- | --- |
| `POST /ai/synopsis-summary` | 给单部番的简介写摘要 | `synopsis_summary` | 见 `prompts/meta.py` |
| `POST /ai/recommend-reason` | 给单部候选番写推荐理由 | `recommend_reason` | 见 `prompts/meta.py` |
| `POST /ai/search` | 自然语言 → 检索条件 | `chat_search` | 见 `prompts/meta.py` |
| `POST /ai/taste` | 口味画像 + 整批推荐 | `recommend_reason`（复用） | `taste_v1` |

`/ai/taste` 的选题完全由数据库决定（偏好标签 + 评分，排除已追），模型只写
`summary` 与每条 `reason`；模型输出不可解析时用规则兜底，接口仍返回 200。
`ai_generations.scene` 有 CHECK 约束，新增取值要重建表，所以这里复用
`recommend_reason`、靠 `prompt_version` 隔离缓存。

开启方式：`backend/.env` 里填 `DEEPSEEK_API_KEY`、把 `AI_ENABLED` 改成 `true`，
重启后端即可；未开启时前端「AI 推荐」页显示配置指引而不是报错。

## 四、自检

```bash
python db/verify_db.py         # 库结构 70 项
python db/smoke_check.py       # 复制库跑 28 步主流程（不动原库）
python db/verify_migration.py  # 当前迁移 == schema.sql（17 表 / 24 索引 / 19 外键）
python db/check_bangumi.py --search 芙莉莲   # Bangumi 连通性（只读，验证 token）
python -m pytest tests -q      # backend 单测
```

根目录 `test/` 还有一层 HTTP 验收（`cd ..; python -m pytest test -q`，当前 **185 例**），
跑之前要 `PYTHONPATH=<项目>\backend`。

## 四之二、数据库迁移（Alembic）

命令行入口是 **`db/migrate.py`**，不是 `alembic`——本机 `import asyncio` 会崩，
而 alembic 在包初始化阶段就要 import sqlalchemy，所以入口先把 `_overlapped` 桩装好再进 alembic。

```bash
python db/migrate.py upgrade head                 # 建库/升到最新
python db/migrate.py current                      # 当前版本
python db/migrate.py downgrade base               # 回滚到空库
python db/migrate.py revision --autogenerate -m "add xxx"   # 改表后追加版本
```

- 连接串优先级：环境变量 `DB_PATH` > `app.core.config.settings.db_file`，`alembic.ini` 里不写死。
- 基线 `0001_initial` 保留原始 12 表，`0002_media` 新增三张媒体表。最新迁移与 `db/schema.sql` 是否一致由
  `db/verify_migration.py` 与 `test/test_migration_parity.py` 双向把关。
- `alembic.ini` 必须保持纯 ASCII：alembic 用 locale 编码（本机 GBK）读它，中文注释会解析失败。
- 首页 `week_updates` 依赖 `animes.last_episode_change_at`，该字段只由 `apply_episode_update` 写；
  同步任务里若抓到了新集数，会走这条路径并顺带生成提醒。

### 项目内看番

1. 新库或已有 Alembic 版本的库运行 `uv run python db/migrate.py upgrade head`。如果库由旧版 `init_db.py` 建立，且 `current` 没有版本、库里仍是原始 12 表，先备份 SQLite 库，再运行 `uv run python db/migrate.py stamp 0001_initial`，随后升级到 `head`。如已通过新版建表脚本生成全部 15 张表，核对结构后使用 `stamp 0002_media`。
2. 在 `.env` 配置 `MEDIA_ROOT` 和 `MEDIA_OWNER_USER_ID`，然后重启服务。为媒体使用后端可读取的独立绝对目录，例如 `D:/Anime`，位于公开静态资源目录之外。登录目标账号后可在 `/api/v1/me` 读取 `data.user.id`。留空时功能关闭。
3. 打开番剧详情，「下载资源」会自动查找蜜柑计划并绑定可核验的来源。有多个候选时可选择，也可以手动填写公开番剧页、RSS 或番剧编号。链接交给你使用的下载器处理。
4. 下载器使用单独的临时目录，把完成的 MP4 移入媒体目录。例子为 `番剧名/番剧名 S01E01.mp4`。如果有外挂字幕，使用同目录下的 `番剧名 S01E01.vtt`。在「本地入库」扫描并确认集数后即可播放。文件被移动或替换时重新扫描确认。

首次扫描会读取视频里的音视频数据包，跳过仍有 aria2 下载标记、内容截断或存在未写入分片特征的文件。后续扫描复用未变文件的检查结果。下载器的完成目录仍是判断下载任务已经结束的依据。

`MIKAN_BASE_URL` 默认使用 `https://mikanani.me`。`MIKAN_TIMEOUT` 默认 6 秒，`MIKAN_CACHE_SECONDS` 默认 900 秒。来源失败时保留最近成功列表。

## 五、实现口径要点

- **会话是双凭证 + 网关续签**：登录下发 `zf_at`（access，**30 分钟**）与 `zf_rt`（refresh，**7 天**）。
  每次请求先验 access；验不过就拿 refresh 去 `auth_sessions` 查（库里只存 sha256），
  通过后**签一个新的 access 写回 Cookie，本次请求照常成功**——前端不需要处理「过期」这件事。
  两个都失效才 `401 + 1100`。refresh **不轮换**（并发续签会互相作废），按 7 天绝对过期；
  吊销靠 `POST /auth/logout`（当前设备）、`POST /auth/logout-all`、改密码（`credential_version + 1`）。
  旧的单 token `zf_token` 仍能识别，登录后自动清掉。
- **重启不掉登录**：签名密钥必须跨重启固定。`.env` 里设了 `SECRET_KEY` 就直接用（当前已设）；
  没设时自动生成 `backend/.cache/secret.key`（首次沿用旧默认值，因为 `user_ai_configs.api_key_enc`
  的 Fernet key 由它派生，换值会让已存密文解不开）。密钥和 refresh 记录都不随进程消失，
  所以重启 uvicorn 后原来的 Cookie 直接还能用。**上云前把 `SECRET_KEY` 换成随机值**，
  换后已存的 AI Key 需要用户重填。
- **追番状态机**：`wanted ↔ watching`、`wanted/watching/dropped → …`、`completed ↔ watching`；
  合法迁移表见 `services/tracks.py`，非法迁移返回 `1003`（HTTP 200），`version` 不匹配返回 `409 + 1003`。
- **新增追番**只接受 `wanted` / `watching`；`completed` 必须由 `watching` 迁移而来。
- **追番列表 `status=all`** = `wanted + watching`，不含 `completed` / `dropped`。
- **完成率** = `completed / (completed + watching + wanted)`，分母为 0 时返回 `null`。
- **已看完分页**先按记录切页、页内再按 `finished_quarter` 分组，`groups[].count` 是该季度全量条数；
  `time_unknown` 固定放最后一页。
- **提醒**只对 `watching` 且 `watched_episodes < current_episodes` 生成；一次跨多集合并为 1 条（`episode_no` 取最新集）；
  去重键 `(user_id, anime_id, episode_no)`；删除追番不删已生成提醒。
- **AI** 默认关闭；开启后走 DeepSeek `/chat/completions`，429/5xx/超时重试 1 次，结果按
  `sha256(scene|prompt_version|input)` 缓存到 `ai_generations`。
- **第三方数据源（Bangumi API v0）已接入但默认关闭**：`app/providers/bangumi.py` 实现
  `GET /v0/subjects/{id}` + `GET /v0/subjects/{id}/episodes`，同步范围是库里 `airing/upcoming/stalled`
  且已挂 `bangumi` 映射的番剧（不是全站爬取）；已播集数按 `airdate <= 今天` 的条数计算。
  开启需设 `BANGUMI_ENABLED=true` 与 `BANGUMI_TOKEN`（`https://next.bgm.tv/demo/access-token` 申请），
  未配 token 时 `ProviderUnavailable` → 任务记 success 且 `fetched=0`（不是失败）。
- **覆盖保护**：同步回来的数据只能更新 `source='third_party'` 的记录，**不覆盖人工补录**（`source='manual'`）
  的标题/简介，避免一次同步冲掉人工修正；集数推进对两者都生效（走 `apply_episode_update`，
  写 `last_episode_change_at` 并按需生成提醒）。
- **两种任务类型**：`incremental`（默认）只更新库里已有番剧的集数与元信息；`full` 在此基础上按
  `BANGUMI_FULL_KEYWORDS` 逐个调 `POST /v0/search/subjects` 补搜新番，结果按 `external_ids` 去重后入库
  （同步新建的记录打 `source='third_party'`）。单个关键词补搜失败只记 warning 跳过，不会让整轮任务失败。
- **种子数据里的 `external_id` 是占位符**（`demo-0001` 这种），上游对非数字 id 一律 404。
  所以拿 `seed_data.py` 播出来的库直接跑 `incremental` 一定失败——真实联调要先让真实番剧进来：
  用 `full` 模式（`BANGUMI_FULL_KEYWORDS`）把真实番剧搜进库，之后 `incremental` 才有意义。
- **国内直连 `api.bgm.tv` 会超时**：浏览器能打开 `next.bgm.tv` 是因为浏览器走系统代理，而 curl / Python
  不读系统代理（表现为 `curl: (28) Connection timed out`）。此时在 `.env` 配
  `BANGUMI_PROXY=http://127.0.0.1:7890`（Clash 默认端口）。想先单独验证代理是否可用：
  `curl.exe -x http://127.0.0.1:7890 -I https://api.bgm.tv`，返回 `HTTP/1.1 200` 即通。
- **连通性自检**：`python db/check_bangumi.py --search 芙莉莲`（只读，验证 token / 上游 / 解析）；
  去掉 `--search` 则探测库里可同步番剧的真实集数，加 `--apply` 才会写库。
- **链路贯通性**：抓取异常落 `sync_jobs(status=failed)` 而不是甩 500；离线验证见
  `test/test_bangumi_provider_api.py`（`httpx.MockTransport`，本机无需联网）。
- **全量收录历史番（`db/import_history.py`）**：`incremental` / `full` 只覆盖当季与关键词命中的番，
  要补齐 2000 年至今的整个库得跑它。口径是 `GET /v0/subjects?type=2&limit=100&offset=N` 翻页
  （**唯一支持真翻页的接口**；`POST /search/subjects` 单次硬上限 10 条且忽略 offset，慢 6 倍，不要再用），
  全库 33439 部 / 335 页，4 并发约 11 分钟；按 `air_date` 过滤出 19144 部（2000-01-01 ~ 今天，默认排除 nsfw）。
  ```bash
  python db/import_history.py --dry-run            # 只看计划
  python db/import_history.py --workers 4          # 真跑（可中断，重跑自动续）
  python db/import_history.py --from-year 2015     # 只补某段
  ```
  - 进度记在 `.cache/import_history.json` 的 `done_offsets`，中断重跑只补没抓的页；
  - 抓完先落盘 `.cache/import_history_rows.json`，**入库失败重跑直接读缓存不重抓**（跑完自动删）；
  - 单页 4 次重试（代理 SSL 抖动常见），失败页记入下一轮补，整轮仍以 exit 1 结束提示重跑；
  - 单条脏数据只跳过自己（打印前 20 条），不会让整轮抛栈；
  - 开播超过 400 天的历史番统一按完结处理，否则周更推算会把 2000 年的番算成上万集。
- **封面图必须本地化**：图床 `lain.bgm.tv` 国内直连超时，且对非浏览器 UA 直接返回 `403`
  （实测 urllib 默认 UA 与项目 UA 都可能被拦）。`db/download_covers.py` 固定用桌面 Chrome UA、
  经 `BANGUMI_PROXY` 取 `r/400` 缩略图（约 40KB/张），存到 `backend/static/covers/<id>.jpg`
  并把 `cover_url` 改写成该相对路径，前端按 `/static/covers/*.jpg` 引用。
  `db/sync_season.py` 写库后会**自动**调用它（`--skip-covers` 可关），所以新同步的番不会出现黑卡片。
  手动补齐：`python db/download_covers.py`（先 `--dry-run` 看数量，`--force` 重下，`--size 0` 取原图，
  `--workers 12` 调并发，默认 8）。
  幂等：文件已存在的只改路径，不重复下载。
  全量收录 1.9 万部后待下载量到万级，脚本已从串行改多线程：worker 只做「下载 + 落盘」，
  `cover_url` 改写统一回主线程批量 commit（Session 不跨线程）。实测 12 线程约 4–8 张/秒、零失败，
  中途 Ctrl+C 后重跑会跳过已落盘的图。
- **同步不得覆盖已本地化的封面**：上游每次都会返回 `lain.bgm.tv` 的外网地址，`run_sync`
  照单全收会把 `/static/covers/<id>.jpg` 打回外网，前端又是一片黑卡片。`app/services/sync.py`
  的 `_has_local_cover()` 在本地已有图时跳过 `cover_url` 覆盖（用例见 `test_sync_chain_api.py`）。
- **hero 用单独的高清图**：列表卡 400px 够用，但首页 hero 要铺满约 900px 宽，拉上去会糊。
  `db/fetch_hero_covers.py` 按 Bangumi subject 详情重取原图（实测 1414×2000），压到宽 1200
  存 `static/covers/large/<id>.jpg`；前端 hero 优先用 large，`onerror` 回退普通封面。
  已接入每日更新；手动跑 `python db/fetch_hero_covers.py --top 8`。
- **列表用 240px 缩略图 + HTTP 强缓存**：列表卡只显示 100~310px，拿 400px 原图（约 49KB/张）
  填格子，一屏几十张就多传上兆流量。`db/make_thumbs.py` 把封面压成 240px（quality 78、渐进式）
  存 `static/covers/thumb/<id>.jpg`（约 21KB/张），按 mtime 增量生成、单张坏图只告警。
  前端 `fromAnimeDTO` 给出 `coverThumb`，各处 `<img>` 用 `coverThumb || cover` 并加
  `loading="lazy" decoding="async"`；详情大图与 hero 仍用原图/高清图。
  配套 `main.py` 的 `CachedStaticFiles` 给 `/static` 打 7 天、`/assets` 打 30 天强缓存，
  `index.html` 保持 `no-cache` 以便改版即时生效。实测：首屏 38 张从 1.9MB 降到 865KB，
  二次进入 **0 请求 / 24ms**。已作为每日更新第 5 步；手动跑 `python db/make_thumbs.py [--force]`。

## 六、已知环境限制

> 2026-12-11 复核：下方「agent 进程无法创建 socket」的旧限制**已不成立**，agent 可直接
> `Start-Process` 起 uvicorn 并访问 `127.0.0.1:8000`。保留原文仅作历史记录。

**agent 执行进程**无法创建 socket（`OSError [WinError 10038]`，连 `bind` 都失败），因此由 agent 代跑的
`uvicorn` 起不来，也无法代发任何 HTTP 请求。**用户本机终端不受影响**——`python db/check_bangumi.py`
已在本机实跑成功，`uvicorn` 请在用户自己的终端启动。

另：`api.bgm.tv` 在国内多数网络下需走代理才能访问（浏览器因读系统代理故能打开），
Python / curl 不读系统代理，需在 `.env` 配 `BANGUMI_PROXY`。

不起服务也能做的验证：`services` 层直接调用 + OpenAPI 路由表静态校验
（`tests/test_contract_and_internal.py` 校验 33 条路由齐全且固定路径先于参数路径注册）+
自建同步 ASGI 驱动 `test/support/asgi_driver.py`（不依赖 socket）。

## 七、在线看番（M7）

> 仅本地/自用；不要把本站公开部署为在线影视站。仓库**不内置任何站点规则**。

1. 迁移：`uv run alembic upgrade head`（`0006_online` 建 `online_rules` / `online_bindings` / `online_progress` 三表；先备份真实库）。
2. `.env` 配置：`ONLINE_ENABLED=true`；`ONLINE_OWNER_USER_ID`（0 时回退 `MEDIA_OWNER_USER_ID`）。
   可选 `ONLINE_VIEW_SCOPE=owner|all`、`ONLINE_TIMEOUT`、`ONLINE_RATE_LIMIT` 等，见 `.env.example`。
3. 登录部署者账号，进入「头像菜单 → 看番规则」（`#/settings/online`），导入 Kazumi XPath 规则 JSON。
   规则字段：`name/version/baseURL/searchURL/searchList/searchName/searchResult/chapterRoads/chapterResult`；
   可选扩展 `videoURL`（`{"mode":"xpath"|"regex","value":"..."}`）或 `videoURLs` 数组。
   支持项目已实现的 API 型规则和提供公开媒体地址的嵌入播放器。需要 WebView 的线路可打开源站或手动贴直链。
4. 打开番剧详情 →「在线观看」→ 搜索本番 → 选择条目 → 选线路与分集即可播放。
   播放地址为 2 小时签名令牌；HLS 由 `frontend/assets/vendor/hls.min.js`（hls.js 1.5.20，Apache-2.0，许可证 `hls.LICENSE`）播放；
   代理做 SSRF 校验、头白名单、Range 与 HLS URI 改写；接口/错误码见《接口文档.md》§12。
5. 测试：`pytest test/test_online_api.py`（规则导入、搜索、绑定、分集、解析、代理、进度、越权、SSRF）。
   浏览器验收见根目录 `项目进度.md`、`test/E2E截图/` 与 `test/原型截图/`。

安全边界：令牌绑定登录用户；代理拒绝私网/回环/保留地址与 80/443 以外端口。仅嵌入页可用
`ONLINE_EMBED_HTTPS_HOSTS` 逐项指定例外，如 `player.example.org:8443`，多个值用英文逗号分隔。
例外仍需 HTTPS、有效证书及公网地址，不适用于媒体、手动直链或规则搜索。不转发 Cookie/Authorization；
不存播放直链、不落盘分片；播放不修改追番进度。需要公网访问时请自行加 HTTPS、反向代理与访问控制，
并自行确认当地法律与源站条款。
