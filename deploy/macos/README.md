# 在 Mac 安装 x-download

## [直接下载 x-download-macos.dmg ↓](https://github.com/mini3535/x-download/releases/latest/download/x-download-macos.dmg)

**macOS 13 或更高版本**，Apple 芯片与 Intel 通用。无需选择芯片、安装 Python 或打开终端。

如果 GitHub 显示 404，请先用有权访问[私有仓库](https://github.com/mini3535/x-download)的账号登录，再点上方链接。也可以在[最新发布](https://github.com/mini3535/x-download/releases/latest)的附件中找到同名 DMG。

1. 打开下载的 DMG，将 **x-download.app** 拖到 **Applications（应用程序）**。
2. 推出磁盘映像，从「应用程序」打开 **x-download**。更新前请先结束录制和下载，在菜单栏 **X** 中退出旧应用。
3. 在自动打开的网页中粘贴链接，点击「开始解析」。以后可从菜单栏 **X → 打开 x-download** 返回页面。

### 首次打开遇到系统提示

应用使用本地临时签名，尚未取得 Apple Developer ID 签名和公证。若系统阻止打开，请先确认来源并核对文件。确认可信后，可在「系统设置 → 隐私与安全性」中为该应用选择「仍要打开」。如果文件损坏或校验失败，请停止安装并重新下载。

<details>
<summary>核对下载文件的 SHA-256</summary>

将 [校验文件](https://github.com/mini3535/x-download/releases/latest/download/x-download-macos.dmg.sha256) 和 DMG 放在同一个「下载」文件夹，保留原文件名。在终端运行下方命令，结果应以 `OK` 结束。

~~~bash
(cd ~/Downloads && shasum -a 256 -c x-download-macos.dmg.sha256)
~~~

</details>

<details>
<summary>数据目录、设置和端口问题</summary>

- 菜单栏 X →「打开数据目录」可访问 `~/Library/Application Support/x-download/`。配置保存在 config/，直播录制位于 download/live/，普通下载由浏览器保存。应用使用独立的配置目录，原有源码项目的设置会保留。
- 按需选择「配置 Cookie…」打开终端向导。仅在本机操作，空行保留原值。请勿分享配置文件或窗口截图。完成后可通过菜单重启服务。
- 服务只绑定 127.0.0.1。将 `config/app.yaml` 中的 open_browser 改为 false 可关闭自动打开网页。启动失败时查看数据目录中的 `x-download.log`。
- 重复打开应用时会打开已有页面。从不同位置启动第二个副本时，它会检查本机同一端口的 x-download 服务，按自动打开设置处理网页，然后自行退出。原来的菜单栏 X 继续管理服务和下载。
- 如果从 DMG 直接启动过，请先完成正在进行的下载和录制，再从菜单栏 X 退出 x-download，推出 DMG，最后从「应用程序」打开。若其他程序正在使用 18111，可在数据目录的 `config/app.yaml` 中把 port 改为一个空闲端口，然后选择「启动服务」。
- 更新前先完成下载和录制，再退出应用并替换「应用程序」中的旧版。移除应用会保留数据目录，删除数据前请自行备份录制文件。

</details>

[返回首页](../../README.md) · [使用指南](../../docs/usage.md) · [维护者构建说明](BUILD.md)
