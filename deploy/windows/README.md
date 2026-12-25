# 在 Windows 安装 x-download

[下载 Windows 安装程序](https://github.com/mini3535/x-download/releases/latest/download/x-download-windows.exe) · [下载 SHA-256](https://github.com/mini3535/x-download/releases/latest/download/x-download-windows.exe.sha256)

适用于 Windows 10（系统内部版本 19041 或更高）和 Windows 11 的 x64 电脑。请先登录有权访问私有仓库的 GitHub 账号。下载页出现 404 时请检查账号和仓库权限。

1. 双击 `x-download-windows.exe`，按向导安装到当前用户的程序目录。无需单独安装 Python、Git 或 FFmpeg。
2. 在桌面或开始菜单打开 **x-download**。应用使用系统的 Microsoft Edge WebView2 组件在独立窗口里显示界面。缺少组件时，按提示从[微软官网](https://developer.microsoft.com/microsoft-edge/webview2/)安装 WebView2 Runtime，然后重新打开应用。
3. 粘贴链接并解析，点击下载后在「保存文件」窗口选择目录和文件名。等待底部显示「已保存」再退出。

## 校验安装程序

安装包尚未做商业代码签名，Windows 可能显示发布者未知。请先核实下载来源，将安装程序与同名的 `.sha256` 文件放在同一目录，在该目录打开 PowerShell，执行以下命令。结果应为 `True`，校验失败请勿运行。

~~~powershell
$actual = (Get-FileHash .\x-download-windows.exe -Algorithm SHA256).Hash
$expected = ((Get-Content .\x-download-windows.exe.sha256 -Raw) -split '\s+')[0]
$actual -eq $expected
~~~

## 更新和配置

- 更新前请完成下载、停止录制并取回文件。关闭应用后运行新安装程序即可。退出时会关闭本机服务。
- 「打开数据目录」会打开 `%LOCALAPPDATA%\x-download`。配置位于 `config`，临时录制位于 `download\live`，启动日志位于 `x-download.log`。卸载程序会保留这个目录和另存的文件。
- 应用只在本机启动服务。若默认端口 18111 被占用，请先退出旧服务，或在数据目录的 `config\app.yaml` 修改 `port` 后重新打开。重复启动同一应用会切换到现有窗口。
- 缺少界面组件或页面加载失败时，先点「重新载入」。如需卸载，在 Windows 设置的应用列表中找到 **x-download** 并选择卸载。

[返回首页](../../README.md) · [使用指南](../../docs/usage.md) · [开发与发布](../../docs/development.md)
