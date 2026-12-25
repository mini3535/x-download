import AppKit
import WebKit
import Darwin
import Foundation

final class AppDelegate: NSObject, NSApplicationDelegate, WKNavigationDelegate, WKDownloadDelegate {
    private let fm = FileManager.default
    private let resources = Bundle.main.resourceURL!
    #if arch(arm64)
    private let architecture = "arm64"
    #elseif arch(x86_64)
    private let architecture = "x86_64"
    #else
    #error("Unsupported Mac architecture")
    #endif
    private var python: URL {
        resources.appendingPathComponent("runtime/\(architecture)/python/bin/python3.12")
    }
    private var runner: URL { resources.appendingPathComponent("app/scripts/desktop_runner.py") }
    private lazy var data: URL = {
        if let path = ProcessInfo.processInfo.environment["XDOWNLOAD_USER_DATA"], !path.isEmpty {
            return URL(fileURLWithPath: path, isDirectory: true)
        }
        return fm.urls(for: .applicationSupportDirectory, in: .userDomainMask)[0]
            .appendingPathComponent("x-download", isDirectory: true)
    }()
    private var logURL: URL { data.appendingPathComponent("x-download.log") }
    private let status = NSStatusBar.system.statusItem(withLength: NSStatusItem.variableLength)
    private let site = NSMenuItem(title: "正在启动…", action: #selector(openSite), keyEquivalent: "")
    private let toggle = NSMenuItem(title: "停止服务", action: #selector(toggleService), keyEquivalent: "")
    private let window = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 1080, height: 780),
                                  styleMask: [.titled, .closable, .resizable, .miniaturizable],
                                  backing: .buffered, defer: false)
    private let view = WKWebView(frame: .zero)
    private let message = NSTextField(labelWithString: "正在启动 x-download…")
    private var downloads: [ObjectIdentifier: (temporary: URL, destination: URL)] = [:]
    private var address: URL?
    private var child: Process?
    private var control: FileHandle?
    private var quitting = false
    // Exit codes from scripts/desktop_runner.py, distinct from startup failures.
    private let alreadyRunning: Int32 = 10
    private let portBusy: Int32 = 11

    func applicationDidFinishLaunching(_ notification: Notification) {
        NSApp.setActivationPolicy(.regular)
        setUpMenus()
        window.title = "x-download"
        window.appearance = NSAppearance(named: .darkAqua)
        window.minSize = NSSize(width: 600, height: 460)
        window.isReleasedWhenClosed = false
        if let screen = NSScreen.main {
            window.setContentSize(NSSize(width: min(screen.visibleFrame.width - 44, 1080),
                                         height: min(screen.visibleFrame.height - 70, 780)))
        }
        window.center()
        window.setFrameAutosaveName("x-download")
        let content = window.contentView!
        let background = NSColor(srgbRed: 8 / 255, green: 10 / 255, blue: 16 / 255, alpha: 1)
        window.backgroundColor = background
        view.underPageBackgroundColor = background
        view.frame = content.bounds
        view.autoresizingMask = [.width, .height]
        view.navigationDelegate = self
        view.isHidden = true
        content.addSubview(view)
        message.textColor = .secondaryLabelColor
        message.translatesAutoresizingMaskIntoConstraints = false
        content.addSubview(message)
        NSLayoutConstraint.activate([message.centerXAnchor.constraint(equalTo: content.centerXAnchor),
                                     message.centerYAnchor.constraint(equalTo: content.centerYAnchor)])
        status.button?.title = "X"
        status.button?.toolTip = "x-download"
        let menu = NSMenu()
        menu.autoenablesItems = false
        menu.addItem(site)
        menu.addItem(withTitle: "配置 Cookie…", action: #selector(configure), keyEquivalent: "")
        menu.addItem(withTitle: "打开数据目录", action: #selector(openDirectory), keyEquivalent: "")
        menu.addItem(.separator())
        menu.addItem(toggle)
        menu.addItem(withTitle: "退出 x-download", action: #selector(quit), keyEquivalent: "q")
        for item in menu.items { item.target = self }
        status.menu = menu
        openSite()
        start()
    }

    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows flag: Bool) -> Bool {
        guard !quitting else { return false }
        if child == nil { start() }
        openSite()
        return false
    }

    private func start() {
        guard child == nil else { return }
        message.stringValue = "正在启动 x-download…"
        site.title = "正在启动…"
        site.isEnabled = false
        do {
            try fm.createDirectory(at: data, withIntermediateDirectories: true, attributes: [.posixPermissions: 0o700])
            // Concurrent launches must append instead of overwriting each other's diagnostics.
            let fd = Darwin.open(logURL.path, O_WRONLY | O_CREAT | O_APPEND | O_CLOEXEC | O_NOFOLLOW, 0o600)
            guard fd >= 0 else { throw NSError(domain: NSPOSIXErrorDomain, code: Int(errno)) }
            let log = FileHandle(fileDescriptor: fd, closeOnDealloc: true)
            defer { try? log.close() }
            let process = Process()
            let input = Pipe(), output = Pipe()
            process.executableURL = python
            process.arguments = ["-I", "-B", runner.path, "--managed", "--no-browser"]
            process.currentDirectoryURL = data
            var env = ProcessInfo.processInfo.environment
            env["XDOWNLOAD_USER_DATA"] = data.path
            process.environment = env
            process.standardInput = input
            process.standardOutput = output
            process.standardError = log
            process.terminationHandler = { [weak self] finished in
                DispatchQueue.main.async {
                    guard let self, self.child === finished else { return }
                    let unexpected = self.control != nil
                    self.stopped()
                    if self.quitting {
                        NSApp.reply(toApplicationShouldTerminate: true)
                    } else if unexpected {
                        if finished.terminationReason == .exit && finished.terminationStatus == self.alreadyRunning {
                            // The other copy keeps its menu and its running downloads.
                            NSApp.terminate(nil)
                        } else if finished.terminationReason == .exit && finished.terminationStatus == self.portBusy {
                            self.failure("本机端口已被占用。请先退出旧版 x-download 或源码服务，再选择「启动服务」。如需更换端口，请从菜单栏 X 打开数据目录，修改 config/app.yaml 中的 port。")
                        } else {
                            self.failure("服务意外退出，请打开日志查看具体原因。")
                        }
                    }
                }
            }
            try process.run()
            child = process
            control = input.fileHandleForWriting
            toggle.title = "停止服务"
            toggle.isEnabled = true
            DispatchQueue.global(qos: .utility).async { [weak self] in
                let bytes = output.fileHandleForReading.availableData
                let text = String(decoding: bytes, as: UTF8.self).trimmingCharacters(in: .whitespacesAndNewlines)
                guard let port = UInt16(text), port > 0 else { return }
                DispatchQueue.main.async { [weak self] in
                    guard let self, self.child === process, self.control != nil else { return }
                    self.address = URL(string: "http://127.0.0.1:\(port)/")
                    self.site.title = "打开 x-download"
                    self.site.isEnabled = true
                    self.loadWindow()
                }
            }
        } catch {
            stopped()
            failure(error.localizedDescription)
        }
    }

    private func stopped() {
        child = nil
        control = nil
        address = nil
        view.stopLoading()
        view.isHidden = true
        message.isHidden = false
        message.stringValue = "服务已停止，可从菜单栏 X 重新启动。"
        site.title = "服务已停止"
        site.isEnabled = false
        toggle.title = "启动服务"
        toggle.isEnabled = true
    }

    private func stop() {
        guard let process = child, let input = control else { return }
        control = nil
        site.title = "正在停止…"
        site.isEnabled = false
        toggle.isEnabled = false
        try? input.close()
        // A stalled network worker must not keep the menu open indefinitely.
        DispatchQueue.main.asyncAfter(deadline: .now() + 10) { [weak self] in
            if self?.child === process && process.isRunning {
                kill(process.processIdentifier, SIGKILL)
            }
        }
    }

    func applicationShouldTerminate(_ sender: NSApplication) -> NSApplication.TerminateReply {
        if !downloads.isEmpty && !quitting {
            let warning = NSAlert()
            warning.messageText = "仍有文件正在保存，退出会中断保存。"
            warning.addButton(withTitle: "继续保存")
            warning.addButton(withTitle: "退出应用")
            if warning.runModal() != .alertSecondButtonReturn { return .terminateCancel }
        }
        guard child != nil else { return .terminateNow }
        quitting = true
        stop()
        return .terminateLater
    }

    @objc private func toggleService() { if child == nil { start() } else { stop() } }
    @objc private func quit() { NSApp.terminate(nil) }
    @objc private func openDirectory() { NSWorkspace.shared.open(data) }
    @objc private func openSite() {
        window.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
        if view.isHidden && !view.isLoading && address != nil { loadWindow() }
    }

    @objc private func loadWindow() {
        guard let address else { return }
        view.load(URLRequest(url: address, cachePolicy: .reloadIgnoringLocalCacheData))
    }

    private func setUpMenus() {
        let main = NSMenu()
        func submenu(_ title: String) -> NSMenu {
            let item = NSMenuItem(title: title, action: nil, keyEquivalent: "")
            let menu = NSMenu(title: title)
            item.submenu = menu
            main.addItem(item)
            return menu
        }
        let appMenu = submenu("x-download")
        appMenu.addItem(withTitle: "关于 x-download", action: #selector(NSApplication.orderFrontStandardAboutPanel(_:)), keyEquivalent: "")
        appMenu.addItem(.separator())
        appMenu.addItem(withTitle: "配置 Cookie…", action: #selector(configure), keyEquivalent: ",").target = self
        appMenu.addItem(withTitle: "打开数据目录", action: #selector(openDirectory), keyEquivalent: "").target = self
        appMenu.addItem(.separator())
        appMenu.addItem(withTitle: "隐藏 x-download", action: #selector(NSApplication.hide(_:)), keyEquivalent: "h")
        appMenu.addItem(withTitle: "退出 x-download", action: #selector(quit), keyEquivalent: "q").target = self
        let edit = submenu("编辑")
        for (title, action, key) in [("撤销", "undo:", "z"), ("重做", "redo:", "Z"), ("剪切", "cut:", "x"),
                                     ("拷贝", "copy:", "c"), ("粘贴", "paste:", "v"), ("全选", "selectAll:", "a")] {
            edit.addItem(withTitle: title, action: NSSelectorFromString(action), keyEquivalent: key)
        }
        let windows = submenu("窗口")
        windows.addItem(withTitle: "显示主窗口", action: #selector(openSite), keyEquivalent: "1").target = self
        windows.addItem(withTitle: "重新载入", action: #selector(loadWindow), keyEquivalent: "r").target = self
        windows.addItem(withTitle: "最小化", action: #selector(NSWindow.performMiniaturize(_:)), keyEquivalent: "m")
        windows.addItem(withTitle: "关闭窗口", action: #selector(NSWindow.performClose(_:)), keyEquivalent: "w")
        NSApp.mainMenu = main
        NSApp.windowsMenu = windows
    }

    private func local(_ url: URL) -> Bool {
        guard let address else { return false }
        return url.scheme == address.scheme && url.host == address.host && url.port == address.port
            && url.user == nil && url.password == nil
    }

    private func isFile(_ url: URL) -> Bool {
        guard local(url) else { return false }
        switch url.path {
        case "/api/stream":
            return URLComponents(url: url, resolvingAgainstBaseURL: false)?.queryItems?.contains {
                $0.name == "download" && $0.value == "1"
            } == true
        case "/api/ytdlp-download", "/api/gallery-download": return true
        default: return url.path.range(of: #"^/api/(download-jobs|live/recordings)/[0-9a-f]{32}/file$"#,
                                       options: .regularExpression) != nil
        }
    }

    func webView(_ webView: WKWebView, decidePolicyFor action: WKNavigationAction,
                 decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
        guard let url = action.request.url else { return decisionHandler(.cancel) }
        if local(url) && (url.path == "/" || url.path == "/index.html") && action.targetFrame?.isMainFrame == true {
            return decisionHandler(.allow)
        }
        if isFile(url) && action.request.httpMethod == "GET" {
            return decisionHandler(.download)
        }
        if action.navigationType == .linkActivated && action.targetFrame == nil && !local(url) &&
            ["http", "https"].contains(url.scheme?.lowercased() ?? "") {
            NSWorkspace.shared.open(url)
        }
        decisionHandler(.cancel)
    }

    func webView(_ webView: WKWebView, didFinish navigation: WKNavigation!) {
        guard let url = webView.url, local(url) else { return }
        message.isHidden = true
        view.isHidden = false
        window.makeFirstResponder(view)
    }

    func webView(_ webView: WKWebView, didFailProvisionalNavigation navigation: WKNavigation!, withError error: Error) {
        if (error as NSError).code != NSURLErrorCancelled && address != nil && !quitting {
            message.stringValue = "加载失败，请按 ⌘R 重试。"
        }
    }

    func webViewWebContentProcessDidTerminate(_ webView: WKWebView) { loadWindow() }

    func webView(_ webView: WKWebView, navigationAction: WKNavigationAction, didBecome download: WKDownload) {
        download.delegate = self
    }

    func download(_ download: WKDownload, willPerformHTTPRedirection response: HTTPURLResponse,
                  newRequest request: URLRequest, decisionHandler: @escaping (WKDownload.RedirectPolicy) -> Void) {
        decisionHandler(.cancel)
    }

    func download(_ download: WKDownload, decideDestinationUsing response: URLResponse,
                  suggestedFilename: String, completionHandler: @escaping (URL?) -> Void) {
        guard let http = response as? HTTPURLResponse, let url = http.url, isFile(url),
              (200..<300).contains(http.statusCode),
              http.value(forHTTPHeaderField: "Content-Disposition")?.lowercased().hasPrefix("attachment") == true else {
            completionHandler(nil)
            let code = (response as? HTTPURLResponse)?.statusCode
            notify(code == 403 ? "来源平台拒绝下载（403），请确认访问权限后重新解析作品。" : "文件暂时无法获取，请重新解析或重试。")
            return
        }
        let panel = NSSavePanel()
        panel.title = "保存文件"
        panel.nameFieldStringValue = (suggestedFilename as NSString).lastPathComponent
        panel.directoryURL = fm.urls(for: .downloadsDirectory, in: .userDomainMask).first
        panel.canCreateDirectories = true
        guard panel.runModal() == .OK, let destination = panel.url else { return completionHandler(nil) }
        let temporary = destination.deletingLastPathComponent().appendingPathComponent(".x-download-\(UUID().uuidString).part")
        downloads[ObjectIdentifier(download)] = (temporary, destination)
        completionHandler(temporary)
    }

    func downloadDidFinish(_ download: WKDownload) {
        guard let paths = downloads.removeValue(forKey: ObjectIdentifier(download)) else { return }
        do {
            if fm.fileExists(atPath: paths.destination.path) {
                _ = try fm.replaceItemAt(paths.destination, withItemAt: paths.temporary)
            } else {
                try fm.moveItem(at: paths.temporary, to: paths.destination)
            }
            notify("已保存 \(paths.destination.lastPathComponent)", file: paths.destination)
        } catch {
            notify("无法完成保存。临时文件保留在 \(paths.temporary.path)")
        }
    }

    func download(_ download: WKDownload, didFailWithError error: Error, resumeData: Data?) {
        guard let paths = downloads.removeValue(forKey: ObjectIdentifier(download)) else { return }
        try? fm.removeItem(at: paths.temporary)
        if !quitting { notify("保存中断，请检查磁盘空间和网络后重试。") }
    }

    private func notify(_ text: String, file: URL? = nil) {
        let alert = NSAlert()
        alert.messageText = text
        alert.addButton(withTitle: "好")
        if file != nil { alert.addButton(withTitle: "在访达中显示") }
        alert.beginSheetModal(for: window) { choice in
            if let file, choice == .alertSecondButtonReturn { NSWorkspace.shared.activateFileViewerSelecting([file]) }
        }
    }

    @objc private func configure() {
        func quote(_ path: String) -> String {
            "'" + path.replacingOccurrences(of: "'", with: "'\\''") + "'"
        }
        do {
            let command = data.appendingPathComponent("配置 Cookie.command")
            let script = """
            #!/bin/zsh -f
            export XDOWNLOAD_USER_DATA=\(quote(data.path))
            \(quote(python.path)) -I -B \(quote(runner.path)) --configure
            echo
            read -r '?按回车关闭此窗口…'
            """
            try script.write(to: command, atomically: true, encoding: .utf8)
            try fm.setAttributes([.posixPermissions: 0o700], ofItemAtPath: command.path)
            let terminal = Process()
            terminal.executableURL = URL(fileURLWithPath: "/usr/bin/open")
            terminal.arguments = ["-a", "Terminal", command.path]
            try terminal.run()
        } catch { failure(error.localizedDescription) }
    }

    private func failure(_ reason: String) {
        let alert = NSAlert()
        alert.messageText = "x-download 遇到问题"
        alert.informativeText = "\(reason)\n日志位置：\(logURL.path)"
        alert.addButton(withTitle: "关闭")
        alert.addButton(withTitle: "打开日志")
        if alert.runModal() == .alertSecondButtonReturn { NSWorkspace.shared.open(logURL) }
    }
}

let application = NSApplication.shared
let delegate = AppDelegate()
application.delegate = delegate
application.run()
