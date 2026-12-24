# BiliVision 启动指南

这两个入口适合个人自托管。选一个使用即可。已有服务占用 8765 时，请先用原来的方式停止它。两个入口都不会自动创建公网隧道。

## Windows 桌面版

1. 解压完整仓库到可写目录，安装 Python 3.14 x64（包含 Tk），确保命令行能找到 ffmpeg 和 ffprobe。
2. 双击根目录的 `BiliVision.cmd`。首次启动会创建虚拟环境、安装依赖并下载模型。SenseVoice 压缩包约 1 GB，请为解压和缓存留出额外空间。运行期间保留控制台窗口。
3. 看到“本机服务在线”后，复制窗口中的地址，在同机客户端选择 OAuth。点“打开密码目录”，在本机查看 `oauth_password.txt`，仅在自己的授权页输入密码。
4. 连接后让客户端调用 `ping` 和 `visual_probe`，确认能描述测试图形。

远程客户端需要[配置 HTTPS 入口](INSTALL.md)。点击“停止”，输入你控制的域名（例如 `mcp.example.com`，不带协议、路径或端口），再点“启动”。窗口只检测本地服务。关闭窗口会停止服务，下次启动默认恢复本机模式。

如果安装中断，重新双击即可。更新依赖或丢失模型后，删除 `.venv/bilivision.ready` 标记再启动。如果旧版创建了不兼容的 .venv，请先停止服务，将它重命名为 .venv-backup，安装 Python 3.14 x64 后再双击启动。端口冲突时窗口不会停止其他程序。

## Docker Compose

在已安装 Docker 和 Compose v2 的 Linux 主机上，进入仓库根目录。建议先用 x86-64 测试。镜像使用 Linux 通用依赖，首次启动从 GitHub 下载模型。

```sh
docker compose up -d --build
docker compose logs --tail 30
docker compose ps
curl -fsS http://127.0.0.1:8765/healthz
```

等待健康检查通过。在私密终端读取首次生成的密码，避免录屏、分享终端输出或上传日志。

```sh
docker compose exec bilivision cat /app/secrets/oauth_password.txt
```

宿主机默认仅在回环地址发布端口。本机客户端连接 `http://127.0.0.1:8765/mcp`。容器内服务监听所有接口，不要将不受信任的容器加入同一网络。

要从 ChatGPT 等远程客户端访问，请在宿主机设置 HTTPS 反向代理，保留原始 Host，并把整个域名的请求转发到本机 8765 端口，包括 OAuth 路径。将下方域名替换为自己的域名。

```sh
export BILIVISION_DOMAIN=mcp.example.com
docker compose up -d
```

客户端地址为 `https://mcp.example.com/mcp`，认证方式选 OAuth。可将域名配置保存到仓库根目录的本地 `.env` 文件中，确保下次运行 Compose 时配置一致。域名变化后可能需要重新授权。

`docker compose down` 停止服务并保留命名卷。media 卷保存模型和缓存，credentials 卷保存密码和 OAuth 状态。妥善保护卷及备份，勿将其上传至仓库。主机仍需保持运行。

## English quick reference

On Windows install Python 3.14 x64 with Tk and put FFmpeg and ffprobe on PATH. Double-click `BiliVision.cmd` in the extracted repository. Keep the console open. The desktop panel starts locally and stops its own process on close. To use an existing HTTPS proxy, stop the service, enter its hostname and start again.

For Docker Compose v2, use the commands above. Wait for model setup and a healthy service before reading the password in a private terminal. Use OAuth. The host port binds to loopback. For remote use, configure a separate HTTPS proxy for all paths, preserve Host and set BILIVISION_DOMAIN to the hostname. Keep the credentials volume private. Neither launcher provisions a tunnel.
