# x-download 邀请版 · 纯 Linux 安装指南

本包用于少量受邀用户测试。优先使用 Ubuntu Server 24.04 LTS，其他使用 systemd 的 Debian 12 / 13 可先运行检查。使用 glibc 的 x86_64 或 ARM64（aarch64），普通 CPython 3.11、3.12 或 3.13。拿到完整安装包后，服务器无需 Docker、管理面板、GitHub 登录或 PyPI 网络访问。安装系统软件仍需要可用的软件源。已有同名服务、用户或数据时，安装程序会退出。

## 先选择安装路径

从[私有预发布页](https://github.com/mini3535/x-download/releases/tag/v0.3.0-invite.1)的 **Assets** 下载 `x-download-linux.tar.gz` 和 `x-download-linux.tar.gz.sha256`。GitHub 自动生成的 Source code 缺少 `wheels/` 和 `SHA256SUMS`。请在完整安装包解压后的目录里执行脚本。仓库根目录的安装器只用于单机版。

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

## 4　可选的 SSH 隧道测试

服务仅监听服务器上的 127.0.0.1:18113。不要在云安全组或防火墙开放 18113。在 Mac 新开终端，保持下面的 SSH 隧道运行。

~~~bash
ssh -o ExitOnForwardFailure=yes -N -L 127.0.0.1:18113:127.0.0.1:18113 USER@HOST
~~~

复制 Linux 终端打印的完整邀请链接到 Mac 浏览器，保留 # 及后面的内容。按照页面提示设置 12–128 个字符的密码。激活后可从 http://127.0.0.1:18113/ 登录。不要把地址改成 localhost 或服务器 IP。测试完成后在运行隧道的终端按 Ctrl+C 即可关闭隧道，服务器服务仍运行。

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

如需撤下外部访问，先移走本次创建的独立反向代理配置并检查 Nginx，再切换本地模式。以下第一行仅在确认目标文件是此次创建的、且备份路径未被占用时执行。

~~~bash
sudo mv -n /etc/nginx/conf.d/xd-invite.conf /etc/xd-invite/nginx.disabled
sudo nginx -t && sudo systemctl reload nginx
sudo /opt/xd-invite/manage.sh origin local
~~~

需要完全停止时运行 sudo systemctl disable --now xd-invite。恢复时运行 sudo systemctl enable --now xd-invite。账号数据库位于 /var/lib/xd-invite/accounts.sqlite3，配置位于 /etc/xd-invite/site.env。备份前先停服务，妥善保护数据库和备份。不要在已安装目录重跑首次安装程序，升级前应另行备份并迁移。

## 7　功能和限制

- **每个账号**可以同时录制 1 路直播、处理 1 个后台合并任务。全站最多同时录制 2 路。单次录制上限 60 分钟或 1 GiB，先达到哪项就停止。合并文件、图集和直接下载提供单次大小限制，预览、分段请求和外部直链不计入统一的流量配额。
- **临时文件**在完整取回后会清理。未取回的后台合并任务约 1 小时后清理，已结束的录制约 12 小时后清理。重启服务会清空临时任务和缓存，请提前取回文件。账号保留。任务状态在单个进程内管理，不能增加 Uvicorn worker 数量。
- **支持范围**为允许列表内的公开作品和直播间页面，限制直接输入任意媒体直链。邀请版不使用单机版个人 Cookie，不附带 DouK 扩展，抖音作品通过 yt-dlp 尝试解析。部分平台、地区或需要登录的内容可能不可用。微信视频号默认关闭第三方回退，微信官方未返回媒体时可能只有预览入口。TikTok、X 等平台的公开链接或作品编号可能交由第三方服务处理，封面可能来自外部站点。仅提交有权保存和使用的公开内容。
- **部署范围**为全新、单机、systemd 安装。机房到第三方媒体站点的连接需要在目标服务器上验证。正式开放前请在目标机用授权样例完成解析、预览、下载和录制检查。

本包基于 mini3535/x-download 的 7d3f0e6 快照开发。原始项目为 Angasky/x-download。上游和第三方组件的权利归各自权利人所有。播放器许可文件位于 web/assets/players，Python 依赖的发行元数据与许可文件位于各自的 wheel 内。请勿将含上游代码的安装包公开再分发，除非已确认相关授权。

## 8　交付前验证

已经在独立的 Ubuntu 24.04.5 LTS ARM64 虚拟机上完成安装，验证了 systemd 服务启动与开机启用、临时账号激活与停用、重启后账号保留、Nginx 配置检查、测试证书下的 HTTPS 登录页和恢复本地访问。x86_64 未做整机启动验证。

- 原有 61 项和新增 17 项测试均通过。使用临时账号和模拟媒体，覆盖登录、隔离、任务取回及过期清理。
- 浏览器以 1320 和 390 像素两种窗口宽度验证过邀请激活、退出、重新登录和播放器脚本加载。
- 39 个 Python 依赖固定版本，包含 66 个跨架构与 Python 版本的 wheel 文件。已检查哈希，并对 x86_64 和 aarch64 的 Python 3.11、3.12、3.13 进行离线依赖解析。
- 虚拟机使用测试证书。实际域名解析、证书签发、自动续期和公网访问需在目标环境验证。

压缩包 SHA-256 为

~~~text
8aa3c7ab62d7aeae8141ff5e5ab41b1825a4daca6ed9c72f454fc2dd64dd09ba
~~~
