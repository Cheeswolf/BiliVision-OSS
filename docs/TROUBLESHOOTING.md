# 故障排查

## 认证

**401 Unauthorized（ChatGPT）**
- ChatGPT 连接器的认证方式必须选 **OAuth**；它不支持自定义 API key。
- 连接器首次调用应打开授权页；输入 `secrets\oauth_password.txt` 的密码。
- 检查 `/.well-known/oauth-protected-resource` 与 `/.well-known/oauth-authorization-server` 可访问，且 `issuer`/`resource` 等于外部 HTTPS URL（启动时 `-PublicUrl`）。
- token 过期后重新授权；服务重启会清空内存 token，需要在 ChatGPT 里重新连接。
- `/healthz` 永远返回 200，可用于区分"服务没起来"和"认证失败"。

**401 Unauthorized（本地脚本）**
- 本地回归使用 `-StaticToken` 模式时，从 `secrets\access_token.txt` 读取 token，使用 `Authorization: Bearer`。

**`Authentication is required`**
- 未配置 OAuth 密码或 static token 时服务拒绝启动（设计如此）。
- 本机临时调试可设 `BILIVISION_ALLOW_ANONYMOUS=1`，**不得**用于公网。

## 隧道与 Host

**`421 Invalid Host header`**
- FastMCP 的 DNS rebinding 保护只信任 localhost；公网域名必须显式加入白名单。
- 用隧道域名重启：`scripts\start.ps1 -AllowedHosts "<host>"`。
- 未使用 `--host-header=rewrite`，也不要为了绕过校验而关闭保护。

**隧道 URL 变了**
- 免费 ngrok 每次重启会换域名；更新 `-AllowedHosts` 后重启服务。
- 或使用 ngrok 静态域名，把域名写进启动参数。

**ngrok 未认证 / ERR_NGROK_4018**
- 运行 `scripts\set_ngrok_authtoken.ps1`，把 token 写入用户环境变量。
- 检查 `[Environment]::GetEnvironmentVariable('NGROK_AUTHTOKEN','User')` 是否为空。

## 媒体与 FFmpeg

**`ffmpeg` / `ffprobe` not found**
- 安装 FFmpeg 并把 `bin` 加入 PATH；重开终端。
- `scripts\check_env.ps1` 会显示实际路径。

**`unsupported host`**
- 只允许 `bilibili.com`、`www.bilibili.com`、`m.bilibili.com`、`b23.tv` 的 `https` 链接。
- 其他平台、http、IP、带用户名密码的 URL 一律拒绝（安全策略）。

**下载失败 / 403 / 412**
- 视频可能已删除、仅登录可见、地区限制或触发风控。
- 本项目不提供 cookie/登录绕过；换公开视频重试。
- 检查网络是否能访问 `api.bilibili.com` 与视频 CDN。

**文件超过限制**
- 默认单视频 300 MB、30 分钟；超过会被拒绝或删除。
- 可用 `BILIVISION_MAX_VIDEO_BYTES` / `BILIVISION_MAX_VIDEO_SECONDS` 调整。

## 转写

**转写为空**
- 视频可能没有语音（纯音乐/环境声），VAD 找不到语音段属正常。
- 确认 `artifacts\models\sensevoice\...\model.int8.onnx` 与 `artifacts\models\vad\silero_vad.onnx` 存在。

**长音频转写只有一段乱码 / 极慢**
- 旧版本无 VAD 会导致此问题；V1.0 对 >60 s 音频自动 VAD 分段。
- 确认 `BILIVISION_SHORT_AUDIO_SECONDS` 未被设得过大。

**短音频变慢**
- 长音频走 VAD；短音频（≤60 s）仍是单次直推。
- 首次调用包含模型加载时间，属正常。

**识别错误多**
- SenseVoice 为本地 CPU 模型，音乐、口音、多人重叠会降低准确率。
- 无人工 CER 基准；可用 `tests/asr_compare.py` 做同音频对比。

## 资源与频率

**`rate limit` / `download limit`**
- 默认 30 次调用/分钟、3 次新下载/10 分钟。
- 等待窗口结束或调整 `BILIVISION_MAX_*` 环境变量（重启生效）。

**端口被占用**
- `scripts\status.ps1` 查看是否已在运行；`scripts\stop.ps1` 先停止。
- 或改 `BILIVISION_PORT`。

**磁盘空间**
- `scripts\clean_cache.ps1 -Enforce` 按 LRU 清理到 2 GB。
- `-Purge` 清空视频/音频/转写缓存（模型保留）。
- 模型可在需要时用 `install_models.ps1` 重新下载。

## Windows/沙箱环境

**`Access is denied` 到 `%LOCALAPPDATA%` 或工作区外路径**
- 在受限沙箱（如 DSH/AppContainer）中，进程只能写会话工作区。
- 用普通终端运行安装/启动脚本；或把 `-ConfigPath`/缓存指到可写目录。
- 不要通过修改全局 ACL 绕过。

**PowerShell 禁止运行脚本**
- 使用 `powershell -ExecutionPolicy Bypass -File <script>`（仅当前进程生效）。
- 不要永久降低机器执行策略。

**服务启动后立即退出**
- 查看 `.runtime\server.err.log` 与 `.runtime\server.log`。
- 常见原因：token 未设置、依赖缺失、端口占用、包导入路径错误（需在仓库根目录运行）。

## 按需转写（V1.1）

**`status=partial`**
- 正常：单次请求最多新增 60 秒 ASR。用返回的 `next_start` 继续请求；`missing_ranges` 是尚未处理的部分。

**`TranscriptBusyError` / “queue is full” / “timed out waiting”**
- 已有转写占用推理槽，或同一视频正在处理。等待片刻后重试相同区间；重复请求会命中缓存。

**`faster-whisper unavailable: CPU lacks AVX2`**
- 本机 Celeron 无 AVX2，CTranslate2 无法加载 Whisper 模型。这是预期的安全降级，SenseVoice 主引擎不受影响；不要为此关闭其他限制。

**`status=error` 且 `error_class=TranscriptEngineError`**
- 查看 `error` 中的 primary/fallback 摘要与 `timings.failed_engine_seconds`；常见原因是模型文件缺失、ffmpeg 解码失败或音频长度不符。修复后重试会重新计算，不会写入错误缓存。

**缓存与容量**
- 缓存文件在 `artifacts/`，预算由 `BILIVISION_CACHE_LIMIT_BYTES` 控制；`cache_over_limit` 日志表示清理后仍超限（可能有文件在使用）。`scripts\clean_cache.ps1 -Purge` 可整体清理。
- 旧 schema 3/4 转写缓存不会被读取，可由清理脚本删除。

## OAuth 持久化（V1.1.1）

**服务重启后 ChatGPT 要求重新添加连接器 / `Client ID ... not found`**
- 先确认 `BILIVISION_OAUTH_STATE_DIR` 指向固定绝对路径，且服务账户可读写；日志中应有 `OAuth state directory ... clients=N`。
- 1.1.0 及更早版本的客户端只存在内存，升级到 1.1.1 后需要**重新授权一次**；之后 DCR 客户端会持久化，反复重启不需要再删除/重建连接器。
- 状态文件损坏时服务会把它重命名为 `oauth_state.json.corrupt-<时间戳>` 并以空状态启动（会记录 ERROR/WARNING 日志）；`signing.key` 损坏会轮换密钥，已有令牌失效但客户端注册保留。

**状态目录权限**
- 目录/文件保存访问令牌与刷新令牌，必须只允许服务账户、SYSTEM 与 Administrators 访问；不要放在共享目录或 Git 工作区。
- 备份该目录可保留 OAuth 会话；回滚到 1.1.0 不需要该目录（旧版会忽略它）。
