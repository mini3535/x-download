# Linux 服务器安装与管理

[快速开始](#online) · [选择访问方式](#access) · [自定义端口](#direct) · [账号与密码](#password) · [视频号与网络检查](#wechat) · [离线安装](#offline) · [升级](#upgrade) · [维护与回退](#maintenance) · [卸载与清理](#uninstall)

<a id="online"></a>

## 快速开始

通过 SSH 登录服务器后复制这一行。初次安装和从旧版更新都用它。

~~~bash
curl -fsSL --retry 3 https://raw.githubusercontent.com/mini3535/x-download/main/get.sh | bash
~~~

使用 Ubuntu 24.04、Debian 12 或 13，支持 x86_64 和 ARM64。需要 systemd、curl、root 或 sudo 权限，以及可访问 GitHub 和系统软件源的网络。安装器自动补齐系统依赖。无需 Docker、Git、GitHub 账号或令牌。

独立的 [get.sh](../../get.sh) 会下载指定版本的 Linux 包，按脚本内固定的 SHA-256 校验后解压到临时目录，运行包内的安装器，退出时清理下载。可先阅读脚本，也可选下方的离线安装。请使用自己的 SSH 终端，勿将显示密码的内容截图或录屏。

已经安装过的服务器请先保存下载与录制结果，备份账号和设置。选择确认更新后保留现有账号。原来用 `--local` 安装的服务器会进入访问方式菜单。已有 HTTPS 站点会保留原网址，想切换请在更新后输入 `x`，选 **1**。

<a id="access"></a>

## 选择访问方式

| 选项 | 适合谁 | 需要准备 |
| --- | --- | --- |
| **1　使用已有 HTTPS 反代** | 有自己的域名和宝塔、Nginx 等反代，80 或 443 已占用 | 独立子域名、有效证书、指向本机的反代 |
| **2　免自有域名 HTTPS** | 想直接生成网址，不想调整已有网站 | 自己的 Tailscale 账号，按提示完成设备和 Funnel 授权 |
| **3　自有域名自动配置 HTTPS** | 新服务器，80 和 443 都空闲 | 子域名解析到本机，开放 TCP 80、443，准备证书联系邮箱 |
| **4　仅服务器本机测试** | 暂不开放站点 | 仅监听服务器上的回环地址，之后可再选其他方式 |
| **[5　自定义 HTTPS 端口](#direct)** | 直接用自己的 IP 或域名访问，80、443 已占用也可以 | 服务器 IPv4 或独立子域名、一个可放行的 TCP 端口，默认 `8443` |

**账号登录必须使用 HTTPS 或本机回环地址。** 请勿把 18113 暴露到公网，不要把服务器上的 `127.0.0.1` 当作自己电脑上的网址。

### 1　使用现有反代

在同一台服务器的反代面板中，添加独立子域名（例如 `video.example.com`），启用 HTTPS，将根路径 `/` 转发到 `http://127.0.0.1:18113`。发送域名选原域名，关闭缓存。安装器不会安装、重载或改写现有反代。已有站点的 80、443 端口保持原样。

若使用 Nginx，可在该子域名自己的 HTTPS `server` 块内使用以下配置。已有 `location /` 时请编辑现有规则，避免重复添加。不要改动其他网站。容器里的 `127.0.0.1` 指向容器本身，这个示例适用于与应用共用主机网络的反代。

~~~nginx
location = /readyz { return 404; }
location / {
    proxy_pass http://127.0.0.1:18113;
    proxy_http_version 1.1;
    proxy_set_header Host $host;
    proxy_set_header X-Real-IP $remote_addr;
    proxy_set_header X-Forwarded-For $remote_addr;
    proxy_set_header X-Forwarded-Proto https;
    proxy_set_header Connection "";
    proxy_buffering off;
    proxy_cache off;
    proxy_read_timeout 300s;
}
~~~

选 **1**，输入子域名。安装器在服务器上通过 DNS 和 HTTPS 核对登录页是否来自当前服务，并检查未登录时 `/api/me` 返回 401、外部 `/readyz` 返回 404。若失败，检查证书、DNS、反代上游、Host、缓存和服务器能否访问自己的域名。修正后输入 `x`，选 **1 → 1** 重试，无需卸载。

### 2　免自有域名 HTTPS

确认后才下载经过校验的 Tailscale 组件，独立运行在 `xd-funnel.service` 中。应用不使用系统原有的 Tailscale 登录、网络路由或 Serve 配置。终端提示授权时，在自己的浏览器里打开链接，批准设备并按提示启用 HTTPS 和 Funnel。请勿分享授权链接。

授权和检查通过后，用浏览器打开生成的 `https://…ts.net/login`。登录页对公网可见，使用功能仍需登录。此方式依赖第三方服务、网络、账号权限和带宽，具体条件见 [Tailscale Funnel 说明](https://tailscale.com/kb/1223/funnel)。授权未完成时可通过管理菜单重试。切换至其他访问方式后会停用本项目的 Funnel 服务，保留设备身份以便下次使用。若不再需要该设备，可在自己的 Tailscale 管理后台移除。

### 3　自动配置 HTTPS

把独立子域名的 A 记录指向服务器。仅在 IPv6 可用时设置 AAAA。选 **3**，输入域名。已有 `/etc/letsencrypt/live/域名/` 下的完整证书时会复用。否则需提供邮箱并确认 [Let's Encrypt 订户协议](https://letsencrypt.org/repository/)。公开证书的域名会进入证书透明度日志。

安装器不修改 DNS、防火墙或安全组。使用独立的 `/etc/nginx/conf.d/xd-invite.conf`，HTTP-01 验证目录为 `/var/www/xd-invite-acme`，其余 HTTP 请求重定向到 HTTPS。Certbot 管理的证书使用 `certbot.timer` 和专用续期钩子。自己管理的证书仍需按原方式续期。端口已被占用时，可选 **5** 自定义端口，或使用 **1**、**2**。本机 HTTPS 检查通过后还需从自己电脑验证公网访问。

<a id="direct"></a>

### 5　自定义 HTTPS 端口

应用直接提供 HTTPS，与本机服务共用一个进程。无需反代、Tailscale 或额外的 Web 服务。选项 5 不占用 80、443，不改动已有网站。

1. 在访问方式菜单选 **5**。已有站点请先更新，再运行 `x access` 进入此菜单。
2. 输入服务器的 IPv4 或独立子域名，如 `video.example.com`。公网访问请用公众可达的地址，子域名的 A 记录应指向这台服务器。应用监听所有 IPv4 网卡，不监听 IPv6。浏览器可能在同一主机的不同 HTTPS 端口间共享登录 Cookie，请勿与不受信任的服务共用主机名或 IP。
3. 按回车使用 `8443`，或输入 `9443` 等空闲端口。范围为 1024–65535，排除内部端口 18113 和浏览器限制的端口。端口已占用时直接换一个。核对网址后输入 `y` 确认，按回车取消。
4. 在云安全组和系统防火墙中，仅为需要访问的来源放行选定的 TCP 端口。安装器不会修改这些规则。如果服务器在 NAT 后，还需配置对应端口转发。
5. 用浏览器打开终端显示的登录页，如 `https://video.example.com:9443/login`。默认生成的自签证书会触发浏览器警告。先在浏览器的证书详情中核对 SHA-256 指纹与 SSH 终端显示的一致，再输入账号和密码。无法核对、指纹不一致或浏览器禁止访问时，请停下并检查证书。可用 `x url` 重新查看网址和指纹。

**改端口或撤回**　先取回临时文件，再运行 `x access`。选 **5** 重新输入地址和端口，选 **1** 切换到已有反代，选 **4** 关闭对外监听。切换时保留账号，原端口的放行规则需要自行关闭。若重启后端口被占用，可重新选 **5** 换端口，也可在冲突解除后重选相同地址和端口恢复监听。`x check` 在服务器本机检查 HTTPS，外部访问仍需从自己电脑验证。

**证书维护**　自签证书有效期 365 天，同一主机改端口时复用。文件位于 `/etc/xd-invite-tls/<IPv4 或域名>/`。可在启用前放入匹配该地址的专用 `fullchain.pem` 和 `privkey.pem`，使用无口令的服务私钥。两级目录均为 `root:xd-invite 0750`，文件为 `root:xd-invite 0640`，不支持符号链接。请自行安排续期，更换后运行 `x restart` 并核对新指纹。若要重新生成自签证书，先切回 **4**，将该地址的证书目录移到受保护的备份位置，再选 **5**。安装器不会覆盖已有证书。请勿分享私钥。

<a id="password"></a>

### 首次登录与修改密码

1. 安装成功后，在自己的 SSH 终端查看登录网址、账号 `admin` 和 **20 位随机初始密码**。密码仅显示一次。请保存在自己的密码管理器中。
2. 打开登录网址，输入账号和密码即可使用。自签证书请先核对指纹。这个账号用于登录网站，系统管理仍需服务器权限。
3. 想换成自己的密码时，点右上角的账号，选择「修改密码」，输入当前密码，再输入两次新密码（12–128 个字符），点「保存新密码」。当前浏览器保持登录，其他设备需用新密码重新登录。

**旧版尚未设置首次密码**　取回临时文件后，在交互式 SSH 终端执行 `x update`。从 v0.5.0 至 v0.6.4 升级时，如果站点只有一个启用中、持有设密链接且尚未设置密码的 `admin`，安装器会撤销该链接并显示随机初始密码。已有密码、停用账号和多账号站点均保留原状。重复更新不会重置密码。

**以后在服务器输入 `x`**，即可查看网址、管理账号、设置访问方式、查看状态和日志、启动、停止、重启或更新服务。若已有同名命令，依次尝试 `xd`、`xdl`，以安装结束时显示的命令为准。找不到快捷命令时使用 `sudo /opt/xd-invite/manage.sh`。关闭 SSH 后服务继续运行。

- **忘记密码或没保存初始密码**　运行 `x reset admin`，或选 **2 → 2**，输入需要重置的账号并确认。会显示一个新随机密码，原密码和设密链接失效，该账号所有设备退出登录。已停用的账号不会自动启用。
- **新建账号**　运行 `x create alice`，或选 **2 → 1**。用户名可替换为其他名称。请私下将生成的初始密码交给本人。如果希望对方自行设密，可选 **2 → 5** 为新账号或未激活账号生成一次性链接。
- **自动化安装**　重定向标准输出时不生成密码。没有账号的站点可在交互式终端运行 `x init-admin`。已有未激活的账号可运行 `x reset admin` 为其生成密码，将 `admin` 换成实际账号。
- **查看网址**可直接执行 `x url`。只更新程序用 `x update`，切换访问方式用 `x access`。重启、升级和切换前请取回临时文件。

<a id="wechat"></a>

## 视频号只有封面或多个平台无法解析

微信官方预览有时只返回作者、文案和封面。全新安装默认逐次确认。**旧站点升级时保留原设置。** 如果原来只有官方预览，先取回临时文件，再在服务器上执行下面一行。更新和切换设置会重启运行中的服务，保留账号、密码、证书与访问端口。

~~~bash
x update && x wechat ask
~~~

刷新网页，在「解析工作台」中粘贴有权使用的视频号公开短链或官方预览长链。逐次确认模式会显示两个按钮。

- **同意并解析**会先查微信。若没有可用视频，才将这一次的公开短链发给第三方秋源图（ynvan.com），去掉分享参数，不发送账号或 Cookie。微信明确拒绝访问、作品不可播放或触发限流时会停止。
- **仅用微信**或按回车只查微信。若只得到封面，仍可点「同意并尝试备用解析」。

若备用服务也只返回封面和文案，网页会说明原因，可点「打开微信视频号」扫码观看或复制公开分享链接到微信。没有可用视频时不会显示下载按钮。

解析成功后，点画面中央播放。可用版本会显示从媒体读取的分辨率、时长和文件大小。切换版本时，预览、下载和直链一起更新。H.265 无法预览时，可换用 H.264。直链会过期，请勿公开分享。

通过 `x` 菜单选 **9** 管理全站设置，或使用下表的命令。服务已停止时只保存设置，不会启动服务。

| 命令 | 行为 |
| --- | --- |
| `x wechat status` | 查看当前模式，不更改设置 |
| `x wechat ask` | 需要备用服务时，每次由提交链接的人在网页确认 |
| `x wechat on` | 全站自动尝试备用服务，启用前请告知所有用户 |
| `x wechat off` | 仅用微信官方预览，禁止提交到备用服务 |

### YouTube 公开作品

网页版在普通解析遇到服务器验证或没有可用格式时，会向 YouTube 核对作品。核对成功后，由用户决定是否点击「同意并尝试备用解析」。仅将该作品的公开短链发给秋源图（ynvan.com），不附加分享参数、账号或 Cookie。批量解析也需逐条确认。`x wechat` 的设置只影响视频号。

预览与下载均由站点转发。预览画质以播放器旁的说明为准，选择其他清晰度会更新下载版本。高清文件按需在已有队列中处理，单文件上限 1 GiB。确认超过 10 分钟或结果超过 15 分钟，请重新解析。若作品受限、备用服务无法提供视频或校验失败，请通过官方页面查看。

**多个平台同时失败**，在菜单选 **10** 或运行 `x diagnose`。此检查仅在手动执行时以应用账号检查常用平台的 DNS 和 HTTPS 握手，不提交作品链接，不更改网络设置。发现异常时命令返回非零状态。

- DNS 失败或返回保留地址时，请检查服务器的解析器和代理配置。若提示 Fake-IP，请为相关平台配置真实公网 DNS 解析。站点不会连接内网或保留地址。
- 证书校验失败时请核对系统时间和系统 CA 证书。连接失败时检查服务器出站 HTTPS。无需开放新的入站端口。
- 网页上的组件状态只表示本机已安装。网络检查通过后，具体作品也可能需要登录、受地区限制或暂时不可用。

<a id="resources"></a>

## 服务器配置


- 少量成员偶尔解析和下载，建议从 **1 核、1 GiB 内存**起步。若经常同时预览、解析或与其他服务共用服务器，建议预留 2 GiB 或更多内存。安装时需在 /var 留出至少 4 GiB 磁盘空间，服务运行时剩余空间低于 3 GiB 会拒绝新建下载和录制任务。长时间录制还要考虑磁盘空间、带宽和流量费用。
- 全新安装时，服务使用一个 Uvicorn 进程和 SQLite。首次使用时加载对应解析库。全站同时录制 1 路，合并和图集打包共用 1 个工作线程，后台合并最多接纳 2 个任务（含排队），每个账号最多 1 个。普通预览和直传无需等待打包。登录验证依次处理，保留每次 64 MiB 的 Argon2 参数。
- systemd 在服务进程组用量超过 384 MiB 时加强内存回收，硬上限为 512 MiB，包含子进程和计入该组的文件缓存。超限可能导致进程被终止，重启后临时任务会丢失。可用下方命令检查实际占用和重启次数。

~~~bash
systemctl show xd-invite -p MemoryCurrent -p MemoryPeak -p MemoryHigh -p MemoryMax -p NRestarts
free -h
df -h /var/cache/xd-invite
~~~

v0.6.2 的已有反代模式在 Ubuntu 24.04.5 ARM64 上测试，分配 1 核、1 GiB 内存，未启用交换空间。三次启动后应用进程的空闲常驻内存中位数约 54 MiB。应用安装目录约 136 MiB，另需预留系统软件和媒体文件空间。数据不含反代、可选的 Tailscale 组件或媒体文件。实测使用合成素材，实际用量随平台、码率、文件大小和并发变化。

作品页延迟加载视频，直连视频按需传输，分段下载和分轨合并共用后台队列。服务器最多缓存 32 份解析结果，单份 JSON 超过 256 KiB 时仍正常返回给浏览器，跳过缓存。

<a id="offline"></a>

## 离线安装

下载 [v0.8.1 安装包](https://github.com/mini3535/x-download/releases/download/v0.8.1/x-download-linux.tar.gz) 和 [SHA-256 文件](https://github.com/mini3535/x-download/releases/download/v0.8.1/x-download-linux.tar.gz.sha256)。包内带 Python 依赖，缺少系统组件时仍需连接软件源。GitHub 自动生成的 Source code 不含这些离线依赖。

### 1　先检查服务器版本

在已经登录的 Linux 终端运行以下只读命令。

~~~bash
cat /etc/os-release | head -5
uname -m
python3 --version
ps -p 1 -o comm=
df -h /var /opt
~~~

若系统为 Ubuntu 22.04 且只有 Python 3.10，先不要安装。Alpine、CentOS 7、没有 systemd 的容器也不在此包的目标环境内。系统不同，请先根据发行版调整安装步骤。不要将密码、密钥、Cookie 或邀请链接贴到聊天中。

### 2　在 Mac 上传压缩包

下载压缩包和同名的 .sha256 文件到同一个目录，在该目录打开终端。把示例中的 USER@HOST 换成实际登录地址或你已配置的 SSH 别名。

~~~bash
shasum -a 256 -c x-download-linux.tar.gz.sha256
scp x-download-linux.tar.gz x-download-linux.tar.gz.sha256 USER@HOST:~/
ssh USER@HOST
~~~

若 SSH 使用自定义端口，可在 scp 命令中用大写 -P 指定，在 ssh 中用小写 -p 指定。先确认 SSH 连接的主机身份，保持默认的主机密钥校验。

<a id="offline-install"></a>

### 3　在 Linux 首次安装

以下命令适用于 Ubuntu 24.04 和 Debian 12 / 13，假设登录用户有 sudo 权限。安装包会解压到新的临时目录，避免覆盖同名文件。先确认外部校验成功。

~~~bash
cd "$HOME"
sha256sum -c x-download-linux.tar.gz.sha256 && \
  unpack=$(mktemp -d) && \
  tar -xzf x-download-linux.tar.gz -C "$unpack" && \
  cd "$unpack/x-download-linux"
~~~

确认目录中有 install-server.sh、SHA256SUMS 和 wheels/。若校验失败，请重新传输。以下命令仅供首次安装，已有服务请直接看[升级步骤](#upgrade)。

~~~bash
sudo bash install-server.sh
~~~

按[访问方式](#access)选择，完成后在终端查看登录网址和首次登录说明。

### 从源码安装和非交互选项

完整源码目录和离线包都支持以下命令。源码安装会从 PyPI 获取锁定版本，校验依赖哈希。仅安装时所需的文件进入 `/opt/xd-invite`，不复制个人设置、Cookie、下载或 Git 数据。

| 在目录中执行 | 用途 |
| --- | --- |
| `bash install-server.sh --check` | 只读检查系统、文件和缺失组件 |
| `sudo bash install-server.sh` | 打开安装向导，已有旧版时提示更新 |
| `sudo bash install-server.sh --proxy video.example.com` | 接入已有 HTTPS 反代 |
| `sudo bash install-server.sh --direct video.example.com:9443` | 使用 IPv4 或域名加自定义 HTTPS 端口，可加 `--check` 预检 |
| `sudo bash install-server.sh --funnel` | 按提示授权 Tailscale Funnel |
| `sudo bash install-server.sh --domain video.example.com` | 自动配置 Nginx 和 HTTPS，首次申请证书时需邮箱和同意协议 |
| `sudo bash install-server.sh --local` | 仅服务器本机测试 |
| `sudo bash install-server.sh --upgrade` | 仅升级原程序，保留访问方式 |

<a id="tunnel"></a>

### 4　可选的本机测试

选择 **4** 后，使用终端显示的账号和密码在本机测试。若要在自己的电脑调试这个回环地址，可以在 Mac 终端或 Windows PowerShell 保持以下转发运行，打开 `http://127.0.0.1:18113/login`。使用其他访问方式无需此步骤。

~~~bash
ssh -o ExitOnForwardFailure=yes -N -L 127.0.0.1:18113:127.0.0.1:18113 USER@HOST
~~~

<a id="domain"></a>

### 5　手动管理 Nginx

自备证书和 Nginx 时，按[选项 1](#access)配置。若需查看完整站点示例，可用 `sudo /opt/xd-invite/manage.sh nginx video.example.com` 输出配置，按实际情况核对证书路径。此命令只打印配置。

<a id="upgrade"></a>

## 升级现有服务

从兼容的旧版本升级时，先结束录制，取回临时文件，备份数据库和配置，在 `/opt` 留出至少 1 GiB。重新运行[快速开始](#online)的命令并确认更新即可。已有管理菜单且服务正在运行时可直接使用 `x update`。

**提示「现有服务未就绪」怎么办？** 如果 `xd-invite` 已正常停止，直接在 SSH 终端重新运行一键命令。新版向导会询问是否启动原服务。确认后将清理临时任务，恢复原访问地址，保留账号和配置。检查通过后再输入 `y` 确认更新。若希望保持停机，第一次询问时按回车即可退出。向导不会修改开机自启设置。

若服务异常退出或无法启动，先运行 `sudo journalctl -u xd-invite -n 30 --no-pager` 查看原因。若提示本机端口被占用，请先确认 18113 的使用情况，无需开放该端口或停止其他网站。运行参数 `--upgrade` 不会代为启动已停止的服务。

离线升级时先校验并解压新包。已停机时在新包目录运行 `sudo bash install-server.sh` 进入交互向导。运行中的服务可以直接执行下面的命令。

~~~bash
sudo bash install-server.sh --upgrade
~~~

升级后运行 `sudo /opt/xd-invite/manage.sh check`，刷新网页核对版本号。安装器保留账号、登录状态和域名配置，把旧程序留在 `/opt/xd-invite.backup-*`。新服务启动检查失败时会尝试恢复原程序。程序文件相同则无需重启。若提示依赖、账号模块或服务配置有差异，请先核对差异并安排迁移。

<a id="maintenance"></a>

## 维护和回退

~~~bash
sudo /opt/xd-invite/manage.sh check
sudo /opt/xd-invite/manage.sh smoke
sudo /opt/xd-invite/manage.sh list
sudo /opt/xd-invite/manage.sh disable alice
sudo /opt/xd-invite/manage.sh enable alice
sudo /opt/xd-invite/manage.sh reset alice
sudo systemctl status xd-invite --no-pager
sudo journalctl -u xd-invite -n 60 --no-pager
~~~

各命令按需单独执行。check 检查正在运行的服务。smoke 启动新的本地临时进程，使用随机测试账号验证激活、登录、改密及停用，结束后清理测试数据，不改动真实账号。停用会撤销该账号的邀请及登录状态，正在传输的响应可能继续，后台每分钟检查一次需停止的录制。启用后须重新登录。reset 会生成新密码并注销全部设备。兼容旧版的 `x reset alice --hours 1` 会为已激活账号生成 1 小时内有效的一次性设密链接。登录状态默认有效 12 小时，每账号最多 5 个会话。

撤下外部访问可在管理菜单中选 1 → 4。已有反代的站点配置仍由你维护。若需移走自动创建的独立 Nginx 配置，请核对文件后再操作。在线入口的站点文件也负责 HTTP-01 续期验证，撤下后请另行安排证书续期。以下第一行仅在确认目标文件是此次创建的、且备份路径未被占用时执行。

~~~bash
sudo mv -n /etc/nginx/conf.d/xd-invite.conf /etc/xd-invite/nginx.disabled
sudo nginx -t && sudo systemctl reload nginx
~~~

需要完全停止时运行 sudo systemctl disable --now xd-invite。恢复时运行 sudo systemctl enable --now xd-invite。账号数据库位于 /var/lib/xd-invite/accounts.sqlite3，配置位于 /etc/xd-invite/site.env。备份前先停服务，妥善保护数据库和备份。程序升级后需要回退时，请先停服并备份当前程序，核对升级提示的旧程序备份，再将原目录恢复到 /opt/xd-invite 后重新启动。勿删除账号目录。

<a id="uninstall"></a>

## 卸载与清理

在原服务器的交互式 SSH 终端运行，使用 root 或有 sudo 权限的账号。支持使用本项目安装器部署的 Linux 网页版（v0.5.0 至 v0.8.1）。已停机也能卸载，无需先启动服务、升级或下载完整安装包。只想暂时停用时，运行 `sudo systemctl disable --now xd-invite.service` 即可保留账号和配置。

**只读预览**　先查看服务器名称、站点地址和待删除路径。下方命令不会停止服务，也不会删除文件。

~~~bash
curl -fsSL --retry 3 https://raw.githubusercontent.com/mini3535/x-download/main/uninstall.sh | bash -s -- --check
~~~

**确认卸载**　先取回下载和录制文件。如需保留账号或配置，请先停服，将 `/var/lib/xd-invite`、`/etc/xd-invite` 和自行提供的证书备份到清理清单之外，妥善保管。

~~~bash
curl -fsSL --retry 3 https://raw.githubusercontent.com/mini3535/x-download/main/uninstall.sh | bash
~~~

1. 从 GitHub 获取卸载器并校验 SHA-256。核对原安装目录 `/opt/xd-invite`、站点和清理清单，无需手填路径。直接回车取消。只有在终端输入大写 `DELETE` 并回车才会开始删除。
2. 卸载器停用专用服务，删除程序、网站账号、缓存、配置、直连证书、能识别的升级备份和专用系统账号。只删除指向本项目的 `x`、`xd` 或 `xdl` 快捷命令。遇到自定义服务配置、目录被替换或挂载点时，请先按提示核对。
3. 如果使用过自动 HTTPS，仅撤下与安装器模板一致的 Nginx 站点和续期钩子，检查配置后按需重载 Nginx。保留系统软件、系统日志和 Let's Encrypt 证书及续期配置。使用过免域名 HTTPS 时，只清理本项目独立的 Funnel 服务和状态。
4. 完成后自动核对服务、账号和路径。可以再次运行只读预览检查残留。手动反代、DNS、云安全组、防火墙以及 Tailscale 后台的设备由你管理。只撤销本站独用的规则和记录。

## 功能和限制

- **每个账号**可以同时录制 1 路直播、处理 1 个后台合并任务。全站同时可录制 1 路。单次录制上限 60 分钟或 1 GiB，先达到哪项就停止。合并文件、图集和直接下载提供单次大小限制，预览、分段请求和外部直链不计入统一的流量配额。
- **临时文件**在完整取回后会清理。未取回的后台合并任务约 1 小时后清理，已结束的录制约 12 小时后清理。重启服务会清空临时任务和缓存，请提前取回文件。账号保留。任务状态在单个进程内管理，不能增加 Uvicorn worker 数量。
- **支持范围**为允许列表内的公开作品和直播间页面，限制直接输入任意媒体直链。服务器不读取本机个人 Cookie，不附带 DouK 扩展，抖音作品通过 yt-dlp 尝试解析。部分平台、地区或需要登录的内容可能不可用。视频号默认优先使用官方预览，[备用解析](#wechat)受站点设置和作品可用性限制。TikTok、X 等平台的公开链接或作品编号可能交由第三方服务处理，封面可能来自外部站点。仅提交有权保存和使用的公开内容。
- **部署范围**为单台服务器上使用 systemd 全新安装或兼容升级。机房到第三方媒体站点的连接需要在目标服务器上验证。正式开放前请在目标机用授权样例完成解析、预览、下载和录制检查。

原始项目为 Angasky/x-download。上游和第三方组件的权利归各自权利人所有。播放器许可文件位于 web/assets/players，Python 依赖的发行元数据与许可文件位于各自的 wheel 内。请勿将含上游代码的安装包公开再分发，除非已确认相关授权。
