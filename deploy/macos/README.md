# 在 Mac 安装 x-download

适用于 macOS 13 及以上版本。安装包自带 Python、解析组件、本地播放器、FFmpeg 和 FFprobe。安装和打开页面无需预装开发工具。访问平台内容仍需要网络和相应权限。

## 选择安装包

在苹果菜单 →「关于本机」查看芯片或处理器。使用维护者提供的 DMG 及同名的 .sha256 文件。若维护者已上传，也可以登录获授权的 GitHub 账号，在[私有仓库的 Releases](https://github.com/mini3535/x-download/releases) 中展开 Assets 下载。仅有 Source code 时，可请维护者提供安装包，或按下文自行构建。

| 关于本机 | 对应文件 |
| --- | --- |
| Apple M 系列芯片 | x-download-macos-arm64.dmg |
| Intel 处理器 | x-download-macos-x86_64.dmg |

1. 核对来源。将 DMG 和它的校验文件放入「下载」文件夹，在终端从下方选择对应的一条命令。结果应以 OK 结束。
2. 双击 DMG，把 x-download.app 拖到 Applications（应用程序），推出磁盘映像，再从「应用程序」打开 x-download。
3. 首次打开时请留意系统提示。当前构建采用本地临时签名，未经 Apple 开发者签名及公证。若 macOS 阻止打开，确认下载来源和校验值可信后，可在「系统设置 → 隐私与安全性」中为这个应用选择「仍要打开」。若提示文件损坏或校验失败，请停止安装并重新获取文件。
4. 查看屏幕右上方的 X 菜单。默认浏览器自动打开 [本机页面](http://127.0.0.1:18111/)。关闭网页后可通过「打开 x-download」再次访问。使用「停止服务」和「启动服务」可重启后台服务。退出应用会同时停止它启动的服务。

~~~bash
(cd ~/Downloads && shasum -a 256 -c x-download-macos-arm64.dmg.sha256)
(cd ~/Downloads && shasum -a 256 -c x-download-macos-x86_64.dmg.sha256)
~~~

## 数据和设置

- 菜单栏 X →「打开数据目录」可访问 ~/Library/Application Support/x-download/。配置保存在 config/，直播录制位于 download/live/，普通下载由浏览器保存。首次安装独立使用新配置，保留原有源码版的配置。
- 按需选择「配置 Cookie…」打开终端向导。仅在本机操作，空行保留原值。请勿分享配置文件或窗口截图。完成后可通过菜单重启服务。
- 服务只绑定 127.0.0.1。将 config/app.yaml 中的 open_browser 改为 false 可关闭自动打开网页。启动失败时查看数据目录中的 x-download.log。
- 重复打开应用时会打开已有页面。从不同位置启动第二个副本时，它会检查本机同一端口的 x-download 服务，按自动打开设置处理网页，然后自行退出。原来的菜单栏 X 继续管理服务和下载。
- 如果从 DMG 直接启动过，请先完成正在进行的下载和录制，再从菜单栏 X 退出 x-download，推出 DMG，最后从「应用程序」打开。若其他程序正在使用 18111，可在数据目录的 config/app.yaml 中把 port 改为一个空闲端口，然后选择「启动服务」。
- 更新前先完成下载和录制，再退出应用并替换「应用程序」中的旧版。移除应用会保留数据目录，删除数据前请自行备份录制文件。

## 为维护者构建 DMG

在已安装 Apple Command Line Tools 的 macOS 上从仓库根目录运行。构建脚本仅使用 Python 标准库，系统 Python 3.9 或更新版本即可。构建机必须能运行对应架构的 Python。Apple 芯片机器构建 Intel 版需要 Rosetta 和支持 Intel 的 SDK。

~~~bash
python3 deploy/macos/build_app.py --arch arm64
python3 deploy/macos/build_app.py --arch x86_64
~~~

默认产物和 SHA-256 校验文件放在 dist/。首次构建需能访问 GitHub、PyPI 和 ffmpeg.org。构建器校验 Python 3.12.16、固定版本 DouK 源码和 FFmpeg 9.1 源码，按 requirements-app.txt 中的版本与哈希下载 wheel，然后仅从本地缓存安装依赖。缓存保存在 dist/macos-build/ 下各架构的子目录。缓存齐全后可以在构建命令末尾加 --offline 重新构建。使用 --work-dir 自定义缓存时，请为不同芯片使用独立目录。

构建仅复制应用清单中的文件和经过校验的上游内容。DouK 的 Volume 路径在打包副本中改到用户数据目录。精简版 FFmpeg 用于本地文件处理，禁用了网络协议，源码、构建参数和许可证位于应用内部的 Contents/Resources/licenses/FFmpeg/。其他许可说明见 Contents/Resources/THIRD_PARTY_NOTICES.txt。

构建过程中会检查应用签名，在临时数据目录初始化 DouK、yt-dlp 和 Streamlink，执行本地合并与解码，并启动和关闭服务。构建器还会校验磁盘映像。可以在挂载后额外测试只读映像，将以下命令中的 arm64 换成实际架构。

~~~bash
hdiutil attach -readonly -nobrowse dist/x-download-macos-arm64.dmg
python3 deploy/macos/smoke.py "/Volumes/x-download arm64/x-download.app" --arch arm64
hdiutil detach "/Volumes/x-download arm64"
~~~

测试使用本地样例和空配置，不需要登录第三方平台。若要对外分发，请另行完成 Developer ID 签名、公证、许可证核查和目标设备验收。
