# 第三方组件与许可证声明

BiliVision 自身代码由本项目维护。以下组件/模型由第三方提供，**不随仓库分发**（模型与二进制在安装时下载）。发布或再分发前请以各组件的上游许可证为准。

## 复用的开源项目

| 项目 | 用途 | 许可证 | 上游 |
|---|---|---|---|
| BiliNote | 下载/抽帧/字幕及转写流程参考；相关源码保留上游来源声明 | MIT | https://github.com/JefferyHcool/BiliNote |
| MCP Python SDK | MCP 服务端/客户端 | MIT | https://github.com/modelcontextprotocol/python-sdk |
| yt-dlp | B 站媒体下载 | Unlicense | https://github.com/yt-dlp/yt-dlp |
| faster-whisper | Whisper 推理（fallback） | MIT | https://github.com/SYSTRAN/faster-whisper |
| CTranslate2 | faster-whisper 后端 | MIT | https://github.com/OpenNMT/CTranslate2 |
| sherpa-onnx | SenseVoice / Silero VAD 推理 | Apache-2.0 | https://github.com/k2-fsa/sherpa-onnx |
| PyAV | 音频解码（faster-whisper 依赖） | BSD-3-Clause | https://github.com/PyAV-Org/PyAV |
| Pillow | 图像处理 | HPND | https://github.com/python-pillow/Pillow |
| uvicorn | ASGI 服务器 | BSD-3-Clause | https://github.com/encode/uvicorn |
| Starlette | ASGI 框架 | BSD-3-Clause | https://github.com/encode/starlette |
| pydantic | 数据校验 | MIT | https://github.com/pydantic/pydantic |
| NumPy | 数值处理 | BSD-3-Clause | https://github.com/numpy/numpy |

## 模型与运行时资源

| 资源 | 用途 | 许可/来源 | 说明 |
|---|---|---|---|
| SenseVoiceSmall（int8, sherpa-onnx 格式） | 主 ASR | 见 FunAudioLLM/SenseVoice 上游模型卡 | 安装时从 sherpa-onnx 发布页下载；仓库不包含模型 |
| Silero VAD（silero_vad.onnx） | 长音频语音分段 | MIT（Silero Team，见上游） | 安装时下载 |
| faster-whisper small（CTranslate2） | 备用 ASR | Whisper 模型 MIT（OpenAI）；权重见 Systran 仓库 | 可选安装 |
| FFmpeg / ffprobe | 抽帧、音频转码 | LGPL-2.1+ 或 GPL（取决于构建） | 由用户自行安装，不随仓库分发；Gyan.dev full build 通常为 GPL |
| ngrok agent | 临时 HTTPS 隧道 | 专有软件（免费计划） | 仅实验使用，不随仓库分发 |

## 字体与图标

- 时间戳标签使用系统字体（Windows `arial.ttf`/`arialbd.ttf`）或 Pillow 内置字体；不随仓库分发字体文件。
- 仓库不含第三方图标资源。

## 合规说明

1. 仅访问公开可获取的 B 站视频；不绕过登录、付费、DRM 或地区限制。
2. 不调用付费第三方模型 API；ASR 全部在本地 CPU 推理。
3. 下载内容仅用于本地实验与个人使用，请遵守 B 站服务条款与版权要求。
4. 模型文件下载后受其上游许可证约束；再分发前请核对对应模型卡。
5. 若需将本项目用于商业场景，请逐一复核上述组件的许可证（尤其是 FFmpeg 构建与模型权重）。

## BiliNote 版权声明

Copyright (c) 2024 Jeffery Huang. 上游 MIT 许可全文见 [BiliNote-MIT.txt](licenses/BiliNote-MIT.txt)。参考或改编位置包括 `bili_vision/video_source.py`、`video_frames.py`、`transcript_source.py`。本项目不声称拥有第三方代码、模型或标识的版权；上游历史参考提交尚未锁定。

## OAuth 持久化参考

`bili_vision/oauth_store.py` 参考了 [ha-mcp #1265](https://github.com/homeassistant-ai/ha-mcp/pull/1265) 的 DCR 持久化思路。ha-mcp 采用 MIT，Copyright (c) 2024 Julien。许可全文见 [ha-mcp-MIT.txt](licenses/ha-mcp-MIT.txt)。
