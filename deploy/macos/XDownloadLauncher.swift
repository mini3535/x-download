import AppKit
import Foundation

final class AppDelegate: NSObject, NSApplicationDelegate {
    private let fm = FileManager.default
    private let resources = Bundle.main.resourceURL!
    private var python: URL { resources.appendingPathComponent("runtime/python/bin/python3.12") }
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
    private var address: URL?
    private var child: Process?
    private var control: FileHandle?
    private var quitting = false

    func applicationDidFinishLaunching(_ notification: Notification) {
        NSApp.setActivationPolicy(.accessory)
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
        start()
    }

    private func start() {
        guard child == nil else { return }
        site.title = "正在启动…"
        site.isEnabled = false
        do {
            try fm.createDirectory(at: data, withIntermediateDirectories: true, attributes: [.posixPermissions: 0o700])
            if !fm.fileExists(atPath: logURL.path) {
                fm.createFile(atPath: logURL.path, contents: nil, attributes: [.posixPermissions: 0o600])
            }
            let log = try FileHandle(forWritingTo: logURL)
            defer { try? log.close() }
            try log.seekToEnd()
            let process = Process()
            let input = Pipe(), output = Pipe()
            process.executableURL = python
            process.arguments = ["-I", "-B", runner.path, "--managed"]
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
                    if self.quitting { NSApp.reply(toApplicationShouldTerminate: true) }
                    else if unexpected { self.failure("服务已退出，请检查端口是否被占用。") }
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
        guard child != nil else { return .terminateNow }
        quitting = true
        stop()
        return .terminateLater
    }

    @objc private func toggleService() { if child == nil { start() } else { stop() } }
    @objc private func quit() { NSApp.terminate(nil) }
    @objc private func openDirectory() { NSWorkspace.shared.open(data) }
    @objc private func openSite() { if let address { NSWorkspace.shared.open(address) } }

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
