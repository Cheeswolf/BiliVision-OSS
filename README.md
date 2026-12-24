<p align="center"><img src="docs/images/bilivision-icon.png" width="84" height="84" alt="BiliVision"></p>

<h1 align="center">BiliVision</h1>

<p align="center"><strong>让你的 AI 看见 B 站视频里的细节</strong></p>

<p align="center">简体中文 · <a href="README.en.md">English</a></p>

把 B 站链接发给 ChatGPT，问它「她说要回家时，头顶那行小字写了什么？」BiliVision 可以取出那一秒的画面和前后的台词，让你对照原片核实答案。

[在线实测](#在线实测) · [快速开始](#快速开始) · [工具参数](docs/MCP_TOOL_GUIDE.md) · [故障排查](docs/TROUBLESHOOTING.md)

**v1.2.0 · 个人自托管 · 实验版**　需要自行部署 MCP 服务并连接支持图像的客户端。项目不提供公共实例。

- **看画面**　指定时间取帧，或用带时间戳的拼图浏览全片。支持 BV 链接、短链和分 P。
- **查台词**　优先读取 B 站字幕。字幕覆盖不足时，可在本机 CPU 上转写所需片段，无需付费转写 API。
- **控制发送的内容**　可以只取字幕。客户端会收到请求的素材，处理敏感内容前请确认客户端的数据使用方式。

## 在线实测

**她说要回家时，画面里有什么是字幕没告诉你的？**

在 ChatGPT 中通过 BiliVision 查看了伊莫可Imoko 的[《小时候的命有多硬》](https://www.bilibili.com/video/BV1MUtP6PEnd?t=43)。以下是这次调用的结果摘要。

| 素材 | 实际看到的内容 |
| --- | --- |
| 00:41.92–00:43.64 的 B 站 AI 字幕 | “我先回家了” |
| 00:43 的画面 | 角色侧过脸，露出的眼睛呈螺旋状，头顶还有黄色小字“想回泉水了”。 |

台词听起来像一句普通的告别。看到螺旋眼和头顶的吐槽，才明白她可能还晕着，在强装镇定。

<details>
<summary>在自己的客户端里复现</summary>

接入 BiliVision 后，复制下面的提问。先让模型分别描述两种素材，再请它解释笑点。

```text
https://www.bilibili.com/video/BV1MUtP6PEnd
请用 BiliVision 读取 00:32 到 00:46 的字幕，并单独查看 00:43 的画面。
角色这时说了什么？她的眼睛是什么样的？头顶写了什么？
请区分字幕、画面和你的推断，没看清的地方不要猜。
```

本次实测使用了已缓存的视频。ChatGPT 收到了 `get_frames` 返回的 6 帧拼图（第 2、9、17、25、34、43 秒）和 `get_transcript` 返回的 32–46 秒字幕。只想核对这处细节时，取第 43 秒一帧即可。

</details>

## 可以怎么问

### 编程教程里，哪两个字母写反了？

![本地抽帧演示：00:02 的 git status --shrot 报错，00:06 改为 git status --short 后成功列出文件](docs/images/bilivision-frames.gif)

*本地演示 · 用 [BiliVision 抽帧代码](bili_vision/video_frames.py) 从自制的 Git 教程片段提取两帧。提问和讲解为后期添加，未经过 B 站下载或 ChatGPT 在线调用。*

遇到老师只说“把这里改一下”的教程，可以把视频链接和下面的问题一起发给 AI。

> 03:20 那条命令为什么报错？请对照修改前后的终端画面和老师的讲解，指出具体改了哪个参数。看不清的地方请标出来。

| 需要核对的内容 | AI 可以向 BiliVision 请求的素材 |
| --- | --- |
| 屏幕上改了什么？ | 用 `get_frames` 提取 03:18、03:20、03:25 的画面，逐帧对比 |
| 老师怎么解释？ | 用 `get_transcript` 读取 03:10–03:35 的字幕，覆盖不足时按需转写 |
| 怎样回到原片核实？ | 根据画面和文本的时间戳，在回答中标出对应位置 |

还可以试试这些问法。

- **找演示片段**　“先取 9 张带时间戳的缩略图，帮我找出可能出现实机演示的时间段，再单独查看关键帧。”
- **读长课字幕**　“只读取原生字幕，按章节列出知识点和时间戳。标出缺失区间，不下载视频，不做语音转写。”

BiliVision 提供素材，回答由你使用的 AI 生成。抽帧可能漏掉短暂动作，字幕也可能有误。需要核实细节时，可以指定更密集的时间点。

## 快速开始

**新入口（试用）**　已安装 Python 3.14 x64（含 Tk）和 FFmpeg 的 Windows 用户可以解压仓库后双击 `BiliVision.cmd`。Linux 主机可选 Docker Compose。详见[桌面管理与容器部署](docs/LAUNCH.md)。下面保留 PowerShell 手动安装步骤。

### 1. 在 Windows 上启动服务

准备 Windows 10/11 x64、Git、Python 3.11+ 和约 3 GB 可用空间。确保 `ffmpeg`、`ffprobe` 已加入 PATH，网络能访问 B 站和 GitHub。首次下载的 SenseVoice 压缩包约 1 GB。

在 PowerShell 中运行以下命令。

```powershell
git clone https://github.com/Cheeswolf/BiliVision-OSS.git
cd BiliVision-OSS
powershell -ExecutionPolicy Bypass -File .\scripts\install.ps1
powershell -ExecutionPolicy Bypass -File .\scripts\install_models.ps1
powershell -ExecutionPolicy Bypass -File .\scripts\check_env.ps1
powershell -ExecutionPolicy Bypass -File .\scripts\start.ps1
```

首次启动会生成 OAuth 登录密码，保存在 `secrets\oauth_password.txt`。请勿提交或分享此文件。

### 2. 连接 AI 客户端

**同一台电脑上的客户端**可以使用 `http://127.0.0.1:8765/mcp`，认证方式选 OAuth。用以下命令检查本机服务是否响应。

```powershell
Invoke-RestMethod http://127.0.0.1:8765/healthz
```

如果服务跑在个人电脑上，请保持电脑联网且处于唤醒状态。电脑从睡眠或休眠恢复后，若连接失败，先检查本机服务和公网隧道，再重试 `ping`。

**ChatGPT 等远程客户端**无法直接访问你电脑上的 `127.0.0.1`。先按[接入指南](docs/INSTALL.md)配置受控的 HTTPS 入口，再把下方两处示例域名换成自己的域名并运行。

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\start.ps1 -AllowedHosts "mcp.example.com" -PublicUrl "https://mcp.example.com"
```

在支持自定义 MCP 的客户端添加 `https://你的域名/mcp`，选择 OAuth，在授权页输入首次启动生成的密码。请始终为公网入口启用认证。

### 3. 验证客户端能收到画面

连接后，在对话里试着发送以下请求。

> 请调用 BiliVision 的 `ping` 检查连接，再调用 `visual_probe`，描述你实际看到的测试图片。如果没有收到图片，请直接告诉我。

这一步使用合成图片，只检查连接和图像传递。再选一条你有权访问的 B 站公开视频，附上链接试试下面的请求。

> 先查视频时长，再均匀抽取 6 帧拼成一张图。按时间戳描述每幅画面，只说画面里能确认的内容。

遇到问题可查看[故障排查](docs/TROUBLESHOOTING.md)。使用结束后运行 `powershell -ExecutionPolicy Bypass -File .\scripts\stop.ps1`。

## 字幕与语音转写

默认优先读取原生字幕，依次尝试人工中文字幕、中文 AI 字幕和其他可用语言。字幕无法完整覆盖请求区间时，服务会复用缓存，按需在本机转写。默认引擎为 SenseVoiceSmall + Silero VAD，可选 faster-whisper。

如果只想读取字幕，调用 `get_transcript` 时设置 `subtitle_only=true`。这次调用不会下载媒体或启动转写，适合先查询超过媒体下载时长上限的长视频。字幕不可用时会返回错误，字幕有空隙时可能返回 `partial`。

### 可选：配置 B 站登录态字幕

如需发现账户有权访问的字幕轨道，请在本机登录 B 站，并将自己的会话 Cookie 保存至 `secrets/bilibili_cookie.txt`（该目录已被 Git 忽略）。若使用自定义路径，可在启动服务前配置 `BILIVISION_BILIBILI_COOKIE_FILE`；临时测试也可使用 `BILIVISION_BILIBILI_COOKIE` 环境变量，环境变量优先于文件。配置后如服务未读取新设置，请重新启动服务。

- 只将会话凭据保存在自己控制的设备中，限制文件访问权限，不提交 Git，不发送给 AI 客户端。
- 凭据仅用于字幕轨道发现与登录检查，字幕正文请求不携带 Cookie。
- 不配置凭据仍可使用默认按需 ASR；纯字幕模式在缺少所需登录态、登录过期或字幕不可用时返回明确错误。
- 仅访问自己有权获取的内容。详细配置见[安装指南](docs/INSTALL.md#41-可选b-站登录态字幕发现)。

## MCP 工具

| 工具 | 用途 |
|---|---|
| `ping` | 连通性检查 |
| `visual_probe` | 合成图片协议探针 |
| `get_video_info` | 元信息、时长、缓存及配额 |
| `get_frames` | 按时间提取画面 |
| `audio_probe` | 原始音频协议探针 |
| `get_audio` | 指定区间音频 |
| `get_transcript` | 字幕优先、按需 ASR、部分结果续取，支持 `subtitle_only` |

`get_transcript` 的参数：`video_url`（B 站链接）、`start`（起始秒数，默认 0）、`end`（结束秒数，省略则到片尾）、`subtitle_only`（默认 false）。

以下示例只读取字幕。请将 `YOUR_BILIBILI_VIDEO_URL` 替换为实际的公开视频链接。

```json
{
  "video_url": "YOUR_BILIBILI_VIDEO_URL",
  "start": 0,
  "subtitle_only": true
}
```

完整参数、配额与续取示例见[工具指南](docs/MCP_TOOL_GUIDE.md)。

## 已知限制

- 当前实现不支持新版 Protobuf 字幕接口。
- 离散抽帧并非连续视频感知，不能保证复述完整剧情。
- [早期测试](reports/VALIDATION.md)中，ChatGPT 连接器未将原始音频传给模型。要了解视频里说了什么，请用 `get_transcript`。不同客户端与版本表现可能不同。
- 每次请求默认最多新增 60 秒语音转写（ASR）。超出预算时返回 `partial`，可按 `next_start` 续取，用 `covered_ranges` 和 `missing_ranges` 检查覆盖范围。`complete` 只表示区间覆盖，不保证文字准确。
- 长视频冷下载和 CPU 转写可能超时。性能取决于硬件、网络、模型状态和缓存。目前没有人工核对的字错率（CER）基准。faster-whisper 需兼容的 CPU/运行时。
- OAuth 面向个人使用，单一登录密码，不适合多用户生产环境。公共访问必须认证。不保证客户端重启后的所有连接场景。
- 仅正常访问有权获取的公开视频。不支持绕过登录、付费、DRM、地区限制或平台访问控制。遇到拒绝或 HTTP 412 应停止当前请求，不规避限制。

## 技术架构

<details>
<summary>系统架构与数据流</summary>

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

</details>

<details>
<summary>抽帧、字幕与按需转写流程</summary>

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

</details>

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
