# 使用 x-download

[首页与下载](../README.md) · [从源码启动](setup.md) · [常见问题](#faq)

## 保存作品

选择「作品解析」，粘贴公开作品链接，点击「开始解析」。选择清晰度后可先预览再下载，图集可打包保存。分轨视频会显示进度、速度和合并状态。普通文件由浏览器保存。可用清晰度、音轨和作者资料取决于平台返回的内容。

支持微信视频号、抖音、快手、TikTok、YouTube、哔哩哔哩、X 等平台。部分公开链接或作品编号可能交由第三方解析，请只提交有权使用的公开内容。地址过期时可重新解析。

### 微信视频号作品

在「作品解析」中贴入 `https://weixin.qq.com/sph/…` 或微信官方预览长链，点「开始解析」。默认优先 H.264，设备支持时也可切换 H.265。预览、直链和下载会同步切换，不需要 ffmpeg。媒体地址可能过期，失效时请重新解析分享链接。

程序先读取微信公开预览信息。若没有可用视频，默认会将规范化的公开短链发送给第三方秋源图（`ynvan.com/api/parse`），不附带原链接的查询参数、登录信息或 Cookie。只接受符合腾讯域名和 MP4 文件头检查的媒体地址。第三方服务可能变化或暂时不可用，此时会保留可用的作品信息与微信官方预览入口。

从源码启动且希望仅使用微信预览时，先停止已有服务，再运行 `XDOWNLOAD_WECHAT_PUBLIC=0 ./start.command`（macOS），或在启动前设置同名环境变量。关闭后部分作品可能只显示信息。

## 直播预览和录制

选择「直播解析」，粘贴直播间页面链接或含单个链接的手机分享文案，选择线路和画质后预览。点击录制后保持服务运行，在录制卡片中停止并取回文件。刷新页面可恢复任务卡片，重启服务会中断任务。

- 在电脑上使用时，还能输入支持的 M3U8 或 FLV 直播流，最多同时录制两路。Mac 应用的录制文件保存在菜单栏 **X → 打开数据目录 → download/live/**。
- 使用服务器时，需要先登录，只支持已开放平台的公开页面。每个账号的任务单独显示，全站同时可录制一路，单次最多 60 分钟或 1 GiB。请及时下载文件，详见 [服务器说明](../deploy/linux/README.md)。

## 本机设置

Mac 应用可从菜单栏 **X → 配置 Cookie…** 打开设置，源码启动时可用 [重新配置命令](setup.md)。只在自己的电脑上配置。配置文件包含敏感登录信息，请勿分享或上传。服务器不会使用你的本机配置。使用第三方平台仍需满足相应的访问条件。

<a id="faq"></a>

## 常见问题

<details>
<summary><b>YouTube 提示“确认你不是机器人”</b></summary>

先在浏览器确认账号和网络可以正常观看该内容，再检查本机配置并重启服务。平台仍可能限制部分内容。

</details>

<details>
<summary><b>抖音解析失败或 Cookie 失效</b></summary>

确认浏览器能够正常访问抖音，再检查本机设置。Mac 应用可从菜单栏 X 打开配置，使用源码时请参阅 [启动说明](setup.md)。

</details>

<details>
<summary><b>页面出现 CSS 404</b></summary>

`/css/modules/laydate/`、`/css/modules/layer/`、`/.well-known/appspecific/` 等请求通常来自浏览器扩展或开发者工具探测，不是 x-download 页面依赖。

</details>

<details>
<summary><b>Windows 出现 WinError 10054</b></summary>

通常是浏览器主动中断媒体或探测连接造成的连接重置。服务已过滤这种已知噪声，健康检查正常时不表示服务崩溃。

</details>

<details>
<summary><b>哔哩哔哩能显示信息，但视频不能播放或下载</b></summary>

哔哩哔哩的视频地址需要正确的 `Referer`，并且常以 DASH 形式分别提供视频轨和音频轨。x-download 会保留 yt-dlp 提取的安全请求头、转发 Range 请求，并在下载所选清晰度时自动调用 ffmpeg 合并音视频。处理期间网页右侧会显示实时下载与合并进度，请确认健康检查中的 ffmpeg 状态为可用。

</details>

<details>
<summary><b>高分辨率视频没有声音</b></summary>

部分网站把视频和音频分开提供。选择带有“下载自动合并音频”提示的清晰度后，x-download 会在下载时调用 yt-dlp 与 ffmpeg 合并；网页预览仍可能只播放视频轨。

</details>

<details>
<summary><b>页面仍然显示旧样式</b></summary>

重启应用或服务，再刷新浏览器。Mac 可按 **⌘ + Shift + R**，Windows 可按 **Ctrl + F5**。

</details>

## 使用范围

- 仅解析和下载你有权访问、保存和使用的内容。
- 遵守目标平台条款和适用法律。
- Cookie 文件等同于登录凭证，不要发送给他人、上传网盘、提交到 Git 或粘贴到公开 Issue。
- 不要使用主账号进行高频、自动化或批量下载。
- `config/cookies.yaml`、`config/ytdlp_cookies.txt`、`.venv/` 和 `vendor/` 不应提交。

DouK-Downloader 使用 [GPL-3.0](https://github.com/JoeanAmier/TikTokDownloader/blob/master/license)，yt-dlp 使用 [Unlicense](https://github.com/yt-dlp/yt-dlp/blob/master/LICENSE)。

## 来源与维护

本项目基于 Angasky 的 x-download 进行二次开发，现由 mini3535 独立维护。原有代码、图标和第三方组件的权利归各自权利人所有。此仓库仅供私有使用。
