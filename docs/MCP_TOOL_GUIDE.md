# MCP 工具使用规范

面向调用方（ChatGPT 自定义连接器）。目标是**按需取素材、不重复加载、不浪费配额**。

## 一、总则

1. **先 `get_video_info`，再取素材。** 用它确认时长、分辨率、是否已缓存、当前配额。
2. **视频只下载一次。** 同一 URL 命中缓存后，后续 `get_frames` / `get_audio` / `get_transcript` 不再下载；不要重复提交相同 URL。
3. **先概览、后细节。** 先用 6–9 帧网格理解整体，再对关键时间点取单帧。
4. **音频理解只用 `get_transcript`。** `audio_probe` / `get_audio` 在 ChatGPT 中返回空对象（已实测），不要依赖它们理解内容。
5. **每轮只请求必要内容。** 相同参数不要重复调用；一次网格能回答的问题不要拆成多次单帧。
6. **时间戳单位是秒**，范围 `[0, duration]`；越界会被裁剪到边界。

## 二、工具契约

### `get_video_info(video_url?)`
返回 JSON 文本：`video_id`、`title`、`duration_seconds`、`source_width/height`、`frame_width/height`、`fps`、`cached_video`、`limits`、`cache`。
`video_url` 省略时使用默认测试视频。支持的链接：BV 页、`b23.tv` 短链、带 `?p=N` 的分 P。

### `get_frames(video_url?, timestamps?, count?, grid?, columns?)`
返回 PNG 图像内容块。

| 参数 | 说明 |
|---|---|
| `timestamps` | 秒列表，最多 12 个；例如 `[3, 18, 42]` |
| `count` | 省略 `timestamps` 时均匀采样 1–12 帧（默认 9） |
| `grid` | `true` 返回一张带 `mm:ss` 标签的拼图；`false` 每帧单独返回 |
| `columns` | 拼图列数，1–4（默认 3） |

- 概览：`count=6, grid=true`。
- 精确定位：`timestamps=[T], grid=false`。
- 拼图每格都有 `mm:ss`，可直接引用时间点。

### `get_transcript(video_url?, start?, end?, subtitle_only?)`

返回 JSON 文本，保留旧字段并新增完整性字段：

| 字段 | 含义 |
|---|---|
| `source` | `bilibili_subtitle` / `sensevoice_small` / `faster_whisper` / `mixed` |
| `language` | 字幕语言或 SenseVoice 自动识别语言；无法确定时为 `unknown` |
| `start` / `end` | 请求回显（`end=None` 仍为 `null`） |
| `effective_start` / `effective_end` | 裁剪到 `[0, duration]` 后实际处理的区间 |
| `segments[{start,end,text}]` / `full_text` | 区间内片段与拼合文本 |
| `complete` / `status` | `complete` 或 `partial`（`error` 时带 `error`/`error_class`） |
| `covered_ranges` / `missing_ranges` | 已处理/未处理区间（秒，半开） |
| `next_start` | `partial` 时的续取起点；`complete` 为 `null` |
| `cache_hit` | 本次是否完全由缓存满足（0 秒新 ASR） |
| `engines` / `fallback_reason` | 实际引擎计数；发生 fallback 时的简短原因 |
| `subtitle` | 字幕状态（`state`/`used`/`cached`/`stale`/`language`） |
| `timings` | `total/subtitle/queue/extract/vad/asr/asr_audio/model_init/engine_*` 秒数 |
| `vad` | `ranges_discovered/processed/skipped/tiny_merged/silent_chunks/empty_text_chunks/audio_peak`，`scope=new_audio_only` |

用法：

- **纯字幕模式**：`subtitle_only=true` 不下载视频、不提取音频、不执行 ASR；按人工中文、中文 AI、其他可用语言的优先级选择字幕。可选本地登录态配置见安装指南。无可用字幕、登录过期或访问受限时返回 `status=error`，错误类别包括 `SubtitleLoginRequired`、`SubtitleLoginExpired`、`SubtitleAccessDenied` 和 `SubtitleUnavailable`，不回退 ASR。
- 片段优先：`start=T-15, end=T+15`；只处理该区间缺口，已缓存部分 0 秒 ASR。
- 单次最多新增 60 秒 ASR 音频；`status=partial` 时用 `next_start` 继续，直到 `complete=true`，不要丢弃 `missing_ranges`。
- 全片：`start=0, end=<duration>` 会按 60 秒分多次返回 partial 或一次 complete，取决于剩余预算与缓存。
- 静音/无语音：`complete=true`、`segments=[]`，不是错误；`vad.empty_text_chunks` 表示有音频但无文本。
- 长视频无字幕时逐段请求比一次请求全片更省时：每次只新增 60 秒，失败可重试。
- 客户端超时不会中止已开始的推理；重试时优先请求相同区间以复用缓存。

### `get_audio(start?, end?, video_url?)`
返回 MP3 音频块。**ChatGPT 侧不可感知**，仅用于协议测试或非 ChatGPT 客户端。

### `audio_probe()`
返回随机音序列 WAV。**ChatGPT 侧不可感知**，仅用于 AudioContent 协议验证。

### `ping()` / `visual_probe()`
连通性与合成图自检；不参与视频理解。

## 三、推荐流程

### A. 快速了解一个视频（最省配额）
1. `get_video_info()`
2. `get_frames(count=6, grid=true)`
3. `get_transcript(0, duration)`
4. 基于网格与转写回答；需要细节时再取 1–3 张单帧。

### B. 回答"第 T 秒发生了什么"
1. `get_video_info()`（复用已知时长，不重复调用）
2. `get_frames(timestamps=[T-2, T, T+2], grid=false)`
3. `get_transcript(T-15, T+15)`
4. 只在必要时扩大时间窗。

### C. 剧情复述
1. `get_frames(count=9, grid=true)` 建立整体印象
2. `get_transcript(0, duration)` 获取对白/旁白
3. 若转写有缺口，再对缺口时间段补 `get_frames` 单帧，不必重取全片。

## 四、配额与错误

| 限制 | 默认 |
|---|---|
| 工具调用 | 30 次/分钟 |
| 新视频下载 | 3 次/10 分钟 |
| 媒体下载时长 | 1800 s |
| 单视频体积 | 300 MB |
| 缓存 | 2 GB（LRU） |

- `rate limit` / `download limit`：等待窗口结束，不要立刻重试。
- `401`：连接器未完成 OAuth 授权或 token 过期；重新在 ChatGPT 中连接并输入本地 OAuth 密码。
- `421 Invalid Host header`：隧道域名未加入 `BILIVISION_ALLOWED_HOSTS`。
- `video is ... long`：超过媒体下载时长上限；原生字幕可独立读取，纯字幕模式不触发媒体下载。
- `unsupported host`：只支持公开 B 站 https 链接。

## 五、不要做

- 不要为同一视频反复调用 `get_frames` 获取相同时间点。
- 不要把 `get_audio`/`audio_probe` 的空结果误判为"视频没有声音"；请用转写判断。
- 不要一次请求超过 12 帧；需要更多时按时间分段、分轮获取。
- 不要依赖未缓存的首次下载速度；长视频首次获取可能需要数十秒。
