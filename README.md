# x-download

粘贴作品或直播间链接，预览并选择清晰度、下载视频和图集、合并音视频或录制直播。

## 下载与安装

Mac 和 Windows 双击打开独立应用，无需安装 Python、Git 或 FFmpeg。Linux 部署后用浏览器访问。三个平台共用一套功能代码和版本号。

| 选择平台 | 直接下载 | 安装方式 |
| --- | --- | --- |
| **Mac** · macOS 13+，Apple 芯片和 Intel 通用 | [下载 DMG](https://github.com/mini3535/x-download/releases/latest/download/x-download-macos.dmg) | 打开 DMG，将应用拖到「应用程序」。[安装说明](deploy/macos/README.md) |
| **Windows** · Windows 10 / 11，x64 | [下载 EXE](https://github.com/mini3535/x-download/releases/latest/download/x-download-windows.exe) | 双击安装，从桌面或开始菜单打开。[安装说明](deploy/windows/README.md) |
| **Linux 服务器** · x86_64 / ARM64 | [下载离线包](https://github.com/mini3535/x-download/releases/latest/download/x-download-linux.tar.gz) | [一键安装、域名与升级](deploy/linux/README.md) |

私有仓库需先登录有权限的 GitHub 账号，未登录可能看到 404。Mac 应用未经 Apple 公证，Windows 安装包未做商业代码签名。请核对来源及[最新发布中的 SHA-256](https://github.com/mini3535/x-download/releases/latest)。

## 开始使用

1. 打开应用或登录已部署的站点，选择「作品解析」或「直播解析」。
2. 粘贴链接，点「开始解析」或「解析直播」。
3. 选择清晰度并下载，或录制直播后停止并保存文件。

三端一起发布。更新时，电脑上退出应用并安装新版，服务器由管理员[执行升级](deploy/linux/README.md#upgrade)。服务器仅处理支持平台的公开内容，按账号隔离任务并限制资源用量。个人配置保留在本机。

[使用指南与常见问题](docs/usage.md) · [从源码启动](docs/setup.md) · [开发与发布](docs/development.md#release)

请仅保存有权使用的内容。项目基于 Angasky 的 x-download 开发，由 mini3535 维护。
