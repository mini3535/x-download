# 在 Linux 服务器部署 x-download

[下载 Linux 安装包](https://github.com/mini3535/x-download/releases/latest/download/x-download-linux.tar.gz) · [下载 SHA-256](https://github.com/mini3535/x-download/releases/latest/download/x-download-linux.tar.gz.sha256) · [离线安装](#offline) · [升级现有服务](#upgrade) · [维护和回退](#maintenance)

本指南面向管理员。服务器启用账号登录和成员隔离，成员使用浏览器访问站点即可。请先登录有仓库权限的 GitHub 账号下载安装文件。

<a id="online"></a>

## 从私有仓库直接安装

推荐 Ubuntu Server 24.04 LTS，入口也接受 Debian 12 和 13。需要正在运行的 systemd、x86_64 或 ARM64、系统 CPython 3.11–3.13、管理员权限和 `/var` 至少 4 GiB 可用空间。在线安装需要连接系统软件源与 PyPI，安装后解析媒体需要服务器可以访问目标平台。无需 Docker 或管理面板。

<a id="resources"></a>

### 小型服务器配置

- 少量成员偶尔解析和下载，建议从 **1 核、1 GiB 内存**起步。若经常同时预览、解析或与其他服务共用服务器，建议预留 2 GiB 或更多内存。安装时需在 /var 留出至少 4 GiB 磁盘空间，服务运行时剩余空间低于 3 GiB 会拒绝新建下载和录制任务。长时间录制还要考虑磁盘空间、带宽和流量费用。
- 全新安装时，服务使用一个 Uvicorn 进程和 SQLite。首次使用时加载对应解析库。全站同时录制 1 路，合并和图集打包共用 1 个工作线程，后台合并最多接纳 2 个任务（含排队），每个账号最多 1 个。普通预览和直传无需等待打包。登录验证依次处理，保留每次 64 MiB 的 Argon2 参数。
- systemd 在服务进程组用量超过 384 MiB 时加强内存回收，硬上限为 512 MiB，包含子进程和计入该组的文件缓存。超限可能导致进程被终止，重启后临时任务会丢失。可用下方命令检查实际占用和重启次数。

~~~bash
systemctl show xd-invite -p MemoryCurrent -p MemoryPeak -p MemoryHigh -p MemoryMax -p NRestarts
free -h
df -h /var/cache/xd-invite
~~~

在 Ubuntu 24.04.5 ARM64 测试机上分配 1 核、1 GiB 内存并关闭交换空间。三次启动后，应用进程空闲常驻内存中位数约 52 MiB，旧版 3ed5858 约 75 MiB。登录测试中进程峰值约 117 MiB。加载两个解析库后，用本地素材模拟一路录制并排队执行两次 FFmpeg 合并，同时验证另一位成员登录。该次测试没有内存不足或服务重启。实际用量随平台、码率、媒体大小和并发而变化，这些数据不代表公网容量保证。

从源码安装和离线安装使用相同的服务配置。拉取代码或重跑首次安装入口不会自动升级已安装服务。

### 第一次运行

先在服务器上安装 Git 并配置有权读取本私有仓库的 GitHub 账号。已配置 GitHub SSH 密钥的服务器可把第一行的地址改为 `git@github.com:mini3535/x-download.git`。不要将令牌写入命令、仓库地址或配置文件。克隆成功后，安装器不会再次请求 GitHub 授权。

有域名时，选一个独立子域名，将 A 记录指向服务器。设置了 AAAA 记录时，要确保 IPv6 也能到达该主机。开放 TCP 80 和 443，保留 SSH 管理入口。申请和续期证书时，公网必须能直接访问该域名的 HTTP-01 验证路径。安装器不会修改 DNS、云安全组或防火墙。切勿将 18113 暴露到公网。

~~~bash
git clone https://github.com/mini3535/x-download.git
cd x-download
sudo bash install-server.sh
~~~

如果已经装过服务，请按[升级现有服务](#upgrade)操作。拉取代码后，需要显式指定 `--upgrade` 才会更新运行中的程序。

- **输入域名**时只填主机名，例如 `video.example.com`。已有 `/etc/letsencrypt/live/域名/` 下的完整证书时自动复用。首次签发会询问联系邮箱并请你确认 [Let's Encrypt 订户协议](https://letsencrypt.org/repository/)。公开证书的域名会进入证书透明度日志。
- **直接回车**只启动本机服务。可按[下方第 4 步](#tunnel)用 SSH 隧道测试。以后可重新运行同一脚本添加域名。切换访问地址会重启应用，重启前请取回临时下载与录制文件，账号和密码会保留。
- **安装过程**会从锁文件下载并校验当前平台的 Python 依赖，安装独立虚拟环境，执行临时账号测试，启用 `xd-invite.service`。只复制运行所需文件，跳过本机配置、Cookie、下载目录和 Git 元数据。
- **域名接入**使用独立的 `/etc/nginx/conf.d/xd-invite.conf`。HTTP 验证目录为 `/var/www/xd-invite-acme`，其余 HTTP 请求重定向至 HTTPS。Certbot 管理的证书使用 `certbot.timer` 和专用续期钩子重载 Nginx。自行管理的证书仍需按原方式续期并重载。已有其他反向代理、使用自定义证书路径或仅支持 DNS-01 验证时，建议先用 `--local`，再[手动接入域名](#domain)。

### 验证并邀请成员

脚本从服务器本机验证 HTTPS 证书、登录页、未登录接口和就绪检查的访问范围。仍需在外部浏览器打开 `https://你的域名/login`，验证公网 DNS、防火墙及证书。成员无需服务器或 GitHub 账号。

~~~bash
sudo /opt/xd-invite/manage.sh check
sudo /opt/xd-invite/manage.sh invite alice --hours 24
~~~

请将 `alice` 换成成员的账号，使用 3–32 位小写字母、数字、点、短横线或下划线，以字母或数字开头。请私下发送包含 `#` 及后面内容的完整 HTTPS 邀请链接。成员首次访问时自行设置密码。没有默认账号或密码。

### 其他选项与重试

| 在仓库根目录按需执行 | 用途 |
|---|---|
| `bash install-server.sh --check` | 只读检查环境与文件，列出缺失的系统依赖 |
| `bash install-server.sh --check --domain video.example.com` | 同时检查域名在本机能否解析 |
| `sudo bash install-server.sh --local` | 仅安装或检查本机服务 |
| `sudo bash install-server.sh --domain video.example.com` | 指定域名安装或在本机模式下继续配置 HTTPS，会重启应用 |
| `bash install-server.sh --help` | 查看选项和非交互运行方式 |

如遇已占用的域名或现有站点文件，脚本会停止。HTTPS 未完成时，用 `sudo /opt/xd-invite/manage.sh check` 核对服务状态，检查域名、80 和 443 端口、`sudo nginx -t` 和 Certbot 日志。处理后重新运行安装入口。对已启用的 HTTPS 站点重复执行只检查状态，不重新安装、换域名或清空账号。升级或迁移前请先备份数据。

<a id="offline"></a>

## 备选方式 · 使用离线安装包

服务器不能访问 PyPI 时，可以使用随当前版本发布的安装包。安装系统软件仍需可用的软件源。以下第 1 至 5 步适用于离线包或手动配置。已通过上面的在线入口完成安装时，请跳至[维护和回退](#maintenance)。

下载 [x-download-linux.tar.gz](https://github.com/mini3535/x-download/releases/latest/download/x-download-linux.tar.gz) 和 [校验文件](https://github.com/mini3535/x-download/releases/latest/download/x-download-linux.tar.gz.sha256)。GitHub 自动生成的 Source code 缺少 `wheels/` 和 `SHA256SUMS`。以下 `install.sh` 命令在安装包解压后的目录中执行，请核对当前目录。

- **有域名**时完成第 1 至 3 步，接着按[第 5 步](#domain)配置 HTTPS。登录页和个人接口验证通过后再给成员签发邀请。
- **仅供自己测试**时完成第 1 至 4 步。第 4 步生成的本地地址只能通过 SSH 隧道在自己电脑上打开。
- 访问私有发布页需要仓库权限。可以在已登录 GitHub 的电脑上下载，再上传到 Linux 服务器。成员只需获得站点邀请，无需仓库权限。

## 1　先检查服务器版本

在已经登录的 Linux 终端运行以下只读命令。

~~~bash
cat /etc/os-release | head -5
uname -m
python3 --version
ps -p 1 -o comm=
df -h /var /opt
~~~

若系统为 Ubuntu 22.04 且只有 Python 3.10，先不要安装。Alpine、CentOS 7、没有 systemd 的容器也不在此包的目标环境内。系统不同，请先根据发行版调整安装步骤。不要将密码、密钥、Cookie 或邀请链接贴到聊天中。

## 2　在 Mac 上传压缩包

下载压缩包和同名的 .sha256 文件到同一个目录，在该目录打开终端。把示例中的 USER@HOST 换成实际登录地址或你已配置的 SSH 别名。

~~~bash
shasum -a 256 -c x-download-linux.tar.gz.sha256
scp x-download-linux.tar.gz x-download-linux.tar.gz.sha256 USER@HOST:~/
ssh USER@HOST
~~~

若 SSH 使用自定义端口，可在 scp 命令中用大写 -P 指定，在 ssh 中用小写 -p 指定。先确认 SSH 连接的主机身份，保持默认的主机密钥校验。

## 3　在 Linux 首次安装

以下命令适用于 Ubuntu 24.04 和 Debian 12 / 13，假设登录用户有 sudo 权限。安装包会解压到新的临时目录，避免覆盖同名文件。先确认外部校验成功。

~~~bash
cd "$HOME"
sha256sum -c x-download-linux.tar.gz.sha256 && \
  unpack=$(mktemp -d) && \
  tar -xzf x-download-linux.tar.gz -C "$unpack" && \
  cd "$unpack/x-download-linux"
~~~

检查当前目录中有 install.sh 和 SHA256SUMS。若校验失败，请重新传输，切勿运行安装脚本。

~~~bash
sudo apt-get update
sudo apt-get install -y --no-install-recommends python3 python3-venv ffmpeg curl ca-certificates
bash install.sh --check
~~~

仅在检查成功后执行安装。脚本创建无登录权限的服务用户 xd-invite，将程序和独立虚拟环境安装在 /opt/xd-invite，注册并启用 xd-invite.service。它不会改动防火墙、Nginx、域名、现有站点或其它应用。检查模式不安装软件。安装成功后保留原始压缩包，供以后参考。

~~~bash
sudo bash install.sh --install
sudo /opt/xd-invite/manage.sh check
~~~

有域名时请先完成[第 5 步](#domain)。仅需自己通过 SSH 隧道测试时，可在服务器上生成临时邀请。

~~~bash
sudo /opt/xd-invite/manage.sh invite alice --hours 24
~~~

把 alice 换成实际账号。账号为 3–32 位，使用小写英文字母、数字、点、短横线和下划线，以字母或数字开头。没有默认账号或密码。邀请链接只能用一次，重新签发会使旧链接失效。请只私下交给对应的人，勿截图或转发到群里。

<a id="tunnel"></a>

## 4　可选的 SSH 隧道测试

服务仅监听服务器上的 127.0.0.1:18113。不要在云安全组或防火墙开放 18113。在 Mac 终端或已安装 OpenSSH 客户端的 Windows PowerShell 中新开窗口，保持下面的 SSH 隧道运行。

~~~bash
ssh -o ExitOnForwardFailure=yes -N -L 127.0.0.1:18113:127.0.0.1:18113 USER@HOST
~~~

复制 Linux 终端打印的完整邀请链接到本机浏览器，保留 # 及后面的内容。按照页面提示设置 12–128 个字符的密码。激活后可从 http://127.0.0.1:18113/ 登录。不要把地址改成 localhost 或服务器 IP。测试完成后在运行隧道的终端按 Ctrl+C 即可关闭隧道，服务器服务仍运行。

<a id="domain"></a>

## 5　给受邀用户开放 HTTPS

### 准备域名与证书

1. 选一个独立子域名，例如 `video.example.com`。将它的 A 记录指向服务器公网 IPv4 地址。只有配置了 IPv6 监听和连通性时才添加 AAAA 记录。若使用 DNS 代理，先核对代理的 HTTPS 回源方式和媒体传输限制。
2. 允许用户访问 TCP 443，保留管理员 SSH。服务端口 `18113` 只在本机监听。使用 HTTP-01 验证证书时，需要让验证服务能从公网访问 TCP 80 上的验证文件，续期也需要该路径。
3. 如果已有可用的 Nginx 和证书，直接进入下一节。以下命令仅适用于全新的 Ubuntu 或 Debian 主机，且默认 Nginx 站点通过 `/var/www/html` 提供该域名的 HTTP 文件。已有网站时请使用现有证书管理流程，避免更改其他站点。无法开放 80 时，可以使用 DNS 服务商支持的 DNS-01 方式签发和续期。

~~~bash
SITE=video.example.com
getent ahostsv4 "$SITE"
sudo apt-get install -y nginx certbot
sudo nginx -t && sudo systemctl enable --now nginx
sudo certbot certonly --webroot -w /var/www/html -d "$SITE"
sudo certbot certificates
~~~

运行前请把 `video.example.com` 换成自己的子域名。核对证书实际路径。使用 Certbot 时，确认自动续期任务已启用，续期成功后应检查并重载 Nginx。可以用 `sudo certbot renew --dry-run --cert-name "$SITE"` 测试续期，若证书名称不同，请使用 `certbot certificates` 中的名称。

### 生成并启用站点配置

请使用独立域名、有效证书和已配置的 Nginx。建议在专用虚拟机或独立网络运行，限制访问服务器内网、云元数据和管理网络，配置存储配额和流量告警。确保系统和媒体依赖更新，核实上游项目和第三方服务允许的使用范围。此包供受信任的小组试用，未做公网压力测试。

以下示例假设域名已经正确解析，Nginx 已启用 /etc/nginx/conf.d/*.conf，并已存在 /etc/letsencrypt/live/域名/fullchain.pem 和 privkey.pem。若证书位置不同，先调整生成的站点配置。域名以实际值替换，使用小写，不带协议、路径或端口。先确认没有其它站点占用该域名。

~~~bash
SITE=video.example.com
sudo /opt/xd-invite/manage.sh nginx "$SITE" > "$HOME/xd-invite-nginx.txt"
cat "$HOME/xd-invite-nginx.txt"
~~~

核对域名和证书路径后再运行下方命令。切换站点会重启服务，先取回需要保留的文件。配置按新文件写入，已存在的站点文件不会被覆盖。

~~~bash
sudo test ! -e /etc/nginx/conf.d/xd-invite.conf && sudo test ! -L /etc/nginx/conf.d/xd-invite.conf && \
  sudo install -m 0644 "$HOME/xd-invite-nginx.txt" /etc/nginx/conf.d/xd-invite.conf && \
  sudo nginx -t && \
  sudo /opt/xd-invite/manage.sh origin "$SITE" && \
  sudo systemctl reload nginx
~~~

若 Nginx 测试失败，不应重载。把本次新建的配置文件移到 conf.d 之外，再检查证书和原站点。若重载失败，先恢复本地模式，再处理 Nginx。需要公网访问时只允许所需 HTTPS 入口，保留管理用 SSH。该模板不自动签发或续期证书，不处理 80 端口，也不会自行启用 IPv6。若 DNS 设了 AAAA 记录，需相应配置 IPv6 监听与防火墙。

~~~bash
sudo /opt/xd-invite/manage.sh check
curl -fsS -o /dev/null -w '%{http_code}\n' "https://$SITE/login"
curl -sS -o /dev/null -w '%{http_code}\n' "https://$SITE/api/me"
~~~

预期登录页面为 200，未登录的个人接口为 401。确认浏览器访问 `https://你的域名/login` 时证书有效，再在服务器上为每人签发一次性邀请。

~~~bash
sudo /opt/xd-invite/manage.sh invite alice --hours 12
~~~

核对链接以自己的 `https://` 域名开头。请私下发送完整链接，保留 `#` 及后面的内容。成员首次打开后自行设置 12–128 个字符的密码。已激活的账号直接登录即可。正式发放邀请前，建议用两个测试账号在不同浏览器中验证各自的下载和录制任务。成员无需 Linux 或 SSH 账号。

<a id="upgrade"></a>

## 升级现有服务

适用于已正常运行的兼容安装，包括从 v0.5.0 升级到 v0.6.0。升级会短暂重启服务，请先结束录制，取回临时文件，备份账号数据库和站点配置，并在 `/opt` 留出至少 1 GiB 可用空间。以下两种方式任选其一。

**从 GitHub 升级**，在仓库的 `main` 分支根目录执行，先确认没有未提交的修改。

~~~bash
git pull --ff-only origin main && sudo bash install-server.sh --upgrade
~~~

**从离线包升级**，按第 2、3 步上传、校验并解压新版安装包，在新解压的 `x-download-linux` 目录中执行以下命令。跳过首次安装专用的 `--check` 和 `--install`。

~~~bash
sudo bash install.sh --upgrade
~~~

升级后运行 `sudo /opt/xd-invite/manage.sh check`，刷新网页核对版本号。安装器保留账号、登录状态和域名配置，把旧程序留在 `/opt/xd-invite.backup-*`。新服务启动检查失败时会尝试恢复原程序。程序文件相同则无需重启。若提示依赖、账号模块或服务配置有差异，请先核对差异并安排迁移。

<a id="maintenance"></a>

## 6　维护和回退

~~~bash
sudo /opt/xd-invite/manage.sh check
sudo /opt/xd-invite/manage.sh smoke
sudo /opt/xd-invite/manage.sh list
sudo /opt/xd-invite/manage.sh disable alice
sudo /opt/xd-invite/manage.sh enable alice
sudo /opt/xd-invite/manage.sh reset alice --hours 1
sudo systemctl status xd-invite --no-pager
sudo journalctl -u xd-invite -n 60 --no-pager
~~~

各命令按需单独执行。check 检查正在运行的服务。smoke 启动新的本地临时进程，使用随机测试账号验证激活、登录及停用，结束后清理测试数据，不改动真实账号。停用会撤销该账号的邀请及登录状态，正在传输的响应可能继续，后台每分钟检查一次需停止的录制。启用后须重新登录。reset 立即注销全部设备并使旧密码失效，只用于已激活账号。未激活或重置链接过期时，重新执行 invite。登录状态默认有效 12 小时，每账号最多 5 个会话。

如需撤下外部访问，先移走本次创建的独立反向代理配置并检查 Nginx，再切换本地模式。在线入口的站点文件也负责 HTTP-01 续期验证，撤下后请另行安排证书续期。以下第一行仅在确认目标文件是此次创建的、且备份路径未被占用时执行。

~~~bash
sudo mv -n /etc/nginx/conf.d/xd-invite.conf /etc/xd-invite/nginx.disabled
sudo nginx -t && sudo systemctl reload nginx
sudo /opt/xd-invite/manage.sh origin local
~~~

需要完全停止时运行 sudo systemctl disable --now xd-invite。恢复时运行 sudo systemctl enable --now xd-invite。账号数据库位于 /var/lib/xd-invite/accounts.sqlite3，配置位于 /etc/xd-invite/site.env。备份前先停服务，妥善保护数据库和备份。不要在已安装目录重跑离线包的首次安装程序，升级前应另行备份并迁移。

## 7　功能和限制

- **每个账号**可以同时录制 1 路直播、处理 1 个后台合并任务。全站同时可录制 1 路。单次录制上限 60 分钟或 1 GiB，先达到哪项就停止。合并文件、图集和直接下载提供单次大小限制，预览、分段请求和外部直链不计入统一的流量配额。
- **临时文件**在完整取回后会清理。未取回的后台合并任务约 1 小时后清理，已结束的录制约 12 小时后清理。重启服务会清空临时任务和缓存，请提前取回文件。账号保留。任务状态在单个进程内管理，不能增加 Uvicorn worker 数量。
- **支持范围**为允许列表内的公开作品和直播间页面，限制直接输入任意媒体直链。服务器不读取本机个人 Cookie，不附带 DouK 扩展，抖音作品通过 yt-dlp 尝试解析。部分平台、地区或需要登录的内容可能不可用。微信视频号默认关闭第三方回退，微信官方未返回媒体时可能只有预览入口。TikTok、X 等平台的公开链接或作品编号可能交由第三方服务处理，封面可能来自外部站点。仅提交有权保存和使用的公开内容。
- **部署范围**为单台服务器上使用 systemd 全新安装或兼容升级。机房到第三方媒体站点的连接需要在目标服务器上验证。正式开放前请在目标机用授权样例完成解析、预览、下载和录制检查。

原始项目为 Angasky/x-download。上游和第三方组件的权利归各自权利人所有。播放器许可文件位于 web/assets/players，Python 依赖的发行元数据与许可文件位于各自的 wheel 内。请勿将含上游代码的安装包公开再分发，除非已确认相关授权。
