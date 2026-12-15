import Cocoa
import WebKit

final class AppDelegate: NSObject, NSApplicationDelegate, WKNavigationDelegate, WKUIDelegate, WKDownloadDelegate, WKScriptMessageHandler {
    private var window: NSWindow!
    private var webView: WKWebView!
    private var serverProcess: Process?
    private var downloadDestinations: [ObjectIdentifier: URL] = [:]
    private var backendMonitorTimer: Timer?
    private var backendHealthCheckInFlight = false
    private var backendWasUnavailable = false
    private var backendOutageStartedAt: Date?
    private var lastBackendStartAttempt = Date.distantPast
    private var ownsBackendProcess = false

    #if DEBUG
    private let appTitle = "Moneta Dev [DEV]"
    private let appEnvironment = "dev"
    private let defaultServerPort = 8766
    #else
    private let appTitle = "Moneta"
    private let appEnvironment = "prod"
    private let defaultServerPort = 8765
    #endif
    private var serverPort: Int {
        if let rawPort = ProcessInfo.processInfo.environment["MONETA_PORT"],
           let port = Int(rawPort), (1...65535).contains(port) {
            return port
        }
        return defaultServerPort
    }
    private lazy var baseURL = URL(string: "http://127.0.0.1:\(serverPort)")!
    private lazy var healthURL = URL(string: "http://127.0.0.1:\(serverPort)/api/health")!

    func applicationDidFinishLaunching(_ notification: Notification) {
        NSApp.setActivationPolicy(.regular)
        setupMainMenu()
        setupWindow()
        NSApp.activate(ignoringOtherApps: true)
        ensureBackendAndLoad()
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool {
        return true
    }

    func applicationWillTerminate(_ notification: Notification) {
        if let proc = serverProcess, proc.isRunning {
            proc.terminate()
        }
    }

    private func resolveProjectDir() -> URL {
        if let configuredPath = Bundle.main.object(
            forInfoDictionaryKey: "MonetaProjectDirectory"
        ) as? String {
            let configuredDirectory = URL(fileURLWithPath: configuredPath, isDirectory: true)
                .standardizedFileURL
            if hasBackendRuntime(in: configuredDirectory) {
                return configuredDirectory
            }
        }

        var candidate = Bundle.main.bundleURL.deletingLastPathComponent()
        for _ in 0..<8 {
            if hasBackendRuntime(in: candidate) {
                return candidate
            }
            candidate.deleteLastPathComponent()
        }
        return Bundle.main.bundleURL.deletingLastPathComponent()
    }

    private func hasBackendRuntime(in directory: URL) -> Bool {
        let fileManager = FileManager.default
        let cliPath = directory.appendingPathComponent("cli.py").path
        let pythonPath = directory.appendingPathComponent(".venv/bin/python").path
        return fileManager.fileExists(atPath: cliPath)
            && fileManager.isExecutableFile(atPath: pythonPath)
    }

    private func setupMainMenu() {
        let mainMenu = NSMenu()

        // App Menu
        let appMenuItem = NSMenuItem()
        mainMenu.addItem(appMenuItem)
        let appMenu = NSMenu()
        appMenuItem.submenu = appMenu

        appMenu.addItem(withTitle: "About \(appTitle)", action: #selector(NSApplication.orderFrontStandardAboutPanel(_:)), keyEquivalent: "")
        #if DEBUG
        let updateItem = NSMenuItem(title: "Check for Updates… (Tắt ở bản Dev)", action: nil, keyEquivalent: "")
        updateItem.isEnabled = false
        appMenu.addItem(updateItem)
        #else
        let updateItem = NSMenuItem(title: "Check for Updates…", action: #selector(checkForUpdatesFromMenu), keyEquivalent: "")
        updateItem.target = self
        appMenu.addItem(updateItem)
        #endif
        appMenu.addItem(NSMenuItem.separator())
        let reloadItem = NSMenuItem(title: "Reload Page", action: #selector(reloadWebView), keyEquivalent: "r")
        reloadItem.target = self
        appMenu.addItem(reloadItem)
        appMenu.addItem(NSMenuItem.separator())
        appMenu.addItem(withTitle: "Quit \(appTitle)", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")

        // Edit Menu (enables Cmd+C/V/X/A/Z inside WKWebView inputs)
        let editMenuItem = NSMenuItem()
        mainMenu.addItem(editMenuItem)
        let editMenu = NSMenu(title: "Edit")
        editMenuItem.submenu = editMenu

        editMenu.addItem(withTitle: "Undo", action: Selector(("undo:")), keyEquivalent: "z")
        editMenu.addItem(withTitle: "Redo", action: Selector(("redo:")), keyEquivalent: "Z")
        editMenu.addItem(NSMenuItem.separator())
        editMenu.addItem(withTitle: "Cut", action: #selector(NSText.cut(_:)), keyEquivalent: "x")
        editMenu.addItem(withTitle: "Copy", action: #selector(NSText.copy(_:)), keyEquivalent: "c")
        editMenu.addItem(withTitle: "Paste", action: #selector(NSText.paste(_:)), keyEquivalent: "v")
        editMenu.addItem(withTitle: "Select All", action: #selector(NSText.selectAll(_:)), keyEquivalent: "a")

        // Window Menu
        let windowMenuItem = NSMenuItem()
        mainMenu.addItem(windowMenuItem)
        let windowMenu = NSMenu(title: "Window")
        windowMenuItem.submenu = windowMenu
        windowMenu.addItem(withTitle: "Minimize", action: #selector(NSWindow.performMiniaturize(_:)), keyEquivalent: "m")
        windowMenu.addItem(withTitle: "Close", action: #selector(NSWindow.performClose(_:)), keyEquivalent: "w")

        NSApp.mainMenu = mainMenu
    }

    @objc private func reloadWebView() {
        webView?.reloadFromOrigin()
    }

    #if !DEBUG
    @objc private func checkForUpdatesFromMenu() {
        window?.makeKeyAndOrderFront(nil)
        NSApp.activate(ignoringOtherApps: true)
        webView?.evaluateJavaScript("window.monetaCheckForUpdatesFromMenu?.()", completionHandler: nil)
    }
    #endif

    func userContentController(_ userContentController: WKUserContentController, didReceive message: WKScriptMessage) {
        if let action = message.body as? String, action == "quitForUpdate" {
            DispatchQueue.main.async {
                NSApp.terminate(nil)
            }
        }
    }

    private func makeFreshRequest(url: URL) -> URLRequest {
        URLRequest(url: url, cachePolicy: .reloadIgnoringLocalCacheData, timeoutInterval: 15)
    }

    private func setupWindow() {
        let screenFrame = NSScreen.main?.visibleFrame ?? NSRect(x: 0, y: 0, width: 1440, height: 900)
        window = NSWindow(
            contentRect: screenFrame,
            styleMask: [.titled, .closable, .miniaturizable, .resizable],
            backing: .buffered,
            defer: false
        )
        window.title = appTitle
        window.minSize = NSSize(width: 900, height: 620)
        window.isReleasedWhenClosed = false
        window.setFrame(screenFrame, display: false)

        let config = WKWebViewConfiguration()
        config.userContentController.add(self, name: "monetaApp")
        #if DEBUG
        config.preferences.setValue(true, forKey: "developerExtrasEnabled")
        #endif

        webView = WKWebView(frame: window.contentView!.bounds, configuration: config)
        webView.autoresizingMask = [.width, .height]
        webView.navigationDelegate = self
        webView.uiDelegate = self
        window.contentView?.addSubview(webView)

        let loadingHTML = """
        <!DOCTYPE html>
        <html lang="vi">
        <head><meta charset="utf-8"><style>
          body { margin:0; font-family:-apple-system,BlinkMacSystemFont,sans-serif; background:#0f172a; color:#f8fafc;
                 display:flex; flex-direction:column; align-items:center; justify-content:center; height:100vh; }
          .spinner { width:36px; height:36px; border:3px solid #334155; border-top-color:#38bdf8;
                     border-radius:50%; animation:spin 0.8s linear infinite; margin-bottom:16px; }
          @keyframes spin { to { transform: rotate(360deg); } }
          p { color:#94a3b8; font-size:14px; margin:6px 0 0; }
        </style></head>
        <body>
          <div class="spinner"></div>
          <h2 style="margin:0;">\(appTitle)</h2>
          <p>Đang khởi động máy chủ xử lý cục bộ...</p>
        </body>
        </html>
        """
        webView.loadHTMLString(loadingHTML, baseURL: nil)
        window.makeKeyAndOrderFront(nil)
    }

    private func isServerHealthy(completion: @escaping (Bool) -> Void) {
        var req = URLRequest(url: healthURL)
        req.timeoutInterval = 1.0
        URLSession.shared.dataTask(with: req) { data, resp, _ in
            let ok = (resp as? HTTPURLResponse)?.statusCode == 200 && data != nil
            completion(ok)
        }.resume()
    }

    private func ensureBackendAndLoad() {
        isServerHealthy { [weak self] healthy in
            guard let self = self else { return }
            if healthy {
                DispatchQueue.main.async {
                    self.backendWasUnavailable = false
                    self.backendOutageStartedAt = nil
                    self.webView.load(self.makeFreshRequest(url: self.baseURL))
                    self.startBackendMonitor()
                }
                return
            }

            DispatchQueue.global(qos: .userInitiated).async {
                self.startBackendProcess()
                DispatchQueue.main.async {
                    self.backendWasUnavailable = true
                    self.backendOutageStartedAt = Date()
                }
                for _ in 0..<45 {
                    let sem = DispatchSemaphore(value: 0)
                    var ok = false
                    self.isServerHealthy { healthyNow in
                        ok = healthyNow
                        sem.signal()
                    }
                    sem.wait()
                    if ok {
                        DispatchQueue.main.async {
                            self.backendWasUnavailable = false
                            self.backendOutageStartedAt = nil
                            self.webView.load(self.makeFreshRequest(url: self.baseURL))
                            self.startBackendMonitor()
                        }
                        return
                    }
                    Thread.sleep(forTimeInterval: 0.25)
                }

                DispatchQueue.main.async {
                    self.backendWasUnavailable = true
                    self.backendOutageStartedAt = self.backendOutageStartedAt ?? Date()
                    let errHTML = """
                    <!DOCTYPE html><html><body style="font-family:-apple-system;padding:40px;background:#0f172a;color:#fca5a5;">
                    <h2>Không khởi động được Backend Python</h2>
                    <p>Vui lòng kiểm tra file log tại <code>\(self.appEnvironment == "dev" ? "data-dev" : "data")/server.log</code> trong thư mục dự án.</p>
                    </body></html>
                    """
                    self.webView.loadHTMLString(errHTML, baseURL: nil)
                    self.startBackendMonitor()
                }
            }
        }
    }

    private func startBackendMonitor() {
        guard backendMonitorTimer == nil else { return }
        backendMonitorTimer = Timer.scheduledTimer(withTimeInterval: 5, repeats: true) { [weak self] _ in
            self?.checkBackendHealth()
        }
    }

    private func checkBackendHealth() {
        guard !backendHealthCheckInFlight else { return }
        backendHealthCheckInFlight = true
        isServerHealthy { [weak self] healthy in
            guard let self = self else { return }
            DispatchQueue.main.async {
                self.backendHealthCheckInFlight = false
                if healthy {
                    let shouldReload = self.backendWasUnavailable
                    self.backendWasUnavailable = false
                    self.backendOutageStartedAt = nil
                    if shouldReload {
                        self.webView.load(self.makeFreshRequest(url: self.baseURL))
                    }
                    return
                }

                if self.backendOutageStartedAt == nil {
                    self.backendOutageStartedAt = Date()
                }
                let now = Date()
                let outageDuration = now.timeIntervalSince(self.backendOutageStartedAt ?? now)
                guard outageDuration >= 15 else { return }
                self.backendWasUnavailable = true
                let retryDelayElapsed = now.timeIntervalSince(self.lastBackendStartAttempt) >= 15
                let ownedProcessRunning = self.ownsBackendProcess && self.serverProcess?.isRunning == true
                guard retryDelayElapsed, !ownedProcessRunning || outageDuration >= 30 else { return }

                if ownedProcessRunning {
                    self.serverProcess?.terminate()
                }
                self.startBackendProcess()
            }
        }
    }

    private func startBackendProcess() {
        guard serverProcess?.isRunning != true else { return }
        lastBackendStartAttempt = Date()
        ownsBackendProcess = true
        let projectDir = resolveProjectDir()
        let environmentDataDir = appEnvironment == "prod"
            ? ProcessInfo.processInfo.environment["MONETA_DATA_DIR"]
            : nil
        let bundledDataDir = Bundle.main.object(forInfoDictionaryKey: "MonetaDataDirectory") as? String
        let configuredDataDir = environmentDataDir ?? bundledDataDir
        let dataDir = configuredDataDir.map { URL(fileURLWithPath: $0).standardizedFileURL }
            ?? projectDir.appendingPathComponent(appEnvironment == "dev" ? "data-dev" : "data")
        try? FileManager.default.createDirectory(at: dataDir, withIntermediateDirectories: true)

        let logURL = dataDir.appendingPathComponent("server.log")
        FileManager.default.createFile(atPath: logURL.path, contents: nil)
        let logHandle = try? FileHandle(forWritingTo: logURL)
        logHandle?.seekToEndOfFile()

        let pyURL = projectDir.appendingPathComponent(".venv/bin/python")
        let cliURL = projectDir.appendingPathComponent("cli.py")

        let proc = Process()
        proc.executableURL = pyURL
        proc.arguments = [cliURL.path, "ui", "--no-browser", "--port", String(serverPort)]
        if appEnvironment == "dev" {
            proc.arguments?.append("--dev")
        }
        proc.currentDirectoryURL = projectDir

        var env = ProcessInfo.processInfo.environment
        let home = NSHomeDirectory()
        env["PATH"] = "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin:\(home)/.local/bin:\(home)/.gemini/bin"
        env["MONETA_ENV"] = appEnvironment
        env["MONETA_PORT"] = String(serverPort)
        env["MONETA_DATA_DIR"] = dataDir.path
        proc.environment = env

        if let handle = logHandle {
            proc.standardOutput = handle
            proc.standardError = handle
        }

        do {
            try proc.run()
            self.serverProcess = proc
        } catch {
            NSLog("Failed to start backend process: \(error)")
        }
    }

    // MARK: - WKUIDelegate

    func webView(_ webView: WKWebView, runJavaScriptAlertPanelWithMessage message: String, initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping () -> Void) {
        let alert = NSAlert()
        alert.messageText = appTitle
        alert.informativeText = message
        alert.addButton(withTitle: "OK")
        alert.beginSheetModal(for: window) { _ in
            completionHandler()
        }
    }

    func webView(_ webView: WKWebView, runJavaScriptConfirmPanelWithMessage message: String, initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping (Bool) -> Void) {
        let alert = NSAlert()
        alert.messageText = appTitle
        alert.informativeText = message
        alert.addButton(withTitle: "Đồng ý")
        alert.addButton(withTitle: "Hủy")
        alert.beginSheetModal(for: window) { response in
            completionHandler(response == .alertFirstButtonReturn)
        }
    }

    func webView(_ webView: WKWebView, runOpenPanelWith parameters: WKOpenPanelParameters, initiatedByFrame frame: WKFrameInfo, completionHandler: @escaping ([URL]?) -> Void) {
        let panel = NSOpenPanel()
        panel.canChooseFiles = true
        panel.canChooseDirectories = false
        panel.allowsMultipleSelection = parameters.allowsMultipleSelection
        panel.beginSheetModal(for: window) { result in
            if result == .OK {
                completionHandler(panel.urls)
            } else {
                completionHandler(nil)
            }
        }
    }

    func webView(_ webView: WKWebView, createWebViewWith configuration: WKWebViewConfiguration, for navigationAction: WKNavigationAction, windowFeatures: WKWindowFeatures) -> WKWebView? {
        if let url = navigationAction.request.url {
            NSWorkspace.shared.open(url)
        }
        return nil
    }

    // MARK: - WKNavigationDelegate

    func webView(_ webView: WKWebView, decidePolicyFor navigationAction: WKNavigationAction, preferences: WKWebpagePreferences, decisionHandler: @escaping (WKNavigationActionPolicy, WKWebpagePreferences) -> Void) {
        if let url = navigationAction.request.url {
            let path = url.path.lowercased()
            if navigationAction.shouldPerformDownload || path.contains("/exports/") || path.hasSuffix(".epub") {
                decisionHandler(.download, preferences)
                return
            }
            if let scheme = url.scheme?.lowercased(), scheme == "http" || scheme == "https" {
                let host = (url.host ?? "").lowercased()
                if host != "127.0.0.1" && host != "localhost" {
                    NSWorkspace.shared.open(url)
                    decisionHandler(.cancel, preferences)
                    return
                }
            }
        }
        decisionHandler(.allow, preferences)
    }

    func webView(_ webView: WKWebView, decidePolicyFor navigationResponse: WKNavigationResponse, decisionHandler: @escaping (WKNavigationResponsePolicy) -> Void) {
        let mime = (navigationResponse.response.mimeType ?? "").lowercased()
        if !navigationResponse.canShowMIMEType || mime == "application/epub+zip" {
            decisionHandler(.download)
            return
        }
        decisionHandler(.allow)
    }

    func webView(_ webView: WKWebView, navigationAction: WKNavigationAction, didBecome download: WKDownload) {
        download.delegate = self
    }

    func webView(_ webView: WKWebView, navigationResponse: WKNavigationResponse, didBecome download: WKDownload) {
        download.delegate = self
    }

    // MARK: - WKDownloadDelegate

    func download(_ download: WKDownload, decideDestinationUsing response: URLResponse, suggestedFilename: String, completionHandler: @escaping (URL?) -> Void) {
        let panel = NSSavePanel()
        panel.nameFieldStringValue = suggestedFilename
        panel.directoryURL = FileManager.default.urls(for: .downloadsDirectory, in: .userDomainMask).first
        panel.canCreateDirectories = true
        panel.beginSheetModal(for: window) { [weak self] result in
            guard result == .OK, let destURL = panel.url else {
                completionHandler(nil)
                return
            }
            try? FileManager.default.removeItem(at: destURL)
            self?.downloadDestinations[ObjectIdentifier(download)] = destURL
            completionHandler(destURL)
        }
    }

    func downloadDidFinish(_ download: WKDownload) {
        let key = ObjectIdentifier(download)
        if let savedURL = downloadDestinations.removeValue(forKey: key) {
            NSWorkspace.shared.activateFileViewerSelecting([savedURL])
        }
    }

    func download(_ download: WKDownload, didFailWithError error: Error, resumeData: Data?) {
        downloadDestinations.removeValue(forKey: ObjectIdentifier(download))
        let alert = NSAlert()
        alert.messageText = "Lỗi tải file"
        alert.informativeText = error.localizedDescription
        alert.addButton(withTitle: "OK")
        alert.beginSheetModal(for: window, completionHandler: nil)
    }
}

let app = NSApplication.shared
let delegate = AppDelegate()
app.delegate = delegate
app.run()
