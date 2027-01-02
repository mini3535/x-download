# 自托管直播工作台

直播工作台在运行 x-download 的电脑或服务器上解析直播源、生成预览、录制、归档和转推。平台直播使用本地 Streamlink / yt-dlp 适配器；OBS 推入使用本机 MediaMTX；录制及转推使用本机 FFmpeg。本集成不包含云端解析服务，也不依赖托管媒体中转平台。

安装依赖时会访问软件发布源；拉取平台直播、连接远程 OBS、向配置的目标转推时，网络连接由自有服务发起。浏览器负责操作界面，关闭浏览器不会把正在运行的任务迁移到浏览器所在电脑。

## 安装 MediaMTX

先完成 x-download 的常规安装，使用运行应用的同一账号、Python 环境及数据目录环境变量。在仓库目录执行：

~~~sh
python3 scripts/install-mediamtx.py
~~~

已有项目虚拟环境时可用：

~~~sh
.venv/bin/python scripts/install-mediamtx.py
~~~

Windows 对应命令：

~~~powershell
.\.venv\Scripts\python.exe scripts\install-mediamtx.py
~~~

安装器从官方 bluenviron/mediamtx GitHub Releases 解析稳定版本，下载匹配操作系统和架构的归档及同版本的官方 checksum 清单。清单必须包含所选归档的精确文件名；SHA-256 验证通过后才替换可执行文件。安装器不安装上游默认开放的媒体配置。

默认安装到应用的可写 DATA_ROOT/bin，与直播间状态目录无关。正常安装无需设置 XDOWNLOAD_MEDIAMTX_BIN。安装完成后重启 x-download，在直播工作台查看 MediaMTX 状态。

| 运行方式 | DATA_ROOT 与默认二进制目录 |
| --- | --- |
| 源码运行，包括常规 Linux 服务 | DATA_ROOT 为仓库根目录，二进制位于 bin/mediamtx；Windows 为 bin/mediamtx.exe |
| macOS 打包应用 | ~/Library/Application Support/x-download/bin/mediamtx |
| Windows 打包应用 | %LOCALAPPDATA%\x-download\bin\mediamtx.exe |
| 打包模式指定数据目录 | XDOWNLOAD_BUNDLED=1 时，XDOWNLOAD_USER_DATA 指定的目录下的 bin/ |

为打包应用补装时，安装进程须与应用使用相同的打包模式和数据目录。例如从源码目录为当前账号的打包应用安装：

~~~sh
XDOWNLOAD_BUNDLED=1 .venv/bin/python scripts/install-mediamtx.py
~~~

XDOWNLOAD_USER_DATA 当前由 backend.paths 在打包模式下读取；仅在源码模式设置该变量不会改变 DATA_ROOT。安装到源码 DATA_ROOT/bin 时，安装器会在该运行目录生成 .gitignore，排除二进制、临时归档和该忽略文件本身，避免出现二进制 Git 变更。

服务按以下顺序寻找可执行文件：XDOWNLOAD_MEDIAMTX_BIN 显式路径、DATA_ROOT/bin、打包资源旁的 ROOT.parent/bin、ROOT/bin、PATH，最后兼容服务状态根目录下的 bin。无效的显式覆盖会报错，不会静默使用其它位置的二进制。

自定义安装位置需要在启动应用时同时配置完整路径：

~~~sh
python3 scripts/install-mediamtx.py --dest /opt/x-download-tools
export XDOWNLOAD_MEDIAMTX_BIN=/opt/x-download-tools/mediamtx
~~~

可用 --version v1.23.0 固定已验证版本；--platform 和 --arch 用于选择官方提供的其它目标归档。不存在的官方架构组合会直接报错，不会改用非官方镜像。自定义 --dest 指向源码目录的其它位置时，由操作者管理该目录的 Git 忽略规则。

## 默认端口与环境变量

| 用途 | 默认地址 | 配置方式 |
| --- | --- | --- |
| 本机 x-download 网页及 API | http://127.0.0.1:18111 | XDOWNLOAD_PORT，或应用监听配置 |
| 服务器会员站本机 API | http://127.0.0.1:18113 | XDOWNLOAD_LOCAL_PORT；公网入口由部署中的 HTTPS / 反向代理配置决定 |
| OBS 推入 MediaMTX | 0.0.0.0:1935，RTMP / TCP | XDOWNLOAD_RTMP_ADDRESS |
| MediaMTX 内部 HLS | 127.0.0.1:18888，HTTP / TCP | XDOWNLOAD_HLS_ADDRESS，仅支持 127.0.0.1 上的端口 |
| OBS 远程控制 | 示例 ws://127.0.0.1:4455 | 在 OBS 配置中填写实际 WebSocket 地址及密码 |

| 环境变量 | 含义 |
| --- | --- |
| XDOWNLOAD_MEDIAMTX_BIN | 手动指定 MediaMTX 可执行文件；默认安装无需设置。建议使用绝对路径 |
| XDOWNLOAD_RTMP_ADDRESS | MediaMTX 的 RTMP 监听地址，如 0.0.0.0:21935 |
| XDOWNLOAD_HLS_ADDRESS | 内部 HLS 地址，如 127.0.0.1:28888；后端读取端口随配置一起更新 |
| XDOWNLOAD_RTMP_PUBLIC_HOST | 在界面生成推流地址时使用的外部主机名或 IP；不填时取当前网页入口主机名，RTMP 端口取监听配置 |
| XDOWNLOAD_LIVE_STATE | 直播工作台状态、预览和回放的存放根目录。默认本机为 DATA_ROOT/live-data，会员站为账号状态目录下的 live-workspace |
| XDOWNLOAD_BUNDLED / XDOWNLOAD_USER_DATA | 与应用一致的打包模式和可写数据目录；同时决定安装器与服务使用的 DATA_ROOT |
| XDOWNLOAD_LIVE_AUTH_ORIGIN | 本机 manager 未显式指定认证入口时的覆盖值；会员站显式使用 http://127.0.0.1:XDOWNLOAD_LOCAL_PORT，不使用此覆盖 |
| XDOWNLOAD_OBS_HOSTS | 会员站允许远程控制的 OBS 主机名或 IP，英文逗号分隔，无协议和端口 |
| XDOWNLOAD_LIVE_RELAY_HOSTS | 会员站允许作为内网 RTMP(S) 转推目标的主机名或 IP，英文逗号分隔 |

修改端口或白名单后重启整个 x-download 服务。远程 OBS 推入时，其电脑需要能够连接服务端的 RTMP 端口；内部 HLS 继续保持 loopback。控制 API、metrics、pprof、WebRTC、SRT、RTSP、MoQ、MediaMTX Web UI 和独立 playback 服务均关闭。

## OBS 推入与私有播放地址

1. 在直播工作台添加「OBS 推入」直播间，开启监控；需要保存回放时同时开启录制。
2. 在该直播间的「访问与复制」中复制「OBS 推流服务器」和「OBS 推流密钥」。将两项分别填入 OBS 的自定义推流设置，密钥中的查询参数须完整保留。
3. OBS 开始推流后，在工作台打开预览。需要其它播放器或 OBS 拉取预览时，复制同一窗口中的「HLS 播放地址」。

地址形态如下，尖括号内容由服务生成：

~~~text
推流服务器：rtmp://<服务端主机>:1935/live
推流密钥：<room_id>?user=publish-<room_id>&pass=<publish_token>
完整推流：rtmp://<服务端主机>:1935/live/<room_id>?user=publish-<room_id>&pass=<publish_token>
私有播放：https://<网页入口>/api/live/play/<room_id>/<play_token>/index.m3u8
~~~

发布与播放使用不同的房间凭据。私有播放地址本身包含访问凭据，持有完整地址的播放器可以在对应账号仍有效时读取该直播；管理、录制控制和回放文件仍受账号权限校验。监控未开启或直播尚未就绪时，播放入口会报告尚未就绪。

127.0.0.1:18888 是后端读取 MediaMTX 的内部地址，不是界面提供的私有播放入口。内部读取使用独立随机 Basic 用户名和密码，保存在直播状态根目录 ingest/config/live-ingest/reader.json，文件权限为 0600；不通过状态 API 返回。MediaMTX 的发布和读取均调用后端 /api/live/ingest/auth?key=<内部随机值>，不排除匿名读取。会员站仅向 loopback 且带正确内部 secret 的认证请求放行。

实际运行配置由 IngestService 在私有状态目录生成；deploy/mediamtx.example.yml 仅供核对配置结构。不要用独立启动的匿名 MediaMTX 替代工作台管理的进程。

## 连续录制、分段与资源容量

录制分段（秒）设为 0，表示本次录制连续写入一个 MKV，不按固定录制时长主动切分。停止录制、断流、重连或服务重启仍可能结束当前文件，并在后续录制中建立新文件。连续文件关闭后才进入回放归档。设置正数时，关闭的分段会陆续进入回放库；直接复制编码时按源视频可用关键帧切分，分段长度可能偏离填写秒数。

回放保留（天）设为 0，表示不按保留天数自动过期；正数表示按对应直播间的保留策略清理。

新直播工作台不设置直播间数量、同时监控/录制/转推路数、总录制时长或单个录制文件大小的业务上限。这不表示物理资源无限：实际容量取决于 CPU、内存、磁盘、文件系统、网络、FFmpeg / OBS 能力及源站状态。转码兼容模式会增加计算消耗；账号被禁用或会员到期仍会停止对应用户的任务。

转推目标通过逐项保存、修改和删除维护，界面不会一次提交完整目标列表，因此目标总数不受单个 JSON 请求大小约束。文件推流同样按目标分别创建任务。文件上传采用最多 4 MiB 一块的续传协议，总文件大小由实际磁盘空间决定；暂停后可在当前页面继续，刷新页面后需重新选择文件。上传完成后先检查容器签名并进行实际解码校验，再加入回放库；媒体解码固定输入格式并限制协议，拒绝伪装成视频文件的播放列表。

本页描述的是 /api/live/workspace 及其直播间、回放和转推管理。旧临时录制接口 /api/live/recordings 的限制不应套用到新工作台。

## OBS 远程控制与 localhost

OBS 推流服务器填写的是 OBS 发送媒体的目的端；「OBS 远程控制」中填写的是自有服务连接 OBS 的 obs-websocket 地址。两者的主机与端口分别配置。

服务部署在服务器、浏览器打开在笔记本时，OBS 远程控制地址 ws://localhost:4455 指向服务器上的 OBS。要控制笔记本的 OBS，须填写服务器能连接的笔记本地址，并在 OBS 中启用对应 WebSocket 服务和密码。浏览器在哪台电脑打开不会改变连接发起位置。反过来，在 OBS 推流设置中填写 localhost，指的是运行 OBS 的电脑自身。

会员站默认不放行任何 OBS 主机，包括 localhost。管理员须在服务环境配置准确的目标主机，例如：

~~~sh
XDOWNLOAD_OBS_HOSTS=192.168.1.20,obs.example.test
~~~

白名单匹配配置 URL 中的主机名或 IP；不同写法需要分别配置。服务启动时会解析这些主机，为已配置的 OBS 连接放行内部组件访问。配置白名单不会取消平台直播和其它公开媒体 URL 的校验。内网转推目标使用单独的 XDOWNLOAD_LIVE_RELAY_HOSTS。

工作台提供查询 OBS 状态、开始/停止直播、开始/停止录制和设置直播媒体源。保存连接配置只代表保存成功；应使用「查询状态」确认连接，执行操作后再核对 OBS 返回的真实状态。

## 验证范围

组件已在 macOS ARM64 上使用官方 MediaMTX v1.23.0 完成归档 checksum 校验、可执行版本查询、真实 RTMP 推入、HLS 读取和认证 callback 验证；错误发布 token、匿名读取和错误 Basic 凭据均受到拒绝。自动化测试还覆盖默认安装与嵌套状态目录之间的路径契约、可写打包数据目录、包内二进制发现、Git 忽略行为和子进程关闭。

本轮已在本机完成真实完整媒体链验收：自有 RTMP 输入、私有稳定 HLS 解码、独立直播转推、分段录制、归档 MP4 解码、重复下载与 Range、回放循环推流、断流后同地址恢复、停止监控后归档。真实会员站进程还验证了两个实际账号登录、永久会员管理员录播、外部播放器持播放凭据访问、管理与回放的账号隔离。验收全部使用本机合成测试画面和数字静音。内部 HLS 直接连接本机服务，不读取环境代理或携带平台 Cookie。

Linux / Windows 的官方资产选择、架构映射、ZIP / tar 提取及校验由自动化用例覆盖；这些用例不等同于在对应系统运行过正式安装包。真实平台直播间、真实 OBS 桌面、跨机器网络、防火墙、证书和长期多路录制仍须在目标部署环境验收。组件测试通过不代表这些外部条件已完成验证。

运行聚焦测试：

~~~sh
.venv/bin/python -m unittest discover -s tests -p test_live_ingest.py -v
~~~

真实媒体组件测试默认跳过；将 XDOWNLOAD_TEST_MEDIAMTX_BIN 设为已校验的 MediaMTX 完整路径后重新执行上述命令即可启用。该测试还需要 FFmpeg，会使用独立 loopback 端口和合成测试画面，不调用生产平台或远程 OBS。
