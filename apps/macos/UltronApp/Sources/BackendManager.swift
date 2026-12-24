import AppKit
import Combine
import Darwin
import Foundation

@MainActor
final class BackendManager: ObservableObject {
    @Published var url: URL?
    @Published var status = "Starting…"
    @Published var errorMessage: String?

    private var process: Process?
    private var logHandle: FileHandle?
    private var healthTask: Task<Void, Never>?
    private var isStopping = false
    private var terminationObserver: NSObjectProtocol?

    init() {
        terminationObserver = NotificationCenter.default.addObserver(
            forName: NSApplication.willTerminateNotification,
            object: nil,
            queue: .main
        ) { [weak self] _ in
            Task { @MainActor [weak self] in
                self?.stop()
            }
        }
    }

    func start() {
        guard process == nil, healthTask == nil else { return }
        errorMessage = nil
        status = "Starting Ultron backend…"

        guard let resources = Bundle.main.resourceURL else {
            fail("App resources are missing.")
            return
        }

        let backendDir = resources.appendingPathComponent("backend", isDirectory: true)
        let sourceDir = backendDir.appendingPathComponent("src", isDirectory: true)
        let pythonURL = backendDir.appendingPathComponent(".venv/bin/python")
        guard FileManager.default.isExecutableFile(atPath: pythonURL.path) else {
            fail("Bundled Python backend was not found at \(pythonURL.path).")
            return
        }

        let supportDir: URL
        do {
            supportDir = try makeSupportDirectory()
            try installDefaults(into: supportDir, resources: resources)
        } catch {
            fail("Could not prepare the app data directory: \(error.localizedDescription)")
            return
        }

        guard let port = Self.freePort() else {
            fail("No free local port was available.")
            return
        }

        let logURL = supportDir.appendingPathComponent("server.log")
        FileManager.default.createFile(atPath: logURL.path, contents: nil)
        guard let handle = try? FileHandle(forWritingTo: logURL),
              (try? handle.truncate(atOffset: 0)) != nil else {
            fail("Could not open the backend log at \(logURL.path).")
            return
        }
        logHandle = handle

        var environment = ProcessInfo.processInfo.environment
        environment["OPENJARVIS_HOME"] = supportDir.path
        environment["PYTHONPATH"] = sourceDir.path
        environment["PYTHONUNBUFFERED"] = "1"
        environment["PYTHONDONTWRITEBYTECODE"] = "1"
        let userBin = FileManager.default.homeDirectoryForCurrentUser
            .appendingPathComponent(".local/bin", isDirectory: true).path
        environment["PATH"] = "\(userBin):/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
        environment["ULTRON_HUD_PORT"] = "\(port)"
        environment["ULTRON_VISION_SERVER"] = "http://127.0.0.1:\(port)"
        environment["ULTRON_VISION_APP"] = resources
            .appendingPathComponent("Helpers/HandMouse.app", isDirectory: true).path

        let child = Process()
        child.executableURL = pythonURL
        child.arguments = [
            "-B", "-m", "ultron.cli", "serve",
            "--host", "127.0.0.1",
            "--port", "\(port)"
        ]
        child.currentDirectoryURL = backendDir
        child.environment = environment
        child.standardOutput = handle
        child.standardError = handle
        child.terminationHandler = { [weak self] proc in
            Task { @MainActor [weak self] in
                self?.backendExited(proc)
            }
        }

        do {
            try child.run()
        } catch {
            try? handle.close()
            logHandle = nil
            fail("Could not launch the backend: \(error.localizedDescription)")
            return
        }
        process = child
        status = "Waiting for the backend…"

        healthTask = Task { [weak self, port] in
            let healthURL = URL(string: "http://127.0.0.1:\(port)/health")!
            for _ in 0..<160 {
                if Task.isCancelled { return }
                if let (_, response) = try? await URLSession.shared.data(from: healthURL),
                   let http = response as? HTTPURLResponse,
                   http.statusCode == 200 {
                    await MainActor.run { [weak self] in
                        self?.url = URL(string: "http://127.0.0.1:\(port)/ultron")
                        self?.status = "Ready"
                        self?.healthTask = nil
                    }
                    return
                }
                try? await Task.sleep(nanoseconds: 250_000_000)
            }
            await MainActor.run { [weak self] in
                self?.healthTask = nil
                self?.stop()
                self?.fail("The backend did not become ready. See \(logURL.path)")
            }
        }
    }

    func restart() {
        stop()
        status = "Restarting…"
        DispatchQueue.main.asyncAfter(deadline: .now() + 0.4) { [weak self] in
            self?.start()
        }
    }

    func stop() {
        isStopping = true
        healthTask?.cancel()
        healthTask = nil
        if let process, process.isRunning {
            process.terminate()
        }
        process = nil
        try? logHandle?.close()
        logHandle = nil
        url = nil
        isStopping = false
    }

    private func backendExited(_ exited: Process) {
        if isStopping { return }
        if process === exited {
            process = nil
            try? logHandle?.close()
            logHandle = nil
            if url == nil {
                fail("The backend exited before it was ready. See the app data folder for server.log.")
            }
        }
    }

    private func fail(_ message: String) {
        errorMessage = message
        status = "Failed"
        url = nil
    }

    private func makeSupportDirectory() throws -> URL {
        let base = FileManager.default.urls(for: .applicationSupportDirectory, in: .userDomainMask)[0]
        let support = base.appendingPathComponent("Ultron", isDirectory: true)
        try FileManager.default.createDirectory(at: support, withIntermediateDirectories: true)
        return support
    }

    private func installDefaults(into support: URL, resources: URL) throws {
        let fm = FileManager.default

        let config = support.appendingPathComponent("config.toml")
        if !fm.fileExists(atPath: config.path),
           let template = Bundle.main.url(forResource: "config", withExtension: "toml") {
            try fm.copyItem(at: template, to: config)
        }

        let look = support.appendingPathComponent("ultron-look.json")
        if !fm.fileExists(atPath: look.path),
           let template = Bundle.main.url(forResource: "look", withExtension: "json") {
            try fm.copyItem(at: template, to: look)
        }
    }

    private static func freePort() -> Int? {
        let fd = socket(AF_INET, SOCK_STREAM, 0)
        guard fd >= 0 else { return nil }
        defer { close(fd) }

        var address = sockaddr_in()
        address.sin_len = UInt8(MemoryLayout<sockaddr_in>.size)
        address.sin_family = sa_family_t(AF_INET)
        address.sin_port = 0
        address.sin_addr = in_addr(s_addr: inet_addr("127.0.0.1"))

        let bindResult = withUnsafePointer(to: &address) {
            $0.withMemoryRebound(to: sockaddr.self, capacity: 1) {
                Darwin.bind(fd, $0, socklen_t(MemoryLayout<sockaddr_in>.size))
            }
        }
        guard bindResult == 0 else { return nil }

        var bound = sockaddr_in()
        var length = socklen_t(MemoryLayout<sockaddr_in>.size)
        let nameResult = withUnsafeMutablePointer(to: &bound) {
            $0.withMemoryRebound(to: sockaddr.self, capacity: 1) {
                getsockname(fd, $0, &length)
            }
        }
        guard nameResult == 0 else { return nil }
        return Int(UInt16(bigEndian: bound.sin_port))
    }
}
