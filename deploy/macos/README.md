# 在 Mac 安装 x-download

[下载 Mac 通用安装包](https://github.com/mini3535/x-download/releases/latest/download/x-download-macos.dmg) · [下载 SHA-256](https://github.com/mini3535/x-download/releases/latest/download/x-download-macos.dmg.sha256)

适用于 **macOS 13 或更高版本**，Apple 芯片和 Intel 通用。请先登录有权限的 GitHub 账号，私有仓库未登录时可能显示 404。也可以在[最新发布](https://github.com/mini3535/x-download/releases/latest)中找到同名 DMG。

1. 双击 `x-download-macos.dmg`，将 **x-download.app** 拖入 **Applications（应用程序）**。
2. 推出磁盘映像，从「应用程序」打开 **x-download**。应用会显示独立窗口和程序坞图标，无需安装 Python 或开启终端。
3. 在窗口里粘贴链接，点击「开始解析」。下载时在系统保存框选择目录和文件名。保存完成后可选择「在访达中显示」。

关闭窗口时应用仍在运行，点程序坞图标、按 ⌘1 或从菜单栏 **X → 打开 x-download** 返回。⌘R 重新载入窗口，⌘Q 退出应用并关闭本机服务。主动点击外部链接时才会调用浏览器。

## 首次打开遇到系统提示

应用使用本地临时签名，尚未取得 Apple Developer ID 签名和公证。若系统阻止打开，请先确认来源并核对校验值。确认可信后，可在「系统设置 → 隐私与安全性」中为该应用选择「仍要打开」。如提示文件损坏或校验失败，请停止安装并重新下载。

<details>
<summary>核对安装包</summary>

将 DMG 和同名的 `.sha256` 文件放在「下载」文件夹，保留原文件名。在终端执行以下命令，结果应以 `OK` 结束。

~~~bash
(cd ~/Downloads && shasum -a 256 -c x-download-macos.dmg.sha256)
~~~

</details>

## 更新和数据

- 更新时先完成下载、停止录制并保存文件，再通过菜单栏 **X → 退出 x-download** 退出旧应用。按首次安装步骤替换「应用程序」中的同名应用。请从「应用程序」启动，以免持续占用 DMG。
- 「打开数据目录」会打开 `~/Library/Application Support/x-download/`。配置保存在 `config/`，临时录制位于 `download/live/`，日志位于 `x-download.log`。旧版 Mac 应用的数据目录继续使用。源码目录中的配置独立保留。
- 应用仅监听本机，旧的 `open_browser` 设置不会让桌面应用自动打开网页。端口被占用时请先退出旧版服务，或在 `config/app.yaml` 中将 `port` 改为空闲端口，再选择菜单栏 **X → 启动服务**。
- 卸载时退出并移除应用，个人设置与另存的文件会保留。

[返回首页](../../README.md) · [使用指南](../../docs/usage.md) · [构建说明](BUILD.md)
