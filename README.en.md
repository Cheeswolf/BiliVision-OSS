<p align="center"><img src="docs/images/bilivision-icon.png" width="84" height="84" alt="BiliVision"></p>

<h1 align="center">BiliVision</h1>

<p align="center"><strong>Give your AI eyes on Bilibili</strong></p>

<p align="center"><a href="README.md">简体中文</a> · English</p>

Paste a Bilibili link into ChatGPT and ask what changed on screen. BiliVision gives an image-capable MCP client timestamped video frames and dialogue so you can check the answer against the original clip.

[Live example](#live-example) · [Quick start](#quick-start) · [Tools](#tools) · [Troubleshooting](#troubleshooting)

**v1.2.0 · Experimental · Self-hosted for personal use**  
You run the MCP server. There is no public instance.

- **Inspect a moment.** Request a frame by timestamp or scan a labeled contact sheet. BV links, short links and multi-part videos are supported.
- **Find the dialogue.** Read Bilibili subtitles first. If coverage is incomplete, transcribe the requested audio on your CPU without a paid speech API.
- **Choose what you send.** You can request subtitles alone. Your AI client receives the requested material, so check its data policies before processing sensitive content.

## Live example

**What would you miss if you only read the subtitles?**

In a ChatGPT test with [伊莫可Imoko’s video at 00:43](https://www.bilibili.com/video/BV1MUtP6PEnd?t=43), the two sources told different parts of the joke.

| Source | Observation |
| --- | --- |
| Bilibili AI subtitles, 00:41.92–00:43.64 | “I’m heading home.” |
| Frame at 00:43 | The character’s visible eye is a spiral. A yellow caption above her head jokes about returning to the respawn point. |

The line sounds like an ordinary goodbye. The spiral eye suggests she’s still dizzy and trying to act fine.

<details>
<summary>Try this prompt after connecting</summary>

```text
https://www.bilibili.com/video/BV1MUtP6PEnd
Use BiliVision to read the subtitles from 00:32 to 00:46 and inspect the frame at 00:43.
What does the character say? Describe her eye and translate the text above her head.
Separate the dialogue, visual details and your interpretation. Flag anything unclear.
```

The test used cached video, a six-frame grid at 2, 9, 17, 25, 34 and 43 seconds, and the subtitle track from 32 to 46 seconds. The prompt above requests just the relevant frame.

</details>

### Which two letters changed in the Git command?

![At 00:02 git status --shrot fails. At 00:06 git status --short lists the file.](docs/images/bilivision-frames.gif)

*Local demonstration using the [frame extraction code](bili_vision/video_frames.py) on a homemade clip. The question and explanation were added afterwards. This GIF does not show a live ChatGPT session.*

## Quick start

**Experimental launchers.** With Python 3.14 x64 (Tk included) and FFmpeg on PATH, double-click `BiliVision.cmd` on Windows. For Linux, see [Docker Compose and desktop instructions](docs/LAUNCH.md). Manual setup follows.

### 1. Start the server on Windows

Use Windows 10/11 x64, Git, Python 3.11+, and about 3 GB of free space. Put `ffmpeg` and `ffprobe` on your PATH. The machine needs access to GitHub and Bilibili. The initial SenseVoice archive is about 1 GB.

Run in PowerShell.

```powershell
git clone https://github.com/Cheeswolf/BiliVision-OSS.git
cd BiliVision-OSS
powershell -ExecutionPolicy Bypass -File .\scripts\install.ps1
powershell -ExecutionPolicy Bypass -File .\scripts\install_models.ps1
powershell -ExecutionPolicy Bypass -File .\scripts\check_env.ps1
powershell -ExecutionPolicy Bypass -File .\scripts\start.ps1
```

The first start creates an OAuth password in `secrets\oauth_password.txt`. Keep this file private.

### 2. Connect your client

**Local client.** Connect to `http://127.0.0.1:8765/mcp` using OAuth. Check that the server responds locally.

```powershell
Invoke-RestMethod http://127.0.0.1:8765/healthz
```

**Remote clients such as ChatGPT.** Set up an HTTPS endpoint you control that forwards to the local service. Replace both example domains below with your own. This command configures the server and host allowlist. It does not create the HTTPS endpoint.

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\start.ps1 -AllowedHosts "mcp.example.com" -PublicUrl "https://mcp.example.com"
```

Add `https://mcp.example.com/mcp` with your own domain in a client that supports custom MCP servers. Choose OAuth and enter the generated password on the authorization page. Require authentication for all remote access. Keep the host awake and connected.

### 3. Verify that images reach the model

> Call BiliVision’s ping and visual_probe. Describe the shapes and colors from left to right. Tell me if you received no image.

The probe uses a synthetic image. To check video access separately, paste a public video link you have permission to use and ask for a six-frame grid with timestamps.

Stop the server with `powershell -ExecutionPolicy Bypass -File .\scripts\stop.ps1`.

## Tools

| Tool | What it returns |
| --- | --- |
| `get_video_info` | Duration, resolution, cache state and resource limits |
| `get_frames` | Individual frames or a timestamped grid |
| `get_transcript` | Timestamped subtitles or speech recognition results, including coverage |
| `ping`, `visual_probe` | Connectivity check and a synthetic test image |
| `audio_probe`, `get_audio` | Protocol test audio or an audio segment. Some clients do not pass raw audio to the model. |

For a subtitle-only request, pass these arguments to `get_transcript`. Times are in seconds. Omit `end` to request the rest of the video.

```json
{"video_url":"https://www.bilibili.com/video/BV1MUtP6PEnd","start":32,"end":46,"subtitle_only":true}
```

This mode skips media downloads and speech recognition, even if subtitles have gaps. It can work beyond the media duration limit. Missing or restricted tracks can return an error.

By default the server prefers human Chinese subtitles, then Chinese AI subtitles, then other available languages. Local transcription uses Silero VAD and SenseVoiceSmall with optional faster-whisper fallback. The default budget allows 60 seconds of new transcription per call. For partial ASR results, check `missing_ranges` and resume at `next_start`. A complete range can still contain recognition errors.

**Optional signed-in subtitle discovery.** Store your own session cookie in `secrets/bilibili_cookie.txt` with restricted permissions. Restart if needed. The cookie is used for track discovery and login checks. Subtitle text is fetched anonymously. Never send cookies to the AI client or commit them.

## Troubleshooting

| Symptom | First check |
| --- | --- |
| Remote connection fails after sleep | Wake the host, check `/healthz` locally, then check the HTTPS tunnel and retry `ping`. |
| Text works but images are missing | Run `visual_probe` and confirm the client passes image blocks to the model. |
| A long video times out | Try subtitles only, then request a shorter interval if needed. Cold downloads and CPU inference can take time. |
| The platform denies access or returns HTTP 412 | Stop the request. Respect login, payment, region and DRM restrictions. |

Sampled frames can miss brief actions. The newer Protobuf subtitle interface is unsupported. OAuth uses a single password and is intended for personal deployments.

## Documentation and license

[Security and privacy](SECURITY.md) · [MIT License](LICENSE) · [Third-party notices](docs/THIRD_PARTY_LICENSES.md)

More guides in Chinese · [Installation](docs/INSTALL.md) · [Tool guide](docs/MCP_TOOL_GUIDE.md) · [Architecture](README.md#技术架构) · [Troubleshooting](docs/TROUBLESHOOTING.md) · [Validation](reports/VALIDATION.md) · [Changelog](CHANGELOG.md)

Thanks to [BiliNote](https://github.com/JefferyHcool/BiliNote) for its reference implementation, and to the MCP Python SDK, yt-dlp, FFmpeg and sherpa-onnx communities. BiliVision is independent of Bilibili, BiliNote and OpenAI. Third-party code and models retain their own licenses, including [BiliNote](docs/licenses/BiliNote-MIT.txt) and [ha-mcp](docs/licenses/ha-mcp-MIT.txt).
