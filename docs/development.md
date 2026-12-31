# 开发与 API

[安装与启动](setup.md) · [使用指南](usage.md) · [三端同步发布](#release) · [构建 Mac 安装包](../deploy/macos/BUILD.md) · [服务器部署](../deploy/linux/README.md)

本地服务默认地址为 http://127.0.0.1:18111/ ，交互式接口说明位于 `/docs`。服务器会验证账号和资源权限，并关闭公开的接口文档。两个入口共用 `web/index.html` 和媒体处理逻辑。

## 解析流程

```mermaid
flowchart LR
    A["浏览器 / API"] --> B["POST /api/parse"]
    B --> C{"识别平台"}
    C -->|微信视频号| W["微信公开作品数据及分享页"]
    W -->|校验视频| H
    C -->|桌面抖音| D["DouK-Downloader"]
    D -->|补充清晰度或失败回退| G["yt-dlp"]
    C -->|Linux 抖音视频| G
    C -->|抖音图文和公开素材| M["本站平台解析器"]
    M --> H
    C -->|YouTube、TikTok、X| G
    C -->|快手| F["快手内置解析器"]
    C -->|其他平台| G
    D --> H["统一结果结构"]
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
| `POST` | `/api/ytdlp` | 兼容接口，使用本站解析流程，不用于抖音 |
| `POST` | `/api/download` | 解析并下载默认视频 |
| `GET` | `/api/stream?url=...` | 代理预览媒体 |
| `GET` | `/api/stream?url=...&download=1` | 代理下载媒体 |
| `GET` | `/api/ytdlp-download?url=...&format_id=...&merge_audio=1` | 下载指定清晰度并合并音频 |
| `POST` | `/api/download-jobs` | 创建带实时进度的音视频合并任务 |
| `GET` | `/api/download-jobs/{job_id}` | 查询下载与合并进度 |
| `GET` | `/api/download-jobs/{job_id}/file` | 获取处理完成的文件 |
| `GET` | `/api/health` | 检查依赖、ffmpeg、DouK 与 Cookie |

### Linux 网页版解析边界

从 v0.8.7 起，仅在本站运行解析器。工作台向 `POST /api/parse` 提交 `url`，可带 `refresh: true` 跳过成功缓存。已移除外站确认、预览代理及外站下载任务。旧配置和请求中的旧参数均不能开启远程解析。`/api/health` 返回 `resolver_mode: local`、`wechat_mode: official`。

- 视频号只发送分享 ID 到微信官方预览，检查作品数据和分享页明确标注的媒体。官方限制访问时不探测视频。只允许腾讯视频域名，限制候选数量、响应体和等待时间，验证 MP4 编码、分辨率、时长及大小。图集只取作品内的图片条目。仅取得封面时返回 HTTP 422 和 `wechat_no_video`，文件检查失败返回 `wechat_media`。
- YouTube、TikTok 和 X 使用随包安装的 yt-dlp。YouTube 访问验证返回 `youtube_verification` 并停止。没有公开画质时可向 YouTube oEmbed 查询标题和作者，仍返回 HTTP 422 和 `youtube_no_formats`。X 读取原帖照片和视频，不解析贴文中的外部卡片。
- 媒体和画质仍按账号授权，失败结果不会生成下载权限。直连预览使用 `/api/stream`，分轨和分段下载使用本站任务队列。临时媒体链接可能带签名，请勿记录查询字符串。

### Linux 素材与转换

v0.8.8 的新增来源由 `backend/materials/catalog.py` 管理。元数据、媒体和目录页分别校验来源域名。素材解析器不执行页面脚本，使用短时匿名客户端，限制跳转次数和压缩前后的响应大小。素材结果中的 `formats` 是主视频版本，`assets` 是独立图片、实况片段、动图等，`entries` 是需要再次打开的目录项目。客户端只能让服务器读取本账号解析得到的地址。抖音 App 短链识别为直播间时，单条工作台按返回的房间链接调用直播接口。

转换功能仅在会员网页注册。先通过 `POST /api/studio` 创建任务。本机上传依次调用 `POST /api/studio/{id}/chunk?offset=字节数` 和 `POST /api/studio/{id}/start`。已授权的解析结果会直接排队。使用 `GET /api/studio/{id}` 查看状态，通过响应提供的相对路径下载，或用 `POST /api/studio/{id}/cancel` 取消和删除。`GET /api/studio/results` 只列本账号仍可下载的近期结果。FFmpeg 不接收远程 URL，公开清单由本站验证和读取分段。

安装 `requirements-test.txt` 后运行单元测试。另备 Chromium 和 Playwright 时可运行 `python -B tests/studio_browser.py`，以本地合成文件和模拟平台响应检查登录、上传、结果、目录与直播复制操作。

### 直播预览与录制

- 选择「直播管理」，粘贴直播间链接或 HLS（M3U8）、FLV 直链。Streamlink 优先，找不到流时再尝试 yt-dlp。可用平台取决于插件、开播状态、地区和平台访问条件。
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
| `scripts/` | 启动、配置、桌面进程管理和三端打包 |
| `deploy/` | macOS 和 Windows 安装包构建工具、Linux 服务安装器 |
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

浏览器回归测试使用本地模拟响应，不会向来源平台发送链接。工作台测试模拟剪贴板授权、拒绝和延迟返回，检查平台列表展开、页面草稿、不同屏宽下的画质选择、取消解析和批量任务。已有 Node.js 和 Playwright 时可运行下方命令。可将 `XD_CHROME` 设为 Chrome 可执行文件的路径，将 `XD_SCREENSHOTS` 设为已创建的截图目录。

~~~bash
node tests/download_ui.cjs
node tests/workbench_ui.cjs
node tests/site_youtube_ui.cjs
~~~

已有 Linux 安装使用的 `xd-invite.service` 和数据路径保持兼容。`install.sh` 的 `--public` 选项只更改监听和部署方式，不包含登录验证。要提供外部访问，请按照 [部署文档](../deploy/linux/README.md) 使用 `install-server.sh` 和 HTTPS。

<a id="release"></a>

## 三端同步发布

三个平台共用 `backend/__init__.py` 中的 `__version__`、媒体处理代码和 `web/index.html`。每次发布只改一次版本号，提交后运行上面的回归测试。已安装的应用和服务器由使用者选择更新时机。

如需先发布网页版，可单独构建 Linux 包。检查安装包、校验文件和版本号后，更新首页与 Linux 指南中的版本和下载地址。只包含 Linux 文件的发布使用独立版本链接，保留上一个三端发布的 Latest 标记，保证已有桌面下载地址可用。下次三端同步发布时一并更新这些链接。

Linux 一键入口 `get.sh` 在安装包之外，固定了版本和完整包的 SHA-256。发布前用相同源码和依赖构建候选包，把脚本中的 `version` 和 `digest` 更新为该版本及其 `x-download-linux.tar.gz.sha256` 中的值，提交后重新构建并比对。先发布带版本标签的安装包，核实匿名下载和校验通过后再让 `main` 指向新版入口。

1. 在满足 [Mac 构建要求](../deploy/macos/BUILD.md) 的电脑上准备 Python 3.12、pip 和已登录的 GitHub CLI。在仓库根目录执行 `git push origin HEAD:build/desktop`，触发 [Windows 构建](../.github/workflows/windows.yml)。工作流在临时 Windows 环境中安装、启动、保存样例文件、核对文件内容并卸载。
2. 运行 `gh run list --workflow windows.yml --commit "$(git rev-parse HEAD)"` 找到成功的运行编号。在下面的命令中替换 `RUN_ID`。每次使用新的输出目录。

~~~bash
gh run download RUN_ID --name windows-desktop --dir dist/windows
python3.12 -I -B scripts/build_release.py
~~~

3. 脚本校验 Windows 的提交和 SHA-256，从同一提交导出源码，构建 Linux 包和 Mac 通用 DMG。全部通过才会生成 `dist/release/`。缓存齐全时可加 `--offline`。只构建 Linux 包可用 `python3.12 -I -B deploy/linux/build_package.py`。
4. 核对安装包后给同一提交标记 `v` 加版本号。将 `dist/release/` 内三个安装包和三个校验文件一起上传到同一个 Release 草稿。保留现有文件名，以便首页的下载链接继续有效。回下载并核对六个文件，再发布为最新版本并快进更新 `main`。

~~~bash
(cd dist/release && shasum -a 256 -c *.sha256)
~~~
