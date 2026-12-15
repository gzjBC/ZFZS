# 在线看番 · 代理技术验证（spike）

> 仅用于验证《在线看番-PRD》里风险最高的链路：**签名令牌 → 服务端代理 → HLS 改写 → hls.js 播放 → MP4 Range**。
> 不是生产代码，不接入正式 `backend/`，不部署云端。

## 结论

**链路可行。** 2026-12-14 在本机用 Chrome 实测：

- HLS（m3u8，5 档码率）经代理播放正常，拖到 20s 后继续播放；
- MP4 经代理播放正常，`Range: bytes=0-99` 返回 206 且字节与源站一致；
- 清单里的子清单、分片、`EXT-X-KEY`、`EXT-X-MAP` 全部改写为签名地址；
- 无签名/篡改/过期令牌、内网地址、`file://` 全部拒绝。

## 运行

```powershell
cd test/spike_online
..\..\backend\.venv\Scripts\python.exe -m uvicorn app:app --host 127.0.0.1 --port 8123
# 浏览器打开 http://127.0.0.1:8123/
```

默认测试源：

- HLS：`https://test-streams.mux.dev/x36xhzz/x36xhzz.m3u8`
- MP4：`https://test-videos.co.uk/vids/bigbuckbunny/mp4/h264/360/Big_Buck_Bunny_360_10s_1MB.mp4`

## 验证结果

| 项 | 结果 | 证据 |
|---|---|---|
| 令牌签名 / 篡改 | 篡改后 `403` | `GET /play/<token>x` → 403 |
| 令牌过期 | `410 expired` | 构造 `e=now-10` 的令牌 |
| SSRF：`127.0.0.1` / `10.0.0.1` / `localhost` / `file://` | 全部 `403` | token 接口与 play 接口双重校验 |
| HLS 主清单改写 | 12 行，5 档码率，无源站域名 | 响应中只有 `/api/v1/spike/play/...` |
| HLS 子清单 / 分片 | 子清单再改写，分片 631,868 字节，首字节 `0x47`（TS 同步字节） | 与源站分片 SHA-256 一致 |
| `EXT-X-KEY` / `EXT-X-MAP` | URI 均改写为签名地址 | `rewrite_playlist` 单元检查 |
| MP4 Range | `206`，`Content-Range: bytes 0-99/991017`，100 字节与源站一致 | httpx 对比 |
| HEAD | `200`，带 `content-length` / `content-type` | curl -I |
| Chrome HLS 播放 | 5 档码率，`320x184`，拖到 20s 后从 32.5s 继续，`readyState=4` | `hls-playing.png` |
| Chrome MP4 播放 | `640x360`，`duration=10`，`currentTime=9.0`，`readyState=4` | `mp4-playing.png` |

截图：

- ![HLS 播放](hls-playing.png)
- ![MP4 播放](mp4-playing.png)

## 已知缺口（进正式实现前要补）

1. **重定向未跟随**：spike `follow_redirects=False`；正式版最多跟 3 跳，每跳重做 SSRF 检查。
2. **无限额/限流/并发控制**：正式版按 PRD §8.4 补单分片 64MB、清单 2MB、并发与 20 次/分钟限流。
3. **无鉴权**：spike 的 `/api/v1/spike/token` 是本地开放接口；正式版必须登录 + 部署者校验，令牌绑定 `user_id`。
4. **规则引擎未接入**：spike 只验证播放链路，未做 Kazumi 规则导入/XPath/搜索/分集。
5. **AES-128 只做了 URI 改写**：未用真实加密流跑通 key 请求；正式版需补一条加密流用例。
6. **上游速度未隔离**：首个 HLS 分片从公开测试源拉取约 10–30 秒，是源站慢，不是代理额外开销；正式版需用本地 HLS 做基准，确认代理 P95。
7. **`hls.js` 版本**：spike 用 1.5.20；正式版锁定版本并保留 `hls.LICENSE`。

## 文件

| 文件 | 说明 |
|---|---|
| `app.py` | FastAPI spike：签名令牌、HLS 改写、MP4/HLS 代理、HEAD、SSRF |
| `index.html` | 验证页：hls.js + 原生 MP4 播放、状态与日志 |
| `hls.min.js` / `hls.LICENSE` | hls.js 1.5.20 与许可证 |
| `hls-playing.png` / `mp4-playing.png` | Chrome 实测截图 |

**不要把本目录当生产代码提交到 `frontend/` 或 `backend/`；正式实现按 PRD §6/§8 重写。**
