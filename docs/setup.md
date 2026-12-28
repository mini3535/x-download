# 从源码启动 x-download

[返回首页](../README.md) · [安装 Mac 应用](../deploy/macos/README.md) · [安装 Windows 应用](../deploy/windows/README.md) · [部署 Linux 服务器](../deploy/linux/README.md)

本页供开发和调试使用。Mac 和 Windows 日常使用请直接[下载安装包](../README.md)。以下源码启动脚本会打开本地网页。

需要 [Python 3.12 或更高版本](https://www.python.org/downloads/) 和 [Git](https://git-scm.com/downloads)。Windows 安装 Python 时请勾选 **Add Python to PATH**。首次启动需要联网安装依赖和准备 DouK 组件。音视频合并优先使用系统 FFmpeg，未安装时会尝试使用 imageio-ffmpeg。

## 获取项目

使用 Git 获取完整项目。

~~~bash
git clone https://github.com/mini3535/x-download.git
cd x-download
~~~

## 启动

| 系统 | 在项目根目录操作 |
| --- | --- |
| Windows | 双击 `start.bat`，或在 PowerShell 运行 `.\start.ps1`。首次按向导完成配置，之后可从管理菜单启动或更新依赖。 |
| macOS | 在 Finder 中双击 `start.command`。 |
| Linux | 运行 `./start.sh`。若解压后没有执行权限，运行 `bash start.sh`。 |

保留终端窗口，使用启动后打开的页面。默认地址为 http://127.0.0.1:18111/ ，自定义端口请以终端显示为准。首次启动会在项目目录准备 `.venv/` 和 `vendor/TikTokDownloader/`。配置文件和已下载的内容留在本机。

默认只监听本机。源码启动的本地服务没有登录验证，请勿直接开放到公网。服务器请按照 [Linux 部署说明](../deploy/linux/README.md) 配置登录和 HTTPS。

<details>
<summary>Linux 管理菜单</summary>

Linux 如需使用 `xd` 交互管理菜单，请将仓库克隆到 `~/x-download`，然后运行 `./install.sh`。若使用其他路径，请设置 `XDOWNLOAD_INSTALL_DIR` 指向该目录。菜单可以安装或更新项目、管理端口、查看服务和日志。安装器只从本项目的 `origin/main` 快进更新。服务器网页版请使用 [快速开始](../README.md#快速开始) 中的命令。

仅在本机安装且暂不启动服务时，可在默认安装目录执行 `./install.sh --local --no-start`。这个安装器可能安装系统依赖并注册 `xd` 命令。普通本地开发使用 `./start.sh` 即可。

</details>

## 启动参数

`--menu`、`--local`、`--public` 适用于 Linux 的 `install.sh`。其余启动选项可传给 `start.sh`。

| 参数 | 用途 |
|---|---|
| `--menu` | 打开 Linux 安装器交互菜单 |
| `--quick-start` | 环境已就绪时跳过重复安装 |
| `--skip-cookie-prompt` | 跳过交互配置 |
| `--reconfigure` | 重新填写 Cookie |
| `--public` | 更改监听范围并安装 systemd 服务，不提供身份验证，请勿直接对公网开放 |
| `--local` | 仅监听本机，非交互安装时默认使用 |
| `--skip-install` | 使用已有环境和 DouK 组件 |
| `--no-start` | 只安装和检查，不启动服务 |
| `--update-vendor` | 更新 DouK-Downloader |
| `--no-browser` | 启动后不自动打开浏览器 |

需要重新配置时，在 Windows 运行 `start.bat --reconfigure`，macOS 和 Linux 运行 `./start.sh --reconfigure`。

可将 `config/app.example.yaml` 复制为 `config/app.yaml`，该文件仅保留在本机。监听地址可在 `config/app.yaml` 中修改，也可以设置 `XDOWNLOAD_HOST` 和 `XDOWNLOAD_PORT`。

[下一步 · 解析和录制](usage.md)
