# 构建 macOS 通用安装包

构建机需要 Apple 芯片、Rosetta、支持两个目标架构的 Apple Command Line Tools 和 Python 3.9 或更高版本。首次构建需要连接 GitHub、PyPI 和 ffmpeg.org。请从仓库根目录运行。

~~~bash
python3 deploy/macos/build_app.py
~~~

产物为 `dist/x-download-macos.dmg` 和同名的 `.sha256` 校验文件。缓存位于 `dist/macos-build/`，可用 `--work-dir` 更改。共享源码存放在 `downloads/`，各架构的 Python 压缩包和依赖分别放在 `arm64/` 与 `x86_64/`。缓存齐全后可加 `--offline`。版本号由 `backend/__init__.py` 统一提供，`--version` 只接受相同版本。正式发布请使用[三端同步流程](../../docs/development.md#release)。

启动器、FFmpeg 和 FFprobe 使用 `lipo` 合并为 Universal 2 可执行文件。启动器按自身架构选择内置的 Python 3.12.16，两个 Python 环境分别安装锁定并校验过的扩展，共用同一份业务代码、网页和播放器。构建前后请保留 `requirements-app.txt` 与上游源码校验记录。

构建仅复制应用清单中的文件和经过校验的上游内容。DouK 的 Volume 路径在打包副本中改到用户数据目录。精简版 FFmpeg 用于本地文件处理，禁用了网络协议，源码、构建参数和许可证位于应用内部的 Contents/Resources/licenses/FFmpeg/。其他许可说明见 Contents/Resources/THIRD_PARTY_NOTICES.txt。

构建过程中会检查应用签名，在临时数据目录初始化 DouK、yt-dlp 和 Streamlink，执行本地合并与解码，并启动和关闭服务。构建器还会校验磁盘映像。还可在挂载后分别验证两个架构，卷名从当前版本号读取。

~~~bash
version=$(python3 -c 'from backend import __version__; print(__version__)')
volume="/Volumes/x-download $version"
hdiutil attach -readonly -nobrowse dist/x-download-macos.dmg
python3 deploy/macos/smoke.py "$volume/x-download.app" --arch arm64
python3 deploy/macos/smoke.py "$volume/x-download.app" --arch x86_64
hdiutil detach "$volume"
~~~

测试使用本地样例和空配置。Apple 芯片机器上 Intel 测试通过 Rosetta 执行。对外分发前请另行完成 Developer ID 签名、公证、许可核查和目标设备验收。

[返回安装说明](README.md)
