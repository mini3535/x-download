<div align="center">
  <img src="docs/assets/x-download-banner.svg" alt="x-download" width="100%">

  <br>

  <a href="https://www.python.org/"><img src="https://img.shields.io/badge/Python-3.12%2B-3776AB?style=flat-square&logo=python&logoColor=white" alt="Python 3.12+"></a>
  <a href="https://fastapi.tiangolo.com/"><img src="https://img.shields.io/badge/FastAPI-ready-009688?style=flat-square&logo=fastapi&logoColor=white" alt="FastAPI"></a>
  <a href="https://github.com/JoeanAmier/TikTokDownloader"><img src="https://img.shields.io/badge/Douyin-DouK--Downloader-EE6C35?style=flat-square" alt="DouK-Downloader"></a>
  <a href="https://github.com/yt-dlp/yt-dlp"><img src="https://img.shields.io/badge/Powered%20by-yt--dlp-2B2B2B?style=flat-square" alt="yt-dlp"></a>
  <img src="https://img.shields.io/badge/Windows%20%7C%20Linux%20%7C%20macOS-supported-6E7681?style=flat-square" alt="Platforms">

  <h3>粘贴链接，解析作品信息，选择清晰度，一键预览或下载。</h3>
  <p>微信视频号 · 抖音 · 快手 · TikTok · YouTube · Bilibili · X · Instagram · 多平台直播</p>

  <p>
    <a href="deploy/macos/README.md"><b>Mac 安装包</b></a> ·
    <a href="deploy/linux/README.md"><b>Linux 邀请版</b></a> ·
    <a href="#-快速开始"><b>快速开始</b></a> ·
    <a href="#-cookie-配置"><b>Cookie 配置</b></a> ·
    <a href="#-api"><b>API</b></a> ·
    <a href="#-常见问题"><b>常见问题</b></a>
  </p>
</div>

> [!NOTE]
> **Mac 单机版**可使用 [DMG 安装包](deploy/macos/README.md)，无需预装 Python 或 Git。选择源码启动时，Mac 双击 [start.command](start.command)，Windows 双击 [start.bat](start.bat)，需要 Python 3.12+ 和 Git。单机版默认只监听本机，使用本机 Cookie，未内置账号认证。
>
> **多人使用**请按[下方三行命令](#server-install)安装 Linux 邀请版。少量用户可从 [1 核、1 GiB 内存](deploy/linux/README.md#resources)起步。受邀成员用 Mac、Windows 或手机浏览器打开站点即可，无需安装客户端。它由 systemd 管理，每位成员使用独立账号，服务只监听 `127.0.0.1:18113`，不读取单机版 Cookie。

<a id="server-install"></a>

## Linux 邀请版快速安装

推荐 Ubuntu Server 24.04。通过 SSH 登录服务器，确认 Git 可以读取本私有仓库。使用独立域名时，先把 A 记录指向服务器，允许公网访问 TCP 80 和 443。请勿放行 18113。

~~~bash
git clone https://github.com/mini3535/x-download.git
cd x-download
sudo bash install-server.sh
~~~

按提示输入域名。首次申请证书时填写联系邮箱并确认 Let's Encrypt 条款。直接回车可先仅在本机使用。安装器自动安装依赖并设置开机自启，有域名时配置 Nginx 和 HTTPS。无需 Docker、GitHub CLI 或另外下载 Release。

在浏览器验证 `https://你的域名/login` 后，运行 `sudo /opt/xd-invite/manage.sh invite alice` 签发邀请，把 `alice` 换成成员账号。完整链接只交给本人。

[已克隆仓库、环境检查和失败重试](deploy/linux/README.md#online) · [离线安装包](deploy/linux/README.md#offline) · [手动配置域名](deploy/linux/README.md#domain)

下方功能、Cookie 配置和 API 示例主要针对单机版。

## ✨ 功能亮点

| | 能力 | 说明 |
|:---:|---|---|
| 🎬 | 多平台解析 | 点播按平台适配；直播使用 Streamlink 插件并以 yt-dlp 兜底 |
| 👤 | 完整作品信息 | 作者头像、名称、账号 ID、UID、主页、简介、视频文案和互动数据 |
| 🎚️ | 清晰度按钮 | 同分辨率重复档位自动合并，保留综合质量更合适的版本 |
| 📦 | 文件大小 | 优先显示精确大小，也可根据码率和时长显示估算值 |
| 📊 | 实时下载进度 | 分轨下载时展示百分比、速度、剩余时间与音视频合并状态 |
| ▶️ | 本地预览 | 清晰度按钮会同步更新预览、下载地址和媒体直链 |
| 🖼️ | 图集支持 | 自动识别并展示抖音图集作品 |
| 🔐 | Cookie 支持 | 支持抖音、TikTok 及 X/Twitter Cookie，并兼容 yt-dlp Netscape Cookie 文件 |
| 🚀 | 一键启动 | 自动创建虚拟环境、安装依赖、准备 DouK 组件并打开页面 |

### 解析结果

- **微信视频号**：粘贴公开作品分享链接，无需登录或配置 Cookie。可预览、切换和下载实际可用的 MP4 版本。
- **抖音**：作者资料、视频文案、点赞、评论、收藏、分享、清晰度、帧率和文件大小。
- **快手**：内置移动分享页解析，支持作者、头像、文案、播放、点赞、评论、分享、清晰度与文件大小。
- **TikTok**：在上述信息基础上增加播放量；数据源可用时提供高清无水印等版本。
- **yt-dlp 平台**：展示解析器能够取得的视频、作者、统计和格式信息；纯视频轨会标记为“仅视频”。

```text
┌──────────────────────┐  ┌──────────────────────┐
│ 1440P · 60 FPS       │  │ 1080P · 30 FPS       │
│ 1440 × 2560 · 2.4 MB │  │ 1080 × 1920 · 1.9 MB │
└──────────────────────┘  └──────────────────────┘
```

## 🧭 解析流程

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

## 🚀 快速开始

**纯 Linux 多人部署**请使用[上方三行安装命令](#server-install)。以下步骤用于单机版。

### macOS 安装包

macOS 13 或更高版本可使用 DMG。点苹果菜单 →「关于本机」，Apple 芯片选 `arm64`，Intel 处理器选 `x86_64`。双击对应的 DMG，把 `x-download.app` 拖入「应用程序」，推出磁盘映像后从「应用程序」打开。菜单栏 X 可打开网页、配置 Cookie 或停止服务。

[安装、首次打开和本地构建说明](deploy/macos/README.md)包含签名提示和安装包来源。GitHub 的 Download ZIP 是源码压缩包。

### 从源码启动

已有本地项目可直接启动。新设备需要先让 Git 登录获准访问该私有仓库的 GitHub 账号，然后执行以下命令。

```bash
git clone https://github.com/mini3535/x-download.git
cd x-download
```

**macOS** 可在 Finder 中双击项目根目录的 `start.command`。首次启动会准备依赖，之后直接使用已有环境。终端窗口保持打开即可。已启动时再次双击会打开现有服务。可选 Cookie 可以稍后用 `./start.sh --reconfigure` 配置。

请使用服务打开的页面，默认是 http://127.0.0.1:18111/ 。直接打开 `web/index.html` 只能检测默认端口。自定义端口请使用终端显示的地址。

### 微信视频号作品

在「作品解析」中贴入 `https://weixin.qq.com/sph/…` 或微信官方预览长链，点「开始解析」。默认优先 H.264；设备支持时也可切换 H.265。预览、直链和下载会同步切换，不需要 ffmpeg。媒体地址可能过期，失效时请重新解析分享链接。

程序先读取微信公开预览信息。若没有可用视频，默认会将规范化的公开短链发送给第三方秋源图（`ynvan.com/api/parse`），不附带原链接的查询参数、登录信息或 Cookie。只接受符合腾讯域名和 MP4 文件头检查的媒体地址。第三方服务可能变化或暂时不可用，此时会保留可用的作品信息与微信官方预览入口。

仅使用微信预览时，先停止已有服务，再运行 `XDOWNLOAD_WECHAT_PUBLIC=0 ./start.command`（macOS），或在启动前设置同名环境变量。关闭后部分作品可能只显示信息。

### 源码环境要求

- Python **3.12+**
- Git
- 能够访问目标网站的网络
- FFmpeg 用于音视频合并。优先使用系统版本，未安装时尝试使用虚拟环境中 imageio-ffmpeg 提供的版本。

> [!IMPORTANT]
> **Windows 用户必须提前安装 Python 3.12 或更高版本才能运行本项目。** Windows 版当前提供的是 Python 源码启动方式，并不是免安装 `.exe`；`start.bat` 只负责配置环境、安装依赖和启动服务，不能代替 Python。安装 Python 时请勾选 **Add Python to PATH**，安装后可在 CMD 中执行 `python --version` 或 `py -3 --version` 检查。

<details>
<summary><b>Windows</b></summary>

> **运行前必须安装 [Python 3.12+](https://www.python.org/downloads/) 和 [Git](https://git-scm.com/download/win)。没有 Python 环境时，双击 `start.bat` 无法启动项目。**

双击 `start.bat`，或在终端执行：

```bat
start.bat
```

首次启动会进入中文配置向导，引导设置访问端口、访问范围、浏览器行为和平台 Cookie；配置完成后自动安装依赖并启动。以后再次双击会直接进入 **x-download Windows 管理菜单**，可启动服务、修改 Cookie、修改端口、切换访问模式或更新项目依赖。选「启动服务」会复用检查通过的本地环境，需要更新依赖时选「更新后启动」。

PowerShell 也可以使用：

```powershell
.\start.ps1
```

可选安装 ffmpeg：

```powershell
winget install Gyan.FFmpeg
```

</details>

<details>
<summary><b>macOS / Linux</b></summary>

在仓库根目录运行以下命令，默认仅监听本机。双击 macOS 版的 `start.command` 也可以直接启动。

```bash
./start.sh --quick-start --skip-cookie-prompt
```

Linux 如需使用 `xd` 交互管理菜单，请将仓库克隆到 `~/x-download`，然后运行 `./install.sh`。若使用其他路径，请设置 `XDOWNLOAD_INSTALL_DIR` 指向该目录。菜单可以安装或更新项目、管理端口、查看服务和日志。安装器只从本项目的 `origin/main` 快进更新，运行前请确认 Git 可以读取私有仓库。

仅在本机安装且暂不启动服务时，可在默认安装目录执行 `./install.sh --local --no-start`。这个安装器可能安装系统依赖并注册 `xd` 命令。普通本地开发使用 `./start.sh` 即可。

</details>

从源码首次启动会自动完成以下步骤。

1. 创建 `.venv`。
2. 安装项目依赖。
3. 克隆 `JoeanAmier/TikTokDownloader` 到 `vendor/TikTokDownloader`。
4. 引导配置 Cookie。
5. 启动服务并打开浏览器。

| 页面 | 地址 |
|---|---|
| 操作页面 | http://127.0.0.1:18111/ |
| API 文档 | http://127.0.0.1:18111/docs |
| 健康检查 | http://127.0.0.1:18111/api/health |
|公网IP模式| http://[公网IP]:18111|

### 启动参数

`--menu`、`--local`、`--public` 适用于 Linux 的 `install.sh`。其余启动选项可传给 `start.sh`。

| 参数 | 用途 |
|---|---|
| `--menu` | 打开 Linux 安装器交互菜单 |
| `--quick-start` | 环境已就绪时跳过重复安装 |
| `--skip-cookie-prompt` | 跳过交互配置 |
| `--reconfigure` | 重新填写 Cookie |
| `--public` | 公网监听并安装 systemd 常驻服务 |
| `--local` | 仅监听本机，非交互安装时默认使用 |
| `--skip-install` | 使用已有环境和 DouK 组件 |
| `--no-start` | 只安装和检查，不启动服务 |
| `--update-vendor` | 更新 DouK-Downloader |
| `--no-browser` | 启动后不自动打开浏览器 |

示例：

```bat
start.bat --reconfigure
```

可将 `config/app.example.yaml` 复制为 `config/app.yaml`，该文件仅保留在本机。监听地址可在 `config/app.yaml` 中修改，也可以设置 `XDOWNLOAD_HOST` 和 `XDOWNLOAD_PORT`。

## 🍪 Cookie 配置

Mac 安装包可从菜单栏 X 选择「打开数据目录」，下列路径相对于该目录。源码版的路径相对于项目根目录。

本地配置保存在 `config/cookies.yaml`；yt-dlp Cookie 可直接放到 `config/ytdlp_cookies.txt`。两者均已被 Git 忽略。

YouTube 和 X/Twitter 统一推荐使用 Chrome/Edge 插件 **[Cookie-Editor](https://chromewebstore.google.com/detail/cookie-editor/hlkenndednhfkekhgcdicdfddnkalmdm)** 导出当前网站的 Cookie：

| 平台 | Cookie-Editor 导出格式 | 在 x-download 中的用法 |
|---|---|---|
| YouTube | **Netscape** | 导出 `.txt`，保存为 `config/ytdlp_cookies.txt` |
| X / Twitter | **JSON** | 在 Windows 管理菜单或 Linux `xd` 菜单中整段粘贴 |

> [!CAUTION]
> Cookie 相当于账号登录凭证。不要使用 Cookie-Editor 的分享链接功能，不要把导出的内容发送给他人、粘贴到 Issue 或提交到 Git；只保存在自己的电脑或服务器中。

```yaml
douyin_cookie: "抖音网页请求中的完整 Cookie"
tiktok_cookie: "TikTok 网页请求中的完整 Cookie，可选"
ytdlp_cookies_file: "Netscape cookies.txt 的绝对路径，可选"
```

修改 Cookie 后请重启服务。

<details>
<summary><b>抖音 Cookie 获取方法</b></summary>

1. 登录 [抖音网页版](https://www.douyin.com/)。
2. 按 `F12`，进入 `Network`。
3. 刷新页面或打开任意作品。
4. 选择一个发往 `douyin.com` 的请求。
5. 从 `Request Headers` 复制完整的 `Cookie` 值。
6. 运行 `start.bat --reconfigure` 粘贴，或填写 `douyin_cookie`。

Cookie 过期或账号、网络环境变化后，需要重新复制。VPN 无法连接抖音时，请关闭 VPN 后再解析。

</details>

<details>
<summary><b>TikTok Cookie 获取方法</b></summary>

TikTok Cookie 对公开视频不是始终必填。需要登录内容时，可登录 [TikTok](https://www.tiktok.com/)，按照抖音相同的方法复制请求 Cookie，并写入 `tiktok_cookie`。

</details>

<details>
<summary><b>X / Twitter Cookie 获取方法</b></summary>

部分敏感内容、年龄或地区受限内容对未登录访客只返回 `TweetTombstone`，yt-dlp 会提示 `No video could be found in this tweet`。此时需要配置本人 X 账号的 Cookie：

1. 登录 [X 网页版](https://x.com/)，确认浏览器中可以正常播放目标视频。
2. 安装 [Cookie-Editor](https://chromewebstore.google.com/detail/cookie-editor/hlkenndednhfkekhgcdicdfddnkalmdm)，停留在 `x.com` 页面并打开插件。
3. 点击导出按钮，格式选择 **JSON**，复制或导出 `x.com` 的完整 Cookie JSON。
4. Linux 输入 `xd` 并选择“修改 Cookie”；Windows 双击 `start.bat`，在 管理菜单中选择“修改 Cookie”。
5. 在“X/Twitter Cookie”提示处直接粘贴完整多行 JSON，包括最外层的 `[` 和 `]`。
6. 程序会自动转换为 Netscape 格式，并与现有 YouTube Cookie 合并到 yt-dlp Cookie 文件中。

也可以粘贴来自 `x.com` 请求标头的单行 Cookie。关键登录字段通常包含 `auth_token` 和 `ct0`，但请始终复制完整 Cookie，不要逐项手工拼接。

> [!WARNING]
> X Cookie 等同于账号登录凭证。只应填写到本人设备或本人服务器，严禁发送到聊天、Issue、日志或提交到 Git；高频下载可能导致账号或 IP 受到限制。

</details>

<details>
<summary><b>YouTube Cookie 获取方法（官方推荐流程）</b></summary>

YouTube Cookie 主要用于年龄限制视频、私人播放列表和会员内容。普通公开视频不一定需要。

> [!WARNING]
> 使用账号 Cookie 高频下载可能导致账号受到临时或永久限制。仅在必要时使用，控制请求频率，建议使用备用账号。

YouTube 会轮换普通标签页中的账号 Cookie。请使用 [Cookie-Editor](https://chromewebstore.google.com/detail/cookie-editor/hlkenndednhfkekhgcdicdfddnkalmdm)，并按照 [yt-dlp 官方指南](https://github.com/yt-dlp/yt-dlp/wiki/Extractors#exporting-youtube-cookies)推荐的独立会话方式导出：

1. 安装 Chrome/Edge 插件 [Cookie-Editor](https://chromewebstore.google.com/detail/cookie-editor/hlkenndednhfkekhgcdicdfddnkalmdm)。
2. 在浏览器扩展管理页面允许 Cookie-Editor 在无痕模式中运行。
3. 新建无痕/隐私窗口，并且只保留一个标签页。
4. 在该标签页登录 YouTube。
5. 使用同一标签页访问 [youtube.com/robots.txt](https://www.youtube.com/robots.txt)。
6. 打开 Cookie-Editor，点击导出按钮，将格式明确选择为 **Netscape**；不要选择 JSON 或 Header String。
7. 直接导出 `.txt` 文件，并将其重命名、保存为项目中的 `config/ytdlp_cookies.txt`。
8. 立即关闭整个无痕窗口，不再使用该会话。
9. 重启 `start.bat`；健康检查应显示 `yt-dlp cookies 已配置`。

也可以把 Cookie 文件放到其他位置：

```yaml
ytdlp_cookies_file: "D:\\private\\youtube-cookies.txt"
```

Cookie 文件必须是 Mozilla/Netscape 格式，第一行为：

```text
# Netscape HTTP Cookie File
```

或：

```text
# HTTP Cookie File
```

Windows 建议使用 `CRLF` 换行；Linux/macOS 使用 `LF`。`HTTP Error 400` 通常意味着文件格式或换行符不正确，详见 [yt-dlp Cookie FAQ](https://github.com/yt-dlp/yt-dlp/wiki/FAQ#how-do-i-pass-cookies-to-yt-dlp)。

不要使用下面的命令导出上述无痕会话，它会读取普通浏览器配置中的所有网站 Cookie：

```bash
yt-dlp --cookies-from-browser chrome --cookies cookies.txt
```

当 YouTube 要求登录验证时，前端会返回：

```text
请配置 COOKIE，教程可查看 README.md 或 yt-dlp Wiki：https://github.com/yt-dlp/yt-dlp/wiki/Extractors#exporting-youtube-cookies
```

Cookie 不能代替 PO Token。部分 YouTube 客户端、格式或功能仍可能要求 PO Token，参见 [yt-dlp PO Token 指南](https://github.com/yt-dlp/yt-dlp/wiki/PO-Token-Guide)。

</details>

## 🔌 API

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
- 单机网页按需加载本地随附的 hls.js 或 mpegts.js。可切换清晰度和音轨；设备不支持时可打开流地址。直链有时效，过期请重新解析。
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

## 🗂️ 项目结构

```text
backend/
  cookies.py          Cookie 读写与 yt-dlp Cookie 文件定位
  douk_adapter.py     DouK-Downloader 适配层
  media_api.py        点播平台分流、数据映射、格式和 API
  wechat.py           微信视频号分享链接解析与视频校验
  live_api.py         通用直播解析 API（Streamlink + yt-dlp）
  paths.py            项目路径
  server.py           单机版 FastAPI 服务入口
  invited.py          Linux 邀请版服务入口
  invite_app.py       邀请版页面、登录和访问控制
  accounts.py         账号、会话和邀请管理
  sharing.py          按账号管理媒体访问权限
deploy/linux/         邀请版安装说明、systemd 单元、Nginx 模板和依赖锁文件
server_web/           邀请版登录页和主页面
config/
  app.example.yaml    本机配置模板
  app.yaml            可选的本机配置，不入库
  cookies.example.yaml
  cookies.yaml        私密 Cookie，不入库
  ytdlp_cookies.txt   Netscape Cookie，不入库
docs/assets/          README 横幅
scripts/bootstrap.py  安装、配置、更新和启动逻辑
vendor/               第三方 DouK-Downloader，不入库
web/index.html        前端页面
install-server.sh     Linux 邀请版安装与域名配置入口
install.sh            Linux 单机版安装与管理入口
start.bat             Windows 一键入口
start.ps1             PowerShell 入口
start.sh              macOS / Linux 入口
start.command         macOS 源码双击启动入口
deploy/macos/         独立应用和 DMG 构建、检查脚本
```

## 🧰 常见问题

<details>
<summary><b>YouTube 提示“确认你不是机器人”</b></summary>

按照上面的 YouTube Cookie 流程重新导出，保存到 `config/ytdlp_cookies.txt`，然后重启服务。

</details>

<details>
<summary><b>抖音解析失败或 Cookie 失效</b></summary>

确认浏览器能够访问抖音，关闭无法连接抖音的 VPN，然后运行 `start.bat --reconfigure` 填写最新 Cookie。

</details>

<details>
<summary><b>页面出现 CSS 404</b></summary>

`/css/modules/laydate/`、`/css/modules/layer/`、`/.well-known/appspecific/` 等请求通常来自浏览器扩展或开发者工具探测，不是 x-download 页面依赖。

</details>

<details>
<summary><b>Windows 出现 WinError 10054</b></summary>

通常是浏览器主动中断媒体或探测连接造成的连接重置。服务已过滤这种已知噪声；健康检查正常时不表示服务崩溃。

</details>

<details>
<summary><b>哔哩哔哩能显示信息，但视频不能播放或下载</b></summary>

哔哩哔哩的视频地址需要正确的 `Referer`，并且常以 DASH 形式分别提供视频轨和音频轨。x-download 会保留 yt-dlp 提取的安全请求头、转发 Range 请求，并在下载所选清晰度时自动调用 ffmpeg 合并音视频。处理期间网页右侧会显示实时下载与合并进度；请确认健康检查中的 ffmpeg 状态为可用。

</details>

<details>
<summary><b>高分辨率视频没有声音</b></summary>

部分网站把视频和音频分开提供。选择带有“下载自动合并音频”提示的清晰度后，x-download 会在下载时调用 yt-dlp 与 ffmpeg 合并；网页预览仍可能只播放视频轨。

</details>

<details>
<summary><b>页面仍然显示旧样式</b></summary>

重启 `start.bat`，然后在浏览器中按 `Ctrl+F5`。

</details>

## 🧪 验证安装

在 macOS 或 Linux 的仓库根目录运行以下命令。首次安装需要联网获取 Python 依赖和 DouK 组件。完整测试还需要安装邀请版的 Argon2 依赖，单机版日常启动无需这一步。测试使用临时目录和测试数据。

```bash
./start.sh --quick-start --skip-cookie-prompt --no-start
.venv/bin/python -m pip install -r requirements-test.txt
.venv/bin/python -m pip check
.venv/bin/python -m unittest discover -s tests -v
```

启动后可通过 `/api/health` 查看组件状态，在 `/docs` 中查看接口。公开平台的实际可用性取决于网络、开播状态和访问权限。

## 📦 部署

多人站点可从源码运行 `sudo bash install-server.sh`。服务器无法连接 PyPI 时，请使用[离线安装方式](deploy/linux/README.md#offline)。

仓库根目录的 `install.sh`、`deploy.sh`、`nginx/x-download.conf` 和 `systemd/x-download-api.service` 均用于单机版。单机版的 `--public` 选项只改变监听和部署方式，不会启用登录验证。请勿将单机版直接暴露到公网。

## ⚖️ 安全与使用边界

- 仅解析和下载你有权访问、保存和使用的内容。
- 遵守目标平台条款和适用法律。
- Cookie 文件等同于登录凭证，不要发送给他人、上传网盘、提交到 Git 或粘贴到公开 Issue。
- 不要使用主账号进行高频、自动化或批量下载。
- `config/cookies.yaml`、`config/ytdlp_cookies.txt`、`.venv/` 和 `vendor/` 不应提交。

DouK-Downloader 使用 [GPL-3.0](https://github.com/JoeanAmier/TikTokDownloader/blob/master/license)，yt-dlp 使用 [Unlicense](https://github.com/yt-dlp/yt-dlp/blob/master/LICENSE)。

## 来源与维护

本项目基于 Angasky 的 x-download 进行二次开发，现由 mini3535 独立维护。原有代码、图标和第三方组件的权利归各自权利人所有。此仓库仅供私有使用。
