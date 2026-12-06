// Guardians of the Token — macOS menu-bar app.
//
// Compiled on the user's Mac by `guardians menubar install` (no Developer ID
// needed). All logic stays in Python: this app reads
// `python -m guardians_of_the_token.macos_app status` and calls the existing
// pause/resume/dashboard commands. The Python path comes from Info.plist
// (GOTPython), written at build time.

import AppKit
import SwiftUI

struct GOTPrivacy: Decodable {
    struct Kind: Decodable {
        var kind: String
        var count: Int
    }
    var kept_private: Int
    var flagged: Int
    var top_kinds: [Kind]
}

struct GOTStatus: Decodable {
    var version: String
    var paused: Bool
    var pause_remaining: String?
    var project: String
    var tokens_saved: Int
    var cost_saved: Double
    var saved_operations: Int
    var privacy: GOTPrivacy?
}

@MainActor
final class GuardiansModel: ObservableObject {
    @Published var status: GOTStatus?
    @Published var error: String?

    private let python: String
    private let environment: [String: String]
    private var timer: Timer?
    private var dashboard: Process?
    private let dashboardPort = 8767

    var project: String? {
        get { UserDefaults.standard.string(forKey: "project") }
        set { UserDefaults.standard.set(newValue, forKey: "project"); refresh() }
    }

    init() {
        python = Bundle.main.object(forInfoDictionaryKey: "GOTPython") as? String ?? "/usr/bin/python3"
        var env = ProcessInfo.processInfo.environment
        if let path = Bundle.main.object(forInfoDictionaryKey: "GOTPythonPath") as? String {
            env["PYTHONPATH"] = path
        }
        environment = env
        refresh()
        timer = Timer.scheduledTimer(withTimeInterval: 15, repeats: true) { [weak self] _ in
            Task { @MainActor in self?.refresh() }
        }
    }

    // MARK: Python bridge

    private nonisolated func run(_ args: [String], python: String, env: [String: String]) -> (Int32, Data) {
        let process = Process()
        process.executableURL = URL(fileURLWithPath: python)
        process.arguments = args
        process.environment = env
        let out = Pipe()
        process.standardOutput = out
        process.standardError = Pipe()
        do {
            try process.run()
        } catch {
            return (-1, Data())
        }
        let data = out.fileHandleForReading.readDataToEndOfFile()
        process.waitUntilExit()
        return (process.terminationStatus, data)
    }

    private func runAsync(_ args: [String], then: @escaping @MainActor (Int32, Data) -> Void) {
        let python = self.python
        let env = self.environment
        Task.detached { [weak self] in
            guard let self else { return }
            let (code, data) = self.run(args, python: python, env: env)
            await MainActor.run { then(code, data) }
        }
    }

    func refresh() {
        var args = ["-m", "guardians_of_the_token.macos_app", "status"]
        if let project { args += ["--project", project] }
        runAsync(args) { [weak self] code, data in
            guard let self else { return }
            if code == 0, let decoded = try? JSONDecoder().decode(GOTStatus.self, from: data) {
                self.status = decoded
                self.error = nil
            } else {
                self.status = nil
                self.error = "GOT not found at \(self.python)"
            }
        }
    }

    // MARK: Actions

    func pause(_ duration: String) {
        runAsync(["-m", "guardians_of_the_token.cli", "pause", duration]) { [weak self] _, _ in self?.refresh() }
    }

    func resume() {
        runAsync(["-m", "guardians_of_the_token.cli", "resume"]) { [weak self] _, _ in self?.refresh() }
    }

    func chooseProject() {
        let panel = NSOpenPanel()
        panel.canChooseDirectories = true
        panel.canChooseFiles = false
        panel.prompt = "Track Savings"
        panel.message = "Choose a project folder to show its GOT savings."
        NSApp.activate(ignoringOtherApps: true)
        if panel.runModal() == .OK, let url = panel.url {
            restartDashboardIfRunning()
            project = url.path
        }
    }

    func openDashboard() {
        let url = URL(string: "http://127.0.0.1:\(dashboardPort)")!
        if dashboard?.isRunning == true {
            NSWorkspace.shared.open(url)
            return
        }
        let process = Process()
        process.executableURL = URL(fileURLWithPath: python)
        process.arguments = [
            "-m", "guardians_of_the_token.dashboard",
            "--port", String(dashboardPort),
            "--project", project ?? NSHomeDirectory(),
        ]
        process.environment = environment
        process.standardOutput = Pipe()
        process.standardError = Pipe()
        do {
            try process.run()
            dashboard = process
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.8) { NSWorkspace.shared.open(url) }
        } catch {
            self.error = "Could not start the dashboard"
        }
    }

    private func restartDashboardIfRunning() {
        dashboard?.terminate()
        dashboard = nil
    }

    func quit() {
        dashboard?.terminate()
        NSApp.terminate(nil)
    }
}

struct PrivacySection: View {
    let privacy: GOTPrivacy?

    var body: some View {
        if let p = privacy, p.kept_private + p.flagged > 0 {
            if p.kept_private > 0 {
                Text("🔒 \(p.kept_private.formatted()) private values kept from the model")
            }
            if p.flagged > 0 {
                Text("\(p.flagged.formatted()) more flagged for your OK")
            }
            if !p.top_kinds.isEmpty {
                Text("Mostly " + p.top_kinds.map {
                    "\($0.kind.replacingOccurrences(of: "_", with: " ")) ×\($0.count)"
                }.joined(separator: ", "))
            }
        } else {
            Text("🔒 No secrets seen yet")
        }
    }
}

struct GuardiansMenu: View {
    @ObservedObject var model: GuardiansModel

    var body: some View {
        if let s = model.status {
            Text("Guardians of the Token \(s.version)")
            Text(s.paused ? "Paused · \(s.pause_remaining ?? "") left" : "Guarding")
            Divider()
            Text("\(URL(fileURLWithPath: s.project).lastPathComponent): ~\(s.tokens_saved.formatted()) tokens saved")
            Text("\(s.saved_operations.formatted()) saves · \(s.cost_saved.formatted(.currency(code: "USD")))")
            Divider()
            PrivacySection(privacy: s.privacy)
            Divider()
            if s.paused {
                Button("Resume Guards") { model.resume() }
            }
            Menu(s.paused ? "Pause For…" : "Pause Guards") {
                Button("15 minutes") { model.pause("15m") }
                Button("1 hour") { model.pause("1h") }
                Button("4 hours") { model.pause("4h") }
                Button("1 day") { model.pause("1d") }
            }
        } else {
            Text(model.error ?? "Loading…")
        }
        Divider()
        Button("Open Dashboard") { model.openDashboard() }
        Button("Choose Project…") { model.chooseProject() }
        Button("Refresh") { model.refresh() }
        Divider()
        Button("Quit Guardians") { model.quit() }.keyboardShortcut("q")
    }
}

@main
struct GuardiansMenuBarApp: App {
    @StateObject private var model = GuardiansModel()

    var body: some Scene {
        MenuBarExtra {
            GuardiansMenu(model: model)
        } label: {
            Image(systemName: model.status?.paused == true ? "shield.slash" : "shield.lefthalf.filled")
        }
    }
}
