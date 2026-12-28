# x-download

粘贴作品或直播间链接，预览并选择清晰度、下载视频和图集、合并音视频或录制直播。

## 快速开始

通过 SSH 登录 Linux 服务器，复制下面一行。支持 Ubuntu 24.04、Debian 12 / 13，需 systemd、curl 和 root 或 sudo 权限。**不用 Docker、Git 或 GitHub 账号。**

~~~bash
curl -fsSL --retry 3 https://raw.githubusercontent.com/mini3535/x-download/main/get.sh | bash
~~~

**80、443 已经被占用？** 有宝塔、Nginx 等 HTTPS 反代就选 **1**，为新子域名开启 HTTPS，反代到 `http://127.0.0.1:18113`，保留原域名。想直接生成网址就选 **2**，按提示用自己的 Tailscale 账号授权。两种方式都不抢占端口，不用开放 18113。

**有域名且 80、443 都空闲**，把子域名解析到服务器，放行这两个端口，选 **3** 自动配置 HTTPS。选 **4** 仅供服务器本机测试。

**第一次登录**，用电脑浏览器打开终端最后显示的完整链接，设置密码后自动登录。链接仅自己使用，24 小时内有效一次。已有账号用原密码登录。

**下次怎么打开？** 在服务器输入 `x` 就能看到登录网址和管理菜单，也能管理账号、查看日志、启停和更新。命令被占用会改用 `xd` 或 `xdl`，以终端提示为准。关闭 SSH 不影响服务。

**已经装过旧版？** 先取回临时文件，再运行上面同一条命令。若服务已正常停止，按提示输入 `y` 启动。检查通过后再确认更新，原账号和配置会保留。原来用 `--local` 安装的服务器可以直接选择访问方式。

Linux 网页版 **v0.6.3** · 小规模使用可从 **1 核、1 GiB 内存**起步，安装前请在 `/var` 留出 4 GiB。免自有域名 HTTPS 额外依赖 Tailscale Funnel 的网络、带宽和账号权限。

[安装与访问说明](deploy/linux/README.md) · [离线安装包](https://github.com/mini3535/x-download/releases/download/v0.6.3/x-download-linux.tar.gz) · [SHA-256](https://github.com/mini3535/x-download/releases/download/v0.6.3/x-download-linux.tar.gz.sha256) · [升级与回退](deploy/linux/README.md#upgrade)

## 桌面应用 · v0.6.0

Mac 和 Windows 双击打开独立应用，无需安装 Python、Git 或 FFmpeg。

| 选择平台 | 直接下载 | 安装方式 |
| --- | --- | --- |
| **Mac** · macOS 13+，Apple 芯片和 Intel 通用 | [下载 DMG](https://github.com/mini3535/x-download/releases/latest/download/x-download-macos.dmg) | 打开 DMG，将应用拖到「应用程序」。[安装说明](deploy/macos/README.md) |
| **Windows** · Windows 10 / 11，x64 | [下载 EXE](https://github.com/mini3535/x-download/releases/latest/download/x-download-windows.exe) | 双击安装，从桌面或开始菜单打开。[安装说明](deploy/windows/README.md) |

Mac 应用未经 Apple 公证，Windows 安装包未做商业代码签名。请核对来源及[最新发布中的 SHA-256](https://github.com/mini3535/x-download/releases/latest)。

## 开始使用

1. 打开应用或登录已部署的站点，选择「作品解析」或「直播解析」。
2. 粘贴链接，点「开始解析」或「解析直播」。
3. 选择清晰度并下载，或录制直播后停止并保存文件。

网页版会优先选择可用的高清版本，实际清晰度取决于来源。服务器仅处理支持平台的公开内容，按账号隔离任务并限制资源用量。个人配置保留在本机。

[使用指南与常见问题](docs/usage.md) · [从源码启动](docs/setup.md) · [开发与发布](docs/development.md#release)

请仅保存有权使用的内容。项目基于 Angasky 的 x-download 开发，由 mini3535 维护。
