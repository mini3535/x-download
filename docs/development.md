# 开发与 API

[安装与启动](setup.md) · [使用指南](usage.md) · [构建 Mac 安装包](../deploy/macos/BUILD.md) · [服务器部署](../deploy/linux/README.md)

本地服务默认地址为 http://127.0.0.1:18111/ ，交互式接口说明位于 `/docs`。服务器会验证账号和资源权限，并关闭公开的接口文档。两个入口共用 `web/index.html` 和媒体处理逻辑。

## 解析流程

```mermaid
flowchart LR
    A["浏览器 / API"] --> B["POST /api/parse"]
    B --> C{"识别平台"}
    C -->|微信视频号| W["微信公开预览，必要时由秋源图补充"]
    W -->|校验视频| H
    C -->|抖音| D["DouK-Downloader"]
    D -->|失败兜底| G["yt-dlp"]
    C -->|TikTok| E["tikwm"]
    E -->|失败兜底| G
    C -->|快手| F["快手内置解析器"]
    C -->|其他平台| G
    D --> H["统一结果结构"]
    E --> H
    F --> H
    G --> H
    H --> I["预览 / 清晰度 / 下载"]
```

## 本机 API

```http
POST /api/parse
Content-Type: application/json

{
  "url": "https://www.douyin.com/video/..."
}
```

| 方法 | 路径 | 说明 |
|---|---|---|
| `POST` | `/api/parse` | 自动识别平台，推荐使用 |
| `POST` | `/api/live/parse` | 解析直播间，优先使用 Streamlink 插件，失败时回退 yt-dlp |
| `GET` | `/api/live/manifest?url=...` | HLS 播放清单代理（用于网页预览） |
| `GET` / `HEAD` | `/api/live/media?url=...` | 直播媒体分片代理（支持 Range） |
| `POST` | `/api/live/recordings` | 开始录制 Streamlink 可识别的直播流 |
| `GET` | `/api/live/recordings/{job_id}` | 查询直播录制状态和文件大小 |
| `POST` | `/api/live/recordings/{job_id}/stop` | 停止直播录制 |
| `GET` | `/api/live/recordings/{job_id}/file` | 下载已停止的直播录制文件 |
| `POST` | `/api/info` | 与 `/api/parse` 相同，兼容旧调用 |
| `POST` | `/api/tkinfo` | TikTok 兼容接口 |
| `POST` | `/api/ytdlp` | 强制使用 yt-dlp，不用于抖音 |
| `POST` | `/api/download` | 解析并下载默认视频 |
| `GET` | `/api/stream?url=...` | 代理预览媒体 |
| `GET` | `/api/stream?url=...&download=1` | 代理下载媒体 |
| `GET` | `/api/ytdlp-download?url=...&format_id=...&merge_audio=1` | 下载指定清晰度并合并音频 |
| `POST` | `/api/download-jobs` | 创建带实时进度的音视频合并任务 |
| `GET` | `/api/download-jobs/{job_id}` | 查询下载与合并进度 |
| `GET` | `/api/download-jobs/{job_id}/file` | 获取处理完成的文件 |
| `GET` | `/api/health` | 检查依赖、ffmpeg、DouK 与 Cookie |

### 直播预览与录制

- 选择「直播解析」，粘贴直播间链接或 HLS（M3U8）、FLV 直链。Streamlink 优先，找不到流时再尝试 yt-dlp。可用平台取决于插件、开播状态、地区和平台访问条件。
- 网页按需加载本地随附的 hls.js 或 mpegts.js。可切换清晰度和音轨；设备不支持时可打开流地址。直链有时效，过期请重新解析。
- 录制需要 Streamlink 可读取的流，最多同时两路。已识别为点播或结束的清单不能录制。录制期间保持服务运行，浏览器只保存任务编号，刷新后会恢复录制卡片。服务重启后不恢复任务。
- 点「停止录制」后下载文件。临时文件位于 `download/live/`，完整下载后自动清理；分段请求会保留文件。未下载的已结束任务超过 12 小时后，在后续创建或查询任务时清理。

<details>
<summary><b>常用响应字段</b></summary>

```text
title / desc / thumbnail / duration
uploader / unique_id / uid / avatar / author_signature / profile_url
play_count / digg_count / comment_count / collect_count / share_count
url / images / formats / platform / source
```

</details>

## 代码结构

| 目录 | 内容 |
| --- | --- |
| `web/` | 共用主页、品牌图标和浏览器播放器 |
| `backend/` | 作品解析、下载、直播、录制、账号管理及登录模板 |
| `scripts/` | 启动、配置和 Mac 应用进程管理 |
| `deploy/` | macOS 构建工具与 Linux 服务安装器 |
| `tests/` | 自动化回归测试 |

## 运行测试

在 macOS 或 Linux 的仓库根目录运行下方命令。需要 Python 3.12+、Git 和网络。测试使用临时目录与测试账号。

```bash
./start.sh --quick-start --skip-cookie-prompt --no-start
.venv/bin/python -m pip install -r requirements-test.txt
.venv/bin/python -m pip check
.venv/bin/python -m unittest discover -s tests -v
```

启动后可通过 `/api/health` 查看组件状态，在 `/docs` 中查看接口。公开平台的实际可用性取决于网络、开播状态和访问权限。

已有 Linux 安装使用的 `xd-invite.service` 和数据路径保持兼容。`install.sh` 的 `--public` 选项只更改监听和部署方式，不包含登录验证。要提供外部访问，请按照 [部署文档](../deploy/linux/README.md) 使用 `install-server.sh` 和 HTTPS。
