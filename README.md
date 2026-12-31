# x-download

粘贴公开链接或分享文案，单条或批量解析作品。可预览视频、选择清晰度、下载图集、合并音视频或录制直播。

[服务器安装](#快速开始) · [升级](deploy/linux/README.md#upgrade) · [卸载与清理](#uninstall) · [Mac 和 Windows 下载](#desktop) · [使用指南](docs/usage.md)

## 快速开始

通过 SSH 登录 Linux 服务器，复制下面一行。支持 Ubuntu 24.04、Debian 12 / 13，需 systemd、curl 和 root 或 sudo 权限。**不用 Docker、Git 或 GitHub 账号。**

~~~bash
curl -fsSL --retry 3 https://raw.githubusercontent.com/mini3535/x-download/main/get.sh | bash
~~~

**80 和 443 已被占用时，原网站可以继续运行。** 向导会检查端口并给出建议。已有安装先取回临时文件，运行 `x update` 更新，再用 `x access` 打开访问菜单。

| 你的情况 | 怎么选 |
| --- | --- |
| 有域名，想直连自选端口并自动续期 | **5 → 输入域名和端口 → 1 → 3**，用 DNS 验证。只需为网页放行所选 TCP 端口，例如 `18443` |
| 已有宝塔、Nginx 或 Caddy | **1**，可自选外部 HTTPS 端口。用 `x proxy` 查看实际反代目标和配置示例 |
| 已有证书和私钥 | **5 → 输入地址和端口 → 2**，填写 PEM 文件路径，自动同步更新 |
| 只有服务器 IPv4 | **5 → 输入 IP 和端口 → y**，复用已有证书或生成自签证书。登录前核对终端显示的 SHA-256 指纹 |
| 有域名且 80、443 都空闲 | **3**，自动配置标准 HTTPS 和 Certbot 续期 |

免自有域名的 Tailscale Funnel 仍在 **2**，仅服务器本机测试选 **4**。公网使用 HTTPS，勿开放本机回环端口。用 `x cert` 管理证书，`x test-access` 检查访问，`x restore` 恢复上一次访问设置。[访问与证书指南](deploy/linux/README.md#direct)

**第一次登录**，打开终端显示的登录网址，输入账号 `admin` 和自动生成的 **20 位初始密码**。密码只在终端显示一次，请妥善保存。登录后点右上角的账号，选择「修改密码」即可自己更改。

**旧版还没设置密码？** 在服务器运行 `x update`。如果只有一个未激活的 `admin`，升级会生成初始密码并撤销旧链接。已设密码的账号继续使用原密码。升级后忘记密码可用 `x reset admin` 生成新密码，所有设备会退出登录。[账号与密码](deploy/linux/README.md#password)

**下次怎么打开？** 在服务器输入 `x` 就能看到登录网址和管理菜单，也能管理账号、查看日志、启停和更新。命令被占用会改用 `xd` 或 `xdl`，以终端提示为准。关闭 SSH 不影响服务。

**邀请别人使用**　用管理员账号登录，点右上角账号 →「会员管理」。选择普通、VIP、永久或体验会员，设定有效期、每日下载和同时登录上限，然后复制一次性邀请链接。收到链接的人自行设密，网站关闭自由注册。用户可在「会员中心」查看额度和个人下载记录。站点内置 SQLite，无需另装服务。[会员使用说明](deploy/linux/README.md#membership)

**已经装过旧版？** 先取回临时文件，再运行上面同一条命令。若服务已正常停止，按提示输入 `y` 启动。检查通过后再确认更新，原账号和配置会保留。原来仅本机访问的服务器可直接选 **5**。已有 HTTPS 地址，升级后运行 `x access` 再选 **5**。

**视频号只有封面？** 先保存临时下载和录制结果，再在服务器运行 `x update`，刷新网页。粘贴一条公开链接，按回车或点「仅用微信」只查官方预览。点「同意使用 MTO」也会先查微信。只有微信返回作者和文案却没有视频时，才将本条去掉附加参数的短链发给第三方 MTO，由腾讯元宝处理。服务可能记录短链和服务器 IP，不发送账号或 Cookie。[设置与隐私说明](deploy/linux/README.md#wechat)

没有看到 MTO 按钮时，可用 `x wechat status` 查看模式。需要开启逐条确认时运行 `x wechat ask`。原来关闭的站点继续关闭，原自动模式改为逐条确认。

**网页版解析 YouTube** 粘贴单条链接，点「同意并解析」。本站先查 YouTube，未取得视频且核对作品后才将去掉附加参数的公开短链发给求原图（ynvan.com）。点「仅用本站」或按回车可关闭本次备用解析。[了解使用范围](docs/usage.md#youtube)

多个平台都失败时，运行 `x diagnose` [检查网络](deploy/linux/README.md#wechat)。

Linux 网页版 **v0.8.6** · 小规模使用可从 **1 核、1 GiB 内存**起步，安装前请在 `/var` 留出 4 GiB。免自有域名 HTTPS 额外依赖 Tailscale Funnel 的网络、带宽和账号权限。

[安装与访问说明](deploy/linux/README.md) · [离线安装包](https://github.com/mini3535/x-download/releases/download/v0.8.6/x-download-linux.tar.gz) · [SHA-256](https://github.com/mini3535/x-download/releases/download/v0.8.6/x-download-linux.tar.gz.sha256) · [升级与回退](deploy/linux/README.md#upgrade)

<a id="uninstall"></a>

## 卸载与清理

**获取最新卸载器 → 核对服务器和安装目录 → 输入 `DELETE` → 检查残留**

在安装了网页版的 Linux 服务器上，用 SSH 终端执行下面一行。无需升级、重装或进入项目目录。先把要保留的文件备份到待清理目录以外。

~~~bash
curl -fsSL --retry 3 https://raw.githubusercontent.com/mini3535/x-download/main/uninstall.sh | bash
~~~

请核对站点地址、安装目录 `/opt/xd-invite` 和清理清单。**回车取消，输入大写 `DELETE` 确认永久删除**。清理范围包括程序、网站账号、配置、直连证书、缓存和升级备份。其他网站和系统依赖会保留。[只读预览与清理说明](deploy/linux/README.md#uninstall)

<a id="desktop"></a>

## 桌面应用 · v0.8.0

Mac 和 Windows 双击打开独立应用，无需安装 Python、Git 或 FFmpeg。

| 选择平台 | 直接下载 | 安装方式 |
| --- | --- | --- |
| **Mac** · macOS 13+，Apple 芯片和 Intel 通用 | [下载 DMG](https://github.com/mini3535/x-download/releases/download/v0.8.0/x-download-macos.dmg) | 打开 DMG，将应用拖到「应用程序」。[安装说明](deploy/macos/README.md) |
| **Windows** · Windows 10 / 11，x64 | [下载 EXE](https://github.com/mini3535/x-download/releases/download/v0.8.0/x-download-windows.exe) | 双击安装，从桌面或开始菜单打开。[安装说明](deploy/windows/README.md) |

Mac 应用未经 Apple 公证，Windows 安装包未做商业代码签名。请核对来源及[桌面版发布中的 SHA-256](https://github.com/mini3535/x-download/releases/tag/v0.8.0)。

## 开始使用

1. 打开应用或登录站点，选择「解析工作台」或「直播管理」。点击「查看全部」展开平台列表，点图标查看链接说明。
2. 在输入框粘贴分享文案或链接，点「开始解析」或「解析直播」。多条作品选「批量解析」，一次最多 10 条。网页版视频号可选「仅用微信」或「同意使用 MTO」。
3. 在「下载版本」里选清晰度并下载，或录制直播后停止并保存文件。点「最近解析」可重新填入公开作品链接。

优先显示来源提供的高清版本。视频号可点画面中央播放，切换版本后预览、下载和复制直链会同步更新。H.264 和 H.265 是编码格式，实际清晰度请看分辨率。服务器仅处理支持平台的公开内容，按账号隔离任务并限制资源用量。个人配置保留在本机。

[界面预览、使用指南与常见问题](docs/usage.md) · [从源码启动](docs/setup.md) · [开发与发布](docs/development.md#release)

请仅保存有权使用的内容。项目基于 Angasky 的 x-download 开发，由 mini3535 维护。
