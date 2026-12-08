# 安装指南（Windows）

适用版本：V1.2.0。目标：一台可访问 B 站公开视频的 Windows 10/11 机器。

## 1. 前置要求

| 项 | 要求 |
|---|---|
| 系统 | Windows 10/11 x64 |
| Python | 3.11+（推荐 3.14） |
| FFmpeg | `ffmpeg` 与 `ffprobe` 在 PATH 中（建议 Gyan.dev full build） |
| 磁盘 | 约 3 GB（依赖 + 模型 + 缓存） |
| 网络 | 可访问 bilibili.com 与 GitHub（首次下载模型） |

检查：

```powershell
python --version
ffmpeg -version
ffprobe -version
```

## 2. 安装环境

```powershell
cd <仓库根目录>
powershell -ExecutionPolicy Bypass -File .\scripts\install.ps1
```

脚本会创建 `.venv`、安装 `requirements.txt`，并提示下一步。
若 PowerShell 禁止脚本，使用 `-ExecutionPolicy Bypass`（只影响当前进程）。

 > 沙箱环境提示：若 `pip` 因临时目录权限失败，请在非沙箱终端执行，
> 或参考 `docs/TROUBLESHOOTING.md`。

## 3. 安装模型

```powershell
# SenseVoiceSmall int8 + Silero VAD（约 230 MB）
powershell -ExecutionPolicy Bypass -File .\scripts\install_models.ps1

# 可选：faster-whisper small fallback（约 486 MB）
powershell -ExecutionPolicy Bypass -File .\scripts\install_models.ps1 -Whisper
```

模型下载到 `artifacts\models\`（gitignore），只保留 SenseVoice int8、tokens 与 VAD。
重复执行会跳过已存在的模型；`-Force` 可强制重装。

## 4. 认证配置（OAuth 2.1）

ChatGPT 自定义 MCP 连接器只支持 **OAuth**、**无认证** 或两者混合，**不支持自定义 API key**。本项目实现标准 OAuth 2.1（授权码 + PKCE S256、DCR、受保护资源元数据），由 MCP Python SDK 提供协议路由。

首次 `start.ps1` 生成登录密码：

```
secrets\oauth_password.txt
```

- ChatGPT 连接器选择 **OAuth**；授权页打开后输入该密码。
- 服务端自动发布 `/.well-known/oauth-protected-resource` 与 `/.well-known/oauth-authorization-server`；支持动态客户端注册与 token 撤销。
- DCR 客户端、令牌和 HMAC 签名密钥持久化在 `BILIVISION_OAUTH_STATE_DIR`（默认 `%PROGRAMDATA%\BiliVision\oauth`），重启/更新代码后同一 ChatGPT 连接继续有效。该目录含令牌，请只授予服务账户访问权限并纳入备份策略；不要放进 Git 仓库。
- 公网使用时必须传 `-PublicUrl "https://<域名>"`，保证 issuer/resource 与外部 URL 一致。
- `-StaticToken` 仅供本地脚本/回归使用（`secrets\access_token.txt`），ChatGPT 无法使用该模式。
- `-AllowAnonymous` 仅限 `127.0.0.1` 调试，禁止公网。

`/healthz` 不需要认证，仅用于本机探活。

### 4.1 可选：B 站登录态字幕发现

若需要访问账户有权获取的字幕，可在本机 `secrets/bilibili_cookie.txt` 配置自己的会话 Cookie，或者通过 `BILIVISION_BILIBILI_COOKIE_FILE` 指定凭据文件；临时测试可使用 `BILIVISION_BILIBILI_COOKIE` 环境变量（优先于文件）。凭据应仅保存在本机、限制文件访问权限，不提交 Git、不发送给 MCP 客户端。字幕正文请求不携带 Cookie。未配置、过期或访问受限时，纯字幕模式返回错误，不规避平台访问限制。

## 5. 启动与停止

```powershell
# 本地默认 OAuth（issuer=http://127.0.0.1:8765）
powershell -ExecutionPolicy Bypass -File .\scripts\start.ps1
# 公网隧道：issuer/resource 必须是外部 HTTPS URL
powershell -ExecutionPolicy Bypass -File .\scripts\start.ps1 -AllowedHosts "<域名>" -PublicUrl "https://<域名>"
powershell -ExecutionPolicy Bypass -File .\scripts\status.ps1
powershell -ExecutionPolicy Bypass -File .\scripts\stop.ps1
```

默认监听 `127.0.0.1:8765`。可用 `-Port` 或环境变量 `BILIVISION_PORT` 修改。
后台进程 PID、日志与隧道 URL 在 `.runtime\`。

### 手动启动（调试）

```powershell
$env:BILIVISION_ACCESS_TOKEN = Get-Content secrets\access_token.txt -Raw
$env:BILIVISION_ALLOWED_HOSTS = ""
.\.venv\Scripts\python.exe -m bili_vision.server
```

## 6. 公网临时接入（ngrok）

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\set_ngrok_authtoken.ps1
powershell -ExecutionPolicy Bypass -File .\scripts\start_ngrok.ps1
# 记下输出域名，然后：
powershell -ExecutionPolicy Bypass -File .\scripts\start.ps1 -AllowedHosts "<域名>" -PublicUrl "https://<域名>"
```

ChatGPT → Plugins → Add custom MCP server → `https://<域名>/mcp` → 认证方式选 **OAuth** → 授权页输入 `secrets\oauth_password.txt` 的密码。
实验结束：`scripts\stop.ps1`，并移除 ngrok 凭据：

```powershell
[Environment]::SetEnvironmentVariable('NGROK_AUTHTOKEN', $null, 'User')
```

## 7. 关键环境变量

| 变量 | 默认 | 说明 |
|---|---|---|
| `BILIVISION_OAUTH_PASSWORD` | 无（OAuth 必填） | 授权页登录密码；由 `start.ps1` 自动生成并注入 |
| `BILIVISION_PUBLIC_URL` | `http://127.0.0.1:8765` | OAuth issuer / resource；公网必须是 `https://<域名>` |
| `BILIVISION_OAUTH_STATE_DIR` | `%PROGRAMDATA%\BiliVision\oauth`（Windows） | OAuth 持久化目录：DCR 客户端、令牌、签名密钥；必须是绝对路径且位于代码目录之外 |
| `BILIVISION_ACCESS_TOKEN` | 无 | 仅 `-StaticToken` 本地模式使用 |
| `BILIVISION_ALLOW_ANONYMOUS` | 空 | 仅 loopback 调试，禁止公网 |
| `BILIVISION_ALLOWED_HOSTS` | 空 | 额外信任的 Host（隧道域名，逗号分隔） |
| `BILIVISION_PORT` | 8765 | 监听端口 |
| `BILIVISION_MAX_CALLS_PER_MINUTE` | 30 | 工具调用频率 |
| `BILIVISION_MAX_DOWNLOADS_PER_10_MINUTES` | 3 | 新视频下载频率 |
| `BILIVISION_BILIBILI_COOKIE_FILE` | `secrets/bilibili_cookie.txt` | 可选，本地字幕发现凭据文件 |
| `BILIVISION_BILIBILI_COOKIE` | 无 | 可选，临时凭据环境变量，优先于文件 |
| `BILIVISION_MAX_VIDEO_SECONDS` | 1800 | 媒体下载时长上限，不限制原生字幕读取 |
| `BILIVISION_MAX_VIDEO_BYTES` | 300 MB | 单视频体积上限 |
| `BILIVISION_CACHE_LIMIT_BYTES` | 2 GB | 媒体/转写缓存上限 |
| `BILIVISION_SHORT_AUDIO_SECONDS` | 60 | 不超过该时长走单次直推，否则 VAD 分段 |
| `BILIVISION_TRANSCRIPT_CHUNK_SECONDS` | 60 | 单次局部提取/识别的最大音频块 |
| `BILIVISION_TRANSCRIPT_MAX_ASR_SECONDS` | 60 | 单次请求最多新增的 ASR 音频秒数；超出返回 partial |
| `BILIVISION_TRANSCRIPT_MIN_ASR_SECONDS` | 0.2 | 最小处理粒度（秒），用于短缺口 |
| `BILIVISION_TRANSCRIPT_INFERENCE_CONCURRENCY` | 1 | 推理并发；仅 1 通过验证，设置为 2 会被强制回 1 |
| `BILIVISION_TRANSCRIPT_MAX_WAITERS` | 2 | 推理队列最多等待请求数，超出返回可重试 busy |
| `BILIVISION_TRANSCRIPT_QUEUE_TIMEOUT_SECONDS` | 30 | 等待推理槽的最长时间 |
| `BILIVISION_TRANSCRIPT_VIDEO_LOCK_TIMEOUT_SECONDS` | 30 | 同一视频并发请求的等待上限 |
| `BILIVISION_TRANSCRIPT_SUBTITLE_TTL_SECONDS` | 86400 | 有效字幕缓存时间 |
| `BILIVISION_TRANSCRIPT_SUBTITLE_NEGATIVE_TTL_SECONDS` | 3600 | “无字幕”负缓存时间 |
| `BILIVISION_TRANSCRIPT_SUBTITLE_ERROR_TTL_SECONDS` | 300 | 字幕 API 失败退避基数（指数退避，上限 1 h） |
| `BILIVISION_TRANSCRIPT_KEEP_FALLBACK_MODEL` | 0 | fallback 后是否保留 Whisper 模型（本机不可用） |

## 8. 验证安装

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\check_env.ps1

# OAuth 模式（默认）：端到端授权 + MCP 工具
$env:BILIVISION_OAUTH_PASSWORD = Get-Content secrets\oauth_password.txt -Raw
.\.venv\Scripts\python.exe tests\oauth_flow.py --base http://127.0.0.1:8765

# 静态模式（只用于本地回归）：
# start.ps1 -StaticToken，然后：
.\.venv\Scripts\python.exe tests\regression.py
```

回归覆盖认证、7 个工具、长短音频、URL/时长/频率限制、下载体积与重定向策略。
