using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;
using System.Threading.Tasks;
using System.Windows.Forms;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

internal static class Program
{
    [STAThread]
    static int Main()
    {
        Application.EnableVisualStyles();
        Application.SetCompatibleTextRenderingDefault(false);
        bool first;
        using (var mutex = new Mutex(true, @"Local\mini3535.x-download", out first))
        {
            if (!first)
            {
                using (var signal = new EventWaitHandle(false, EventResetMode.AutoReset, @"Local\mini3535.x-download.show")) signal.Set();
                return 0;
            }
            using (var window = new MainWindow())
            {
                Application.Run(window);
                return window.ExitCode;
            }
        }
    }
}

internal sealed class MainWindow : Form
{
    readonly string root = AppDomain.CurrentDomain.BaseDirectory;
    readonly string data = Environment.GetEnvironmentVariable("XDOWNLOAD_USER_DATA") ??
        Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "x-download");
    readonly WebView2 view = new WebView2 { Dock = DockStyle.Fill, DefaultBackgroundColor = Color.FromArgb(8, 10, 16) };
    readonly Label status = new Label { Dock = DockStyle.Fill, TextAlign = ContentAlignment.MiddleCenter, Text = "正在启动 x-download…" };
    readonly Label saved = new Label { Dock = DockStyle.Bottom, Height = 32, AutoEllipsis = true,
        TextAlign = ContentAlignment.MiddleLeft, Padding = new Padding(12, 0, 12, 0), Visible = false };
    readonly EventWaitHandle show = new EventWaitHandle(false, EventResetMode.AutoReset, @"Local\mini3535.x-download.show");
    RegisteredWaitHandle listener;
    Process service;
    Uri origin;
    bool closing;
    readonly HashSet<CoreWebView2DownloadOperation> transfers = new HashSet<CoreWebView2DownloadOperation>();
    public int ExitCode { get; private set; }

    public MainWindow()
    {
        Text = "x-download";
        AutoScaleMode = AutoScaleMode.Dpi;
        MinimumSize = new Size(640, 480);
        var screen = Screen.PrimaryScreen.WorkingArea;
        Size = new Size(Math.Min(1100, screen.Width - 48), Math.Min(810, screen.Height - 50));
        StartPosition = FormStartPosition.CenterScreen;
        BackColor = Color.FromArgb(8, 10, 16);
        ForeColor = Color.WhiteSmoke;
        Font = new Font("Microsoft YaHei UI", 10);
        Icon = Icon.ExtractAssociatedIcon(Application.ExecutablePath);
        var bar = new MenuStrip { BackColor = Color.FromArgb(23, 26, 37), ForeColor = ForeColor };
        bar.Items.Add("重新载入", null, (s, e) => { if (origin != null && view.CoreWebView2 != null) view.CoreWebView2.Navigate(origin.AbsoluteUri); });
        bar.Items.Add("打开数据目录", null, (s, e) => Process.Start(new ProcessStartInfo(data) { UseShellExecute = true }));
        bar.Items.Add("配置 Cookie…", null, (s, e) => { var config = StartInfo("--configure"); config.CreateNoWindow = false; Process.Start(config); });
        bar.Items.Add("关于", null, (s, e) => MessageBox.Show(this, "x-download  " + Application.ProductVersion, "关于 x-download"));
        Controls.Add(view);
        Controls.Add(saved);
        Controls.Add(status);
        Controls.Add(bar);
        status.BringToFront();
        bar.BringToFront();
        MainMenuStrip = bar;
        Shown += Launch;
        FormClosing += Stop;
    }

    ProcessStartInfo StartInfo(string args)
    {
        var entry = Path.Combine(root, @"app\scripts\desktop_runner.py");
        var command = new ProcessStartInfo(Path.Combine(root, @"python\python.exe"), "-I -B -X utf8 \"" + entry + "\" " + args)
        { WorkingDirectory = data, UseShellExecute = false, CreateNoWindow = true };
        command.EnvironmentVariables["XDOWNLOAD_USER_DATA"] = data;
        return command;
    }

    readonly object logLock = new object();
    void Log(string text)
    {
        if (text == null) return;
        lock (logLock)
        {
            try { File.AppendAllText(Path.Combine(data, "x-download.log"), text + Environment.NewLine, Encoding.UTF8); }
            catch (IOException) { }
            catch (UnauthorizedAccessException) { }
        }
    }

    async void Launch(object sender, EventArgs args)
    {
        listener = ThreadPool.RegisterWaitForSingleObject(show, (state, timedOut) => {
            if (!closing && IsHandleCreated) BeginInvoke(new Action(() => {
                if (WindowState == FormWindowState.Minimized) WindowState = FormWindowState.Normal;
                Show(); Activate();
            }));
        }, null, Timeout.Infinite, false);
        try
        {
            Directory.CreateDirectory(data);
            var command = StartInfo("--managed --no-browser");
            command.RedirectStandardInput = true;
            command.RedirectStandardOutput = true;
            command.RedirectStandardError = true;
            command.StandardErrorEncoding = Encoding.UTF8;
            service = new Process { StartInfo = command };
            service.ErrorDataReceived += (s, e) => Log(e.Data);
            service.Start();
            service.BeginErrorReadLine();
            var ready = service.StandardOutput.ReadLineAsync();
            if (await Task.WhenAny(ready, Task.Delay(45000)) != ready) throw new TimeoutException();
            if (closing) return;
            ushort port;
            if (!ushort.TryParse(await ready, out port) || port == 0)
            {
                Fail("无法启动，请检查是否已启动另一份 x-download，或在数据目录的 config\\app.yaml 中更换端口。");
                return;
            }
            service.Exited += (s, e) => {
                if (!closing && IsHandleCreated) BeginInvoke(new Action(() => { if (!closing) Fail("本机服务已退出，请重新打开应用。"); }));
            };
            service.EnableRaisingEvents = true;
            origin = new Uri("http://127.0.0.1:" + port + "/");
            var environment = await CoreWebView2Environment.CreateAsync(null, Path.Combine(data, "WebView2"));
            if (closing) return;
            await view.EnsureCoreWebView2Async(environment);
            if (closing) return;
            var core = view.CoreWebView2;
            core.Settings.AreHostObjectsAllowed = false;
            core.Settings.AreDevToolsEnabled = false;
            core.Settings.AreDefaultContextMenusEnabled = false;
            core.Settings.IsStatusBarEnabled = false;
            core.Settings.IsWebMessageEnabled = false;
            core.NavigationStarting += (s, e) => {
                Uri url;
                e.Cancel = !Uri.TryCreate(e.Uri, UriKind.Absolute, out url) || !Local(url) ||
                    (url.AbsolutePath != "/" && url.AbsolutePath != "/index.html" && !IsDownload(url));
            };
            core.NewWindowRequested += (s, e) => {
                e.Handled = true;
                Uri target;
                if (!e.IsUserInitiated || !Uri.TryCreate(e.Uri, UriKind.Absolute, out target) ||
                    (target.Scheme != "http" && target.Scheme != "https") || Local(target)) return;
                try { Process.Start(new ProcessStartInfo(target.AbsoluteUri) { UseShellExecute = true }); }
                catch (System.ComponentModel.Win32Exception) { MessageBox.Show(this, "无法打开外部链接。"); }
            };
            core.PermissionRequested += (s, e) => e.State = CoreWebView2PermissionState.Deny;
            core.WebResourceResponseReceived += (s, e) => {
                Uri url;
                if (closing || e.Response.StatusCode < 400 || !Uri.TryCreate(e.Request.Uri, UriKind.Absolute, out url) || !IsDownload(url)) return;
                SaveStatus(e.Response.StatusCode == 403 ? "来源平台拒绝下载（HTTP 403）。请确认访问权限后重新解析作品。" :
                    "文件暂时无法获取，请重新解析或稍后再试。");
            };
            core.DownloadStarting += Save;
            core.NavigationCompleted += async (s, e) => {
                if (closing) return;
                Uri target;
                if (Uri.TryCreate(core.Source, UriKind.Absolute, out target) && IsDownload(target))
                {
                    // A failed attachment must never replace the app with an error response.
                    core.Navigate(origin.AbsoluteUri);
                    return;
                }
                if (e.IsSuccess && Local(target) && (target.AbsolutePath == "/" || target.AbsolutePath == "/index.html"))
                {
                    try
                    {
                        var readyUI = await core.ExecuteScriptAsync(
                            "!!(document.querySelector('#mode-live') && document.querySelector('#mode-video') && typeof startProgressDownload === 'function')");
                        if (closing) return;
                        if (readyUI == "true") { status.Hide(); view.Focus(); Log("WebView2 ready"); return; }
                    }
                    catch (Exception ex) { Log("WebView2: " + ex.GetType().Name); }
                }
                if (!closing && status.Visible) status.Text = "加载失败，请点击「重新载入」。";
            };
            core.Navigate(origin.AbsoluteUri);
        }
        catch (WebView2RuntimeNotFoundException)
        {
            Log("WebView2 Runtime unavailable");
            if (!closing && MessageBox.Show(this, "此电脑需要 Microsoft Edge WebView2 运行时。打开微软官方下载页面吗？",
                    Text, MessageBoxButtons.YesNo) == DialogResult.Yes)
                Process.Start(new ProcessStartInfo("https://developer.microsoft.com/microsoft-edge/webview2/") { UseShellExecute = true });
            ExitCode = 2;
            Close();
        }
        catch (Exception ex) { if (!closing) Fail("启动失败（" + ex.GetType().Name + "），请检查应用是否安装完整。"); }
    }

    bool Local(Uri url) { return url != null && url.Scheme == origin.Scheme && url.Host == origin.Host && url.Port == origin.Port && url.UserInfo == ""; }

    bool IsDownload(Uri url)
    {
        if (!Local(url)) return false;
        if (url.AbsolutePath == "/api/stream") return Regex.IsMatch(url.Query, @"[?&]download=1(&|$)");
        return url.AbsolutePath == "/api/gallery-download" || url.AbsolutePath == "/api/ytdlp-download" ||
            Regex.IsMatch(url.AbsolutePath, @"^/api/(download-jobs|live/recordings)/[a-f0-9]{32}/file$");
    }

    void SaveStatus(string message)
    {
        saved.Text = message;
        saved.Visible = true;
    }

    void Save(object sender, CoreWebView2DownloadStartingEventArgs e)
    {
        var op = e.DownloadOperation;
        Uri url;
        if (!Uri.TryCreate(op.Uri, UriKind.Absolute, out url) || !IsDownload(url) ||
            !(op.ContentDisposition ?? "").StartsWith("attachment", StringComparison.OrdinalIgnoreCase))
        {
            e.Cancel = true;
            if (!closing) SaveStatus("文件暂时无法获取，请确认访问权限并重新解析。");
            return;
        }
        var deferral = e.GetDeferral();
        BeginInvoke(new Action(() => {
            try
            {
                using (var dialog = new SaveFileDialog { Title = "保存文件", FileName = Path.GetFileName(e.ResultFilePath),
                    OverwritePrompt = true, RestoreDirectory = true, AddExtension = false })
                {
                    if (closing || dialog.ShowDialog(this) != DialogResult.OK) {
                        e.Cancel = true;
                        Log("Save canceled");
                        if (!closing) SaveStatus("已取消保存");
                        return;
                    }
                    var target = Path.GetFullPath(dialog.FileName);
                    var name = Path.GetFileName(target);
                    // WebView2 reads DownloadStarting properties when the deferral
                    // completes. Set Handled and ResultFilePath together here so
                    // the selected path is used instead of the default Documents
                    // location on current WebView2 runtimes.
                    e.Handled = true;
                    e.ResultFilePath = target;
                    Log("Save location selected: " + target);
                    SaveStatus("正在保存  " + name);
                    EventHandler<object> changed = null;
                    changed = (s, a) => {
                        if (op.State == CoreWebView2DownloadState.InProgress) return;
                        op.StateChanged -= changed;
                        transfers.Remove(op);
                        if (closing) return;
                        Log("Save " + op.State + " " + op.InterruptReason + ", bytes: " + op.BytesReceived);
                        if (op.State == CoreWebView2DownloadState.Completed && File.Exists(target)) SaveStatus("已保存  " + name);
                        else if (op.InterruptReason == CoreWebView2DownloadInterruptReason.UserCanceled) SaveStatus("已取消保存");
                        else SaveStatus("保存中断，请检查磁盘空间和网络后重试。");
                    };
                    op.StateChanged += changed;
                    transfers.Add(op);
                }
            }
            catch (Exception ex) { e.Cancel = true; Log("Save failed: " + ex.GetType().Name); if (!closing) SaveStatus("无法保存，请更换保存位置。"); }
            finally { deferral.Complete(); }
        }));
    }

    void Fail(string reason)
    {
        Log(reason);
        ExitCode = 1;
        MessageBox.Show(this, reason + "\n日志位置  " + Path.Combine(data, "x-download.log"), Text, MessageBoxButtons.OK, MessageBoxIcon.Warning);
        Close();
    }

    void Stop(object sender, FormClosingEventArgs e)
    {
        if (transfers.Count > 0 && e.CloseReason == CloseReason.UserClosing && MessageBox.Show(this,
                "仍有文件正在保存。退出会中断保存，确定退出吗？", Text, MessageBoxButtons.YesNo, MessageBoxIcon.Warning,
                MessageBoxDefaultButton.Button2) != DialogResult.Yes) { e.Cancel = true; return; }
        closing = true;
        if (listener != null) listener.Unregister(null);
        show.Dispose();
        view.Dispose();
        if (service == null) return;
        try
        {
            if (!service.HasExited) { service.StandardInput.Close(); if (!service.WaitForExit(10000)) service.Kill(); }
        }
        catch (InvalidOperationException) { }
        finally { service.Dispose(); }
    }
}
