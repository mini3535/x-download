# x-download

粘贴作品或直播间链接，预览视频、选择清晰度、下载图集或录制直播。

## [下载 Mac 通用安装包 ↓](https://github.com/mini3535/x-download/releases/latest/download/x-download-macos.dmg)

适用于 **macOS 13 及以上**。Apple 芯片和 Intel 共用一个 DMG，已包含 Python、播放器和 FFmpeg。

1. 双击 `x-download-macos.dmg`，将 **x-download.app** 拖到 **应用程序**。
2. 推出磁盘映像，从「应用程序」打开 x-download，浏览器会自动打开操作页面。
3. 粘贴链接，选择「作品解析」或「直播解析」，点击「开始解析」。关掉网页后可从菜单栏 **X** 再次打开。

私有仓库需要先登录有访问权限的 GitHub 账号。应用尚未通过 Apple 公证，首次打开遇到提示请看 [Mac 安装与校验](deploy/macos/README.md)。

## 其他平台

| 平台 | 获取与启动 |
| --- | --- |
| Windows | [下载源码 ZIP](https://github.com/mini3535/x-download/archive/refs/tags/v0.5.0.zip)，解压后双击 `start.bat`。需要 Python 3.12+ 和 Git，详见 [启动说明](docs/setup.md)。 |
| Linux | [部署指南](deploy/linux/README.md) · [下载 Linux 安装包](https://github.com/mini3535/x-download/releases/latest/download/x-download-linux.tar.gz) · [本机运行](docs/setup.md) |

[使用指南](docs/usage.md) · [常见问题](docs/usage.md#faq) · [开发与 API](docs/development.md) · [最新发布与校验文件](https://github.com/mini3535/x-download/releases/latest)

仅保存你有权使用的内容。请妥善保管个人配置。项目基于 Angasky 的 x-download 开发，由 mini3535 维护。
