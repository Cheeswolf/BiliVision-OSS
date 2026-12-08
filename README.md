# BiliVision

让支持 MCP 的 AI 客户端按需获取 B 站公开视频的真实画面与带时间戳的文本，让模型根据素材自行理解，而非仅依赖第三方摘要。

**版本：v1.2.0 · 实验性、自托管、个人使用。** 本项目不提供公共托管实例，也不保证任意视频均可访问或完整理解。

## 功能

- 获取公开视频的元信息，支持 BV 链接、短链及分 P。
- 按需提取单帧、多帧或带时间戳的网格拼图。
- 优先使用可正常获取且覆盖目标区间的原生字幕，否则本地 CPU 按需 ASR（SenseVoiceSmall + Silero VAD；可选 faster-whisper fallback）。
- V1.2 支持可选本地 B 站登录态字幕发现，优先人工中文字幕、中文 AI 字幕和其他可用语言字幕；`get_transcript(subtitle_only=true)` 只获取字幕，不下载媒体、不运行 ASR。
- 原生字幕可用于超过媒体下载时长限制的视频；下载、抽帧与 ASR 仍受资源限制。
- 使用 MCP 工具提供素材；OAuth 2.1、PKCE、动态客户端注册和本地持久化状态；静态令牌仅用于本地调试。
- 配额、域名校验、缓存管理；无需付费转写模型 API。

## 架构

### 系统逻辑架构

BiliVision 负责获取、处理和返回视频素材，AI 客户端负责理解素材、回答问题。下图展示单个自托管服务内的逻辑模块，不代表独立部署的微服务。

```mermaid
flowchart TB
    Client["AI 客户端<br/>ChatGPT / MCP 兼容客户端"]
    subgraph Service["BiliVision 自托管服务"]
        direction TB
        Auth["接入与鉴权<br/>MCP · OAuth 2.1 · PKCE"]
        Router["MCP 工具路由<br/>server.py"]
        Limits["资源与并发控制<br/>配额 · 缓存上限 · 推理队列"]
        subgraph Processing["媒体与文本处理"]
            direction LR
            Video["视频解析与获取<br/>video_source.py · yt-dlp"]
            Frames["视觉处理<br/>video_frames.py · FFmpeg"]
            Audio["音频提取<br/>audio_tools.py · FFmpeg"]
            Transcript["转写协调<br/>on_demand.py · transcript_source.py"]
            Subtitle["原生字幕发现与读取<br/>subtitles.py · 轨道选择"]
            ASR["本地 CPU ASR<br/>Silero VAD · SenseVoiceSmall<br/>可选 faster-whisper fallback"]
        end
        subgraph Storage["本地持久化"]
            direction LR
            Media[("媒体缓存")]
            TextCache[("字幕与 ASR 区间缓存")]
            OAuthState[("OAuth 状态")]
            Cookie[("可选本地 B 站会话凭据")]
        end
        Auth --> Router
        Auth <--> OAuthState
        Router -->|"get_video_info"| Video
        Router -->|"get_frames"| Frames
        Router -->|"get_audio"| Audio
        Router -->|"get_transcript"| Transcript
        Router -.-> Limits
        Transcript -.-> Limits
        Frames --> Video
        Audio --> Video
        Transcript -->|"查询字幕或读取缓存"| Subtitle
        Cookie -->|"仅用于授权轨道发现与登录检查"| Subtitle
        Transcript -->|"仅需 ASR 时获取媒体"| Video
        Transcript -->|"需转写区间"| ASR
        ASR -->|"带时间戳的片段"| Transcript
        Video <--> Media
        Transcript <--> TextCache
    end
    Bili["外部数据源<br/>Bilibili 公开视频与原生字幕"]
    Client <-->|"工具调用 / JSON / 图像 / 音频"| Auth
    Video <-->|"元数据与媒体"| Bili
    Subtitle <-->|"轨道发现 / 匿名读取字幕正文"| Bili

    classDef entry fill:#dbeafe,stroke:#3b82f6,color:#1e3a8a;
    classDef process fill:#e0f2fe,stroke:#0284c7,color:#0c4a6e;
    classDef storage fill:#fef3c7,stroke:#d97706,color:#78350f;
    classDef external fill:#f1f5f9,stroke:#64748b,color:#334155;
    class Client,Auth,Router entry;
    class Video,Frames,Audio,Transcript,Subtitle,ASR,Limits process;
    class Media,TextCache,OAuthState,Cookie storage;
    class Bili external;
```

### 视频理解与按需转写流程

客户端先查询视频信息，再按问题选择取帧和转写；两者可以独立调用。默认转写只在原生字幕不能完整覆盖目标区间时进入 ASR 路径，并复用已有 ASR 区间缓存。纯字幕模式 `subtitle_only=true` 不进入 ASR 路径，字幕缺失或访问受限时返回明确错误。

```mermaid
flowchart TD
    Start["提交公开视频链接"] --> Info["get_video_info<br/>解析链接、时长、分 P 与缓存信息"]
    Info --> Choice{"按问题选择所需素材"}
    Choice -->|"画面"| F["get_frames<br/>复用媒体缓存，按需下载"]
    F --> FF["FFmpeg 抽帧 / 网格拼图"]
    Choice -->|"文本"| T["get_transcript<br/>确定目标时间区间"]
    T --> Mode{"subtitle_only = true？"}
    Mode -->|"是"| Native["查询可用原生字幕<br/>人工中文 → 中文 AI → 其他语言"]
    Native --> Available{"存在可读取的字幕？"}
    Available -->|"是"| NativeResult["返回字幕与覆盖状态<br/>complete / partial，不运行 ASR"]
    Available -->|"否"| NativeError["返回字幕错误及 error_class<br/>不回退 ASR"]
    Mode -->|"否（默认）"| S{"原生字幕完整覆盖区间？"}
    S -->|"是"| Sub["返回带时间戳的字幕"]
    S -->|"否"| C["读取 ASR 区间缓存<br/>计算尚未覆盖的时间段"]
    C --> G{"存在未覆盖区间？"}
    G -->|"否"| Result["返回转写结果与覆盖状态"]
    G -->|"是"| A["按预算提取局部音频<br/>默认每次新增 ASR 不超过 60 秒"]
    A --> M["Silero VAD + SenseVoiceSmall<br/>必要且兼容时使用 faster-whisper"]
    M --> Save["保存新识别区间"]
    Save --> Result
    Result --> Complete{"status = complete？"}
    Complete -->|"是"| AI["AI 客户端结合素材<br/>理解视频并回答问题"]
    Complete -->|"partial"| Next["客户端按 next_start 续取<br/>复用已处理区间"]
    Next --> T
    Complete -->|"error"| Error["返回错误与已有覆盖信息"]
    FF --> AI
    Sub --> AI
    NativeResult --> AI

    classDef entry fill:#dbeafe,stroke:#3b82f6,color:#1e3a8a;
    classDef process fill:#e0f2fe,stroke:#0284c7,color:#0c4a6e;
    classDef decision fill:#fef3c7,stroke:#d97706,color:#78350f;
    classDef output fill:#dcfce7,stroke:#16a34a,color:#14532d;
    classDef failure fill:#fee2e2,stroke:#dc2626,color:#7f1d1d;
    class Start,Info entry;
    class F,FF,T,C,A,M,Save,Next,Native process;
    class Choice,Mode,Available,S,G,Complete decision;
    class Sub,Result,AI,NativeResult output;
    class Error,NativeError failure;
```

`complete` 表示目标时间区间已覆盖，不代表文字完全准确。纯字幕模式中，字幕片段存在时间空隙时可返回 `partial`；重复请求相同空隙不一定能补齐字幕，也不会触发 ASR。访问受限、下载失败或资源超限时应返回错误；遇到平台拒绝时不规避访问控制。原始音频工具主要用于协议验证，ChatGPT 的视频语义理解以图像和文本为主。

### MCP 工具


| 工具 | 用途 |
|---|---|
| ping | 连通性检查 |
| visual_probe | 合成图片协议探针 |
| get_video_info | 元信息、时长、缓存及配额 |
| get_frames | 按时间提取画面 |
| audio_probe | 原始音频协议探针 |
| get_audio | 指定区间音频 |
| get_transcript | 字幕优先、按需 ASR、部分结果续取；支持 `subtitle_only` |

`get_transcript` 的参数：`video_url`（B 站链接）、`start`（起始秒数，默认 0）、`end`（结束秒数，省略则到片尾）、`subtitle_only`（默认 false）。

纯字幕模式 MCP 调用参数示例（请替换为实际公开视频链接）：

```json
{
  "video_url": "YOUR_BILIBILI_VIDEO_URL",
  "start": 0,
  "subtitle_only": true
}
```

默认模式会按需执行本地 ASR；纯字幕模式不会下载媒体或执行 ASR。超过媒体下载时长上限的视频仍可尝试获取原生字幕。

## 快速开始（Windows）

前置：Windows 10/11 x64、Python 3.11+、FFmpeg/ffprobe、可访问所需上游资源的网络。模型安装约 230 MB，媒体缓存需要额外磁盘空间。

```powershell
git clone https://github.com/Cheeswolf/BiliVision-OSS.git
cd BiliVision-OSS
powershell -ExecutionPolicy Bypass -File .\scripts\install.ps1
powershell -ExecutionPolicy Bypass -File .\scripts\install_models.ps1
powershell -ExecutionPolicy Bypass -File .\scripts\check_env.ps1
powershell -ExecutionPolicy Bypass -File .\scripts\start.ps1
```

默认 MCP 地址为 `http://127.0.0.1:8765/mcp`，探活路径为 `/healthz`。首次启动会生成 OAuth 登录密码，保存在本地 `secrets\oauth_password.txt`，不要提交或分享此文件。

若需要从远端 AI 客户端访问，请自行配置受控的 HTTPS 入口，并同时设置外部 URL 与 Host 白名单。示例域名不可直接访问。

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\start.ps1 -AllowedHosts "mcp.example.com" -PublicUrl "https://mcp.example.com"
```

随后在支持自定义 MCP 的客户端中添加自己的 HTTPS MCP 地址并选择 OAuth。具体配置见[安装指南](docs/INSTALL.md)。使用结束可执行 `scripts\stop.ps1`。

### 可选：配置 B 站登录态字幕

如需发现账户有权访问的字幕轨道，请在本机登录 B 站，并将自己的会话 Cookie 保存至 `secrets/bilibili_cookie.txt`（该目录已被 Git 忽略）。若使用自定义路径，可在启动服务前配置 `BILIVISION_BILIBILI_COOKIE_FILE`；临时测试也可使用 `BILIVISION_BILIBILI_COOKIE` 环境变量，环境变量优先于文件。配置后如服务未读取新设置，请重新启动服务。

- 只将会话凭据保存在自己控制的设备中，限制文件访问权限，不提交 Git，不发送给 AI 客户端。
- 凭据仅用于字幕轨道发现与登录检查，字幕正文请求不携带 Cookie。
- 不配置凭据仍可使用默认按需 ASR；纯字幕模式在缺少所需登录态、登录过期或字幕不可用时返回明确错误。
- 仅访问自己有权获取的内容。详细配置见[安装指南](docs/INSTALL.md#41-可选b-站登录态字幕发现)。

## 已知限制

- V1.2 字幕轨发现可选使用本地登录会话；凭据仅保存在本机，正文请求不携带 Cookie。当前实现不支持新版 Protobuf 字幕接口。请仅访问有权获取的内容，不分享凭据。

- 离散抽帧并非连续视频感知；不能保证复述完整剧情。
- 既有 ChatGPT 连接器实测未将 MCP AudioContent 传入模型上下文，音频语义请通过 get_transcript 获取。不同客户端与版本表现可能不同。
- 区间转写单次默认最多新增 60 秒 ASR 音频；超过预算返回 partial、covered_ranges、missing_ranges、next_start。complete 只表示区间覆盖，不保证文字准确。
- 长视频冷下载和 CPU 转写可能超时。性能取决于硬件、网络、模型状态和缓存；无人工 CER 基准。faster-whisper 需兼容的 CPU/运行时。
- OAuth 面向个人使用，单一登录密码；非生产级多租户服务。公共访问必须认证；不保证客户端重启后的所有连接场景。
- 仅正常访问有权获取的公开视频。不支持绕过登录、付费、DRM、地区限制或平台访问控制；遇到拒绝或 HTTP 412 应停止当前请求，不规避限制。

## 文档与测试

- [安装与配置](docs/INSTALL.md)
- [MCP 工具使用](docs/MCP_TOOL_GUIDE.md)
- [故障排查](docs/TROUBLESHOOTING.md)
- [公开验收摘要](reports/VALIDATION.md)
- [安全与隐私](SECURITY.md)
- [第三方许可](docs/THIRD_PARTY_LICENSES.md)
- [版本记录](CHANGELOG.md)

源码在 `bili_vision/`，运行脚本在 `scripts/`，测试在 `tests/`。模型、下载素材、令牌、原始实验日志不随源码发布。

## 致谢与许可

感谢 [BiliNote](https://github.com/JefferyHcool/BiliNote) 提供的下载、抽帧和字幕处理思路及参考实现，以及 MCP Python SDK、yt-dlp、FFmpeg、sherpa-onnx 等开源生态。BiliVision 是独立项目，与哔哩哔哩、BiliNote 或 OpenAI 无官方隶属关系。

本项目自有代码采用 [MIT License](LICENSE)，上游版权及许可见 [BiliNote 许可副本](docs/licenses/BiliNote-MIT.txt)、[ha-mcp 许可副本](docs/licenses/ha-mcp-MIT.txt) 和[第三方许可声明](docs/THIRD_PARTY_LICENSES.md)。第三方组件和模型仍遵循各自许可。
