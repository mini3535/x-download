# x-download

粘贴作品或直播间链接，预览并选择清晰度、下载视频和图集、合并音视频或录制直播。

## Linux 服务器网页版 · v0.6.1

推荐 Ubuntu Server 24.04 LTS，少量成员使用可从 **1 核、1 GiB 内存**起步。安装前请在 /var 留出 4 GiB。无需 Docker，支持已有域名和 HTTPS。

将独立子域名解析到服务器并开放 TCP 80、443。服务器的 Git 已有私有仓库读取权限时，执行以下命令，按提示输入域名。

~~~bash
git clone --depth 1 https://github.com/mini3535/x-download.git && cd x-download && sudo bash install-server.sh
~~~

没有配置 GitHub 访问权限的服务器也可以用[离线安装说明](deploy/linux/README.md#offline)。在电脑上登录 GitHub 下载并上传安装包，校验、解压后运行同一个安装脚本。

[下载 Linux 离线包](https://github.com/mini3535/x-download/releases/download/v0.6.1/x-download-linux.tar.gz) · [校验文件](https://github.com/mini3535/x-download/releases/download/v0.6.1/x-download-linux.tar.gz.sha256) · [安装与账号](deploy/linux/README.md) · [升级现有服务](deploy/linux/README.md#upgrade)

## 桌面应用 · v0.6.0

Mac 和 Windows 双击打开独立应用，无需安装 Python、Git 或 FFmpeg。

| 选择平台 | 直接下载 | 安装方式 |
| --- | --- | --- |
| **Mac** · macOS 13+，Apple 芯片和 Intel 通用 | [下载 DMG](https://github.com/mini3535/x-download/releases/latest/download/x-download-macos.dmg) | 打开 DMG，将应用拖到「应用程序」。[安装说明](deploy/macos/README.md) |
| **Windows** · Windows 10 / 11，x64 | [下载 EXE](https://github.com/mini3535/x-download/releases/latest/download/x-download-windows.exe) | 双击安装，从桌面或开始菜单打开。[安装说明](deploy/windows/README.md) |

私有仓库需先登录有权限的 GitHub 账号，未登录可能看到 404。Mac 应用未经 Apple 公证，Windows 安装包未做商业代码签名。请核对来源及[最新发布中的 SHA-256](https://github.com/mini3535/x-download/releases/latest)。

## 开始使用

1. 打开应用或登录已部署的站点，选择「作品解析」或「直播解析」。
2. 粘贴链接，点「开始解析」或「解析直播」。
3. 选择清晰度并下载，或录制直播后停止并保存文件。

网页版会优先选择可用的高清版本，实际清晰度取决于来源。服务器仅处理支持平台的公开内容，按账号隔离任务并限制资源用量。个人配置保留在本机。

[使用指南与常见问题](docs/usage.md) · [从源码启动](docs/setup.md) · [开发与发布](docs/development.md#release)

请仅保存有权使用的内容。项目基于 Angasky 的 x-download 开发，由 mini3535 维护。
