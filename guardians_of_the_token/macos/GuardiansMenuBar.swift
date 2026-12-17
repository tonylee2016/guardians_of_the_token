// Guardians of the Token — macOS menu-bar app.
//
// Compiled on the user's Mac by `guardians menubar install` (no Developer ID
// needed). All logic stays in Python: this app reads
// `python -m guardians_of_the_token.macos_app status` and calls the existing
// pause/resume/dashboard commands. The Python path comes from Info.plist
// (GOTPython), written at build time.
//
// Firewall: the app keeps ~/.got/firewall/app_alive fresh so hooks know it can
// prompt, answers prompts that hooks drop in ~/.got/firewall/pending/, and
// edits rules through `python -m guardians_of_the_token.firewall_cli`.

import AppKit
import SwiftUI
import UniformTypeIdentifiers

struct GOTPrivacy: Decodable {
    struct Kind: Decodable {
        var kind: String
        var count: Int
    }
    var kept_private: Int
    var flagged: Int
    var top_kinds: [Kind]
}

struct ProjectSummary: Decodable {
    let path: String
    let tokens_saved: Int
    var name: String { URL(fileURLWithPath: path).lastPathComponent }
}

struct GOTStatus: Decodable {
    var version: String
    var paused: Bool
    var pause_remaining: String?
    var project: String?
    var projects: [ProjectSummary]
    var tokens_saved: Int
    var cost_saved: Double
    var saved_operations: Int
    var privacy: GOTPrivacy?
}

struct FirewallRule: Decodable, Identifiable, Hashable {
    var id: String
    var kind: String
    var target: String
    var action: String
    var access: String
    var scope: String
    var enabled: Bool
    var source: String
    var hits: Int
    var last_hit: String?
}

struct FirewallActivity: Decodable, Hashable {
    var time: String?
    var action: String?
    var tool: String?
    var kind: String?
    var target: String?
    var access: String?
}

struct FirewallStatus: Decodable {
    var enabled: Bool
    var mode: String
    var sync_sandbox: Bool
    var rules: Int
    var allow: Int
    var deny: Int
    var web_off: String?
    var files_locked: String?
    var recent: [FirewallActivity]
}

struct PendingTarget: Decodable {
    var kind: String
    var target: String
    var access: String
}

struct PendingPrompt: Decodable {
    var id: String
    var agent: String?
    var tool: String?
    var project: String?
    var command: String?
    var targets: [PendingTarget]
}

func modeName(_ mode: String) -> String {
    switch mode {
    case "ask": return "Ask me"
    case "block": return "Block"
    default: return "Pass through"
    }
}

/// A dropped file as a rule target: folders cover everything inside, home shows as ~.
func displayPath(_ url: URL) -> String {
    var isDir: ObjCBool = false
    FileManager.default.fileExists(atPath: url.path, isDirectory: &isDir)
    var path = url.standardizedFileURL.path
    let home = NSHomeDirectory()
    if path == home || path.hasPrefix(home + "/") { path = "~" + path.dropFirst(home.count) }
    return isDir.boolValue ? (path == "/" ? "/**" : path + "/**") : path
}

func describeTarget(kind: String, target: String, access: String?) -> String {
    if kind == "net" { return "connect to \(target)" }
    return (access == "write" ? "write " : "read ") + target
}

@MainActor
final class GuardiansModel: ObservableObject {
    @Published var status: GOTStatus?
    @Published var error: String?
    @Published var firewall: FirewallStatus?
    @Published var rules: [FirewallRule] = []

    private let python: String
    private let environment: [String: String]
    private var timer: Timer?
    private var dashboard: Process?
    private let dashboardPort = 8767
    private var promptTimer: Timer?
    private var ticks = 0
    private var prompting = false
    private var shownPrompts = Set<String>()
    private let firewallHome = URL(fileURLWithPath: NSHomeDirectory()).appendingPathComponent(".got/firewall")

    var project: String? {
        get { UserDefaults.standard.string(forKey: "project") }
        set {
            guard newValue != project else { return }
            UserDefaults.standard.set(newValue, forKey: "project")
            restartDashboardIfRunning()
            refresh()
        }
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
        // .common so the heartbeat keeps going while a prompt is on screen.
        let prompts = Timer(timeInterval: 0.5, repeats: true) { [weak self] _ in
            MainActor.assumeIsolated { self?.firewallTick() }
        }
        RunLoop.main.add(prompts, forMode: .common)
        promptTimer = prompts
        heartbeat()
    }

    // MARK: Python bridge

    private nonisolated func run(_ args: [String], python: String, env: [String: String]) -> (Int32, Data) {
        let process = Process()
        process.executableURL = URL(fileURLWithPath: python)
        process.arguments = args
        process.environment = env
        let out = Pipe()
        process.standardOutput = out
        // stderr goes to a temp file (a second pipe could fill up and hang the call).
        let errURL = FileManager.default.temporaryDirectory.appendingPathComponent("got-\(UUID().uuidString).err")
        FileManager.default.createFile(atPath: errURL.path, contents: nil)
        let errHandle = try? FileHandle(forWritingTo: errURL)
        process.standardError = errHandle ?? FileHandle.nullDevice
        defer {
            try? errHandle?.close()
            try? FileManager.default.removeItem(at: errURL)
        }
        do {
            try process.run()
        } catch {
            GuardiansModel.logError("could not start \(python): \(error.localizedDescription)")
            return (-1, Data())
        }
        let data = out.fileHandleForReading.readDataToEndOfFile()
        process.waitUntilExit()
        if process.terminationStatus != 0 {
            let err = (try? String(contentsOf: errURL, encoding: .utf8)) ?? ""
            GuardiansModel.logError("\(python) \(args.joined(separator: " ")) exited \(process.terminationStatus)\n\(err)")
        }
        return (process.terminationStatus, data)
    }

    nonisolated static let errorLog = URL(fileURLWithPath: NSHomeDirectory()).appendingPathComponent(".got/menubar-error.log")

    nonisolated static func logError(_ text: String) {
        let line = "[\(Date())] \(text)\n"
        try? FileManager.default.createDirectory(at: errorLog.deletingLastPathComponent(), withIntermediateDirectories: true)
        if let handle = try? FileHandle(forWritingTo: errorLog) {
            handle.seekToEndOfFile()
            handle.write(line.data(using: .utf8) ?? Data())
            try? handle.close()
        } else {
            try? line.write(to: errorLog, atomically: true, encoding: .utf8)
        }
    }

    /// The last meaningful line of the error log, for the menu.
    nonisolated static func lastErrorLine() -> String? {
        guard let text = try? String(contentsOf: errorLog, encoding: .utf8) else { return nil }
        return text.split(separator: "\n").last { !$0.trimmingCharacters(in: .whitespaces).isEmpty }.map(String.init)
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
        refreshFirewall()
        var args = ["-m", "guardians_of_the_token.macos_app", "status"]
        let selected = project
        if let selected { args += ["--project", selected] }
        runAsync(args) { [weak self] code, data in
            guard let self, self.project == selected else { return }
            if code == 0, let decoded = try? JSONDecoder().decode(GOTStatus.self, from: data) {
                self.status = decoded
                self.error = nil
            } else {
                self.status = nil
                let detail = GuardiansModel.lastErrorLine().map { "\n\($0)" } ?? ""
                self.error = "GOT failed (exit \(code)) — see ~/.got/menubar-error.log\(detail)"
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
        ] + (project.map { ["--project", $0] } ?? ["--all-projects"])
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

    // MARK: Firewall

    func refreshFirewall() {
        runAsync(["-m", "guardians_of_the_token.firewall_cli", "status", "--json"]) { [weak self] code, data in
            if code == 0, let decoded = try? JSONDecoder().decode(FirewallStatus.self, from: data) {
                self?.firewall = decoded
            }
        }
        runAsync(["-m", "guardians_of_the_token.firewall_cli", "list", "--json"]) { [weak self] code, data in
            if code == 0, let decoded = try? JSONDecoder().decode([FirewallRule].self, from: data) {
                self?.rules = decoded
            }
        }
    }

    func firewallCommand(_ args: [String]) {
        runAsync(["-m", "guardians_of_the_token.firewall_cli"] + args) { [weak self] _, _ in
            self?.refreshFirewall()
        }
    }

    /// Add a rule from a dropped file, folder, link, or text.
    func addDropped(_ target: String, kind: String, action: String, access: String = "any", project: String? = nil) {
        var args = [action, target, "--kind", kind]
        if kind == "file" { args += ["--access", access] }
        if let project { args += ["--project", project] }
        firewallCommand(args)
    }

    /// Move a rule to the other list. Adding the same target with the other action replaces it.
    func moveRule(_ rule: FirewallRule, to action: String) {
        guard rule.action != action else { return }
        var args = [action, rule.target, "--kind", rule.kind]
        if rule.kind == "file" { args += ["--access", rule.access] }
        if rule.scope != "global" { args += ["--project", rule.scope] }
        firewallCommand(args)
    }

    func setFirewallMode(_ mode: String) {
        firewallCommand(["mode", mode])
    }

    private func heartbeat() {
        let fm = FileManager.default
        let url = firewallHome.appendingPathComponent("app_alive")
        try? fm.createDirectory(at: firewallHome, withIntermediateDirectories: true)
        if fm.fileExists(atPath: url.path) {
            try? fm.setAttributes([.modificationDate: Date()], ofItemAtPath: url.path)
        } else {
            fm.createFile(atPath: url.path, contents: Data())
        }
    }

    private func firewallTick() {
        ticks += 1
        if ticks % 10 == 0 { heartbeat() }
        checkPending()
    }

    private func checkPending() {
        guard !prompting else { return }
        let dir = firewallHome.appendingPathComponent("pending")
        guard let files = try? FileManager.default.contentsOfDirectory(
            at: dir, includingPropertiesForKeys: [.contentModificationDateKey]
        ) else { return }
        for file in files where file.pathExtension == "json" {
            guard let data = try? Data(contentsOf: file),
                  let prompt = try? JSONDecoder().decode(PendingPrompt.self, from: data),
                  !shownPrompts.contains(prompt.id) else { continue }
            shownPrompts.insert(prompt.id)
            prompting = true
            let (action, duration) = ask(prompt)
            prompting = false
            // The hook gives up after its timeout and deletes the pending file.
            if FileManager.default.fileExists(atPath: file.path) {
                writeDecision(prompt.id, action: action, duration: duration)
            }
            refreshFirewall()
            return
        }
    }

    private func ask(_ prompt: PendingPrompt) -> (String, String) {
        let alert = NSAlert()
        alert.alertStyle = .warning
        let what = prompt.targets.map { describeTarget(kind: $0.kind, target: $0.target, access: $0.access) }
        alert.messageText = "\(prompt.agent ?? "An agent") wants to \(what.joined(separator: ", "))"
        var info: [String] = []
        if let project = prompt.project { info.append("Project: \(URL(fileURLWithPath: project).lastPathComponent)") }
        if let tool = prompt.tool { info.append("Tool: \(tool)") }
        if let command = prompt.command, !command.isEmpty { info.append("\n\(command)") }
        alert.informativeText = info.joined(separator: "\n")
        // Block is the default button: Return never lets something new through.
        alert.addButton(withTitle: "Block")
        alert.addButton(withTitle: "Allow")
        let scope = NSPopUpButton(frame: NSRect(x: 0, y: 0, width: 240, height: 26), pullsDown: false)
        scope.addItems(withTitles: ["Once", "Always for this project", "Always"])
        alert.accessoryView = scope
        NSApp.activate(ignoringOtherApps: true)
        alert.window.level = .floating
        let response = alert.runModal()
        let duration = ["once", "project", "always"][max(0, scope.indexOfSelectedItem)]
        return (response == .alertSecondButtonReturn ? "allow" : "deny", duration)
    }

    private func writeDecision(_ id: String, action: String, duration: String) {
        let dir = firewallHome.appendingPathComponent("decisions")
        try? FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        let body: [String: String] = ["action": action, "duration": duration]
        if let data = try? JSONSerialization.data(withJSONObject: body) {
            try? data.write(to: dir.appendingPathComponent("\(id).json"), options: .atomic)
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

/// The firewall controls, one pattern for every line: "What: State ▸", choices with a check.
/// Used in the menu-bar menu and at the top of the Access Rules window.
struct FirewallControls: View {
    @ObservedObject var model: GuardiansModel
    let f: FirewallStatus

    private func blockMenu(_ title: String, blocked: String?, command: String, allowArg: String, blockArg: String) -> some View {
        Menu("\(title): " + (blocked.map { "Blocked · \($0)" } ?? "Allowed")) {
            Button((blocked == nil ? "✓ " : "    ") + "Allowed") { model.firewallCommand([command, allowArg]) }
            Divider()
            Button("    Block for 15 minutes") { model.firewallCommand([command, blockArg, "15m"]) }
            Button("    Block for 1 hour") { model.firewallCommand([command, blockArg, "1h"]) }
            Button("    Block for 4 hours") { model.firewallCommand([command, blockArg, "4h"]) }
            Button((blocked == "until you allow it" ? "✓ " : "    ") + "Block until I allow it") {
                model.firewallCommand([command, blockArg])
            }
            if let blocked, blocked != "until you allow it" {
                Text("✓ Blocked · \(blocked)")
            }
        }
    }

    var body: some View {
        Menu("Firewall: " + (f.enabled ? "On" : "Off")) {
            Button((f.enabled ? "✓ " : "    ") + "On") { model.firewallCommand(["on"]) }
            Button((f.enabled ? "    " : "✓ ") + "Off") { model.firewallCommand(["off"]) }
        }
        if f.enabled {
            Menu("Unknown sites & files: \(modeName(f.mode))") {
                Button((f.mode == "passthrough" ? "✓ " : "    ") + "Pass through — your coding app decides") { model.setFirewallMode("passthrough") }
                Button((f.mode == "ask" ? "✓ " : "    ") + "Ask me") { model.setFirewallMode("ask") }
                Button((f.mode == "block" ? "✓ " : "    ") + "Block") { model.setFirewallMode("block") }
            }
            blockMenu("Internet", blocked: f.web_off, command: "web", allowArg: "on", blockArg: "off")
            blockMenu("Files outside project", blocked: f.files_locked, command: "files", allowArg: "unlock", blockArg: "lock")
        }
    }
}

struct FirewallSection: View {
    @ObservedObject var model: GuardiansModel
    @Environment(\.openWindow) private var openWindow

    var body: some View {
        if let f = model.firewall {
            FirewallControls(model: model, f: f)
            Button("Access Rules…") {
                NSApp.activate(ignoringOtherApps: true)
                openWindow(id: "firewall")
            }
        }
    }
}

// Plain ObservableObjects instead of @State: on newer SDKs @State is a macro,
// and the macro plugin is not always available to a bare swiftc build.
final class RuleListState: ObservableObject {
    @Published var newTarget = ""
    @Published var access = "any"
    @Published var thisProject = false
    @Published var selection = Set<String>()
    @Published var dropTargeted = false
}

final class FirewallWindowState: ObservableObject {
    @Published var tab = "net"
    @Published var search = ""
}

/// One list: Allowed (action "allow") or Blocked (action "deny"). Accepts drops.
struct RuleListPanel: View {
    @ObservedObject var model: GuardiansModel
    let kind: String
    let action: String
    let search: String
    @StateObject private var ui = RuleListState()

    private var title: String { action == "allow" ? "✅ Allowed" : "⛔️ Blocked" }
    private var dropHint: String { kind == "file" ? "Drag files or folders here" : "Drag links here" }

    private var rules: [FirewallRule] {
        model.rules
            .filter { $0.kind == kind && $0.action == action }
            .filter { search.isEmpty || $0.target.localizedCaseInsensitiveContains(search) }
            .sorted { $0.target < $1.target }
    }

    private func add() {
        let target = ui.newTarget.trimmingCharacters(in: .whitespaces)
        guard !target.isEmpty else { return }
        var args = [action, target, "--kind", kind]
        if kind == "file" { args += ["--access", ui.access] }
        if ui.thisProject, let project = model.project { args += ["--project", project] }
        model.firewallCommand(args)
        ui.newTarget = ""
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack {
                Text(title).font(.headline)
                Spacer()
                Text(dropHint).font(.caption).foregroundStyle(.secondary)
            }
            List(selection: $ui.selection) {
                ForEach(rules) { rule in
                    HStack {
                        Toggle("", isOn: Binding(
                            get: { rule.enabled },
                            set: { model.firewallCommand([$0 ? "enable" : "disable", rule.id]) }
                        ))
                        .labelsHidden()
                        .help("Turn this rule on or off")
                        VStack(alignment: .leading, spacing: 1) {
                            Text(rule.target).font(.system(.body, design: .monospaced))
                                .foregroundStyle(rule.enabled ? .primary : .secondary)
                            Text(detail(rule)).font(.caption).foregroundStyle(.secondary)
                        }
                        Spacer()
                    }
                    .tag(rule.id)
                    .onDrag { NSItemProvider(object: "got-rule:\(rule.id)" as NSString) }
                    .contextMenu {
                        Button("Remove") { model.firewallCommand(["rm", rule.id]) }
                        Button(rule.action == "allow" ? "Move to Blocked" : "Move to Allowed") {
                            model.moveRule(rule, to: rule.action == "allow" ? "deny" : "allow")
                        }
                    }
                }
            }
            .frame(minHeight: 260)
            .overlay {
                if rules.isEmpty && search.isEmpty {
                    VStack(spacing: 6) {
                        Image(systemName: kind == "file" ? "folder.badge.plus" : "link.badge.plus")
                            .font(.system(size: 28))
                        Text(dropHint)
                        Text("or type below").font(.caption)
                    }
                    .foregroundStyle(.secondary)
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
                    .background(
                        RoundedRectangle(cornerRadius: 8)
                            .strokeBorder(style: StrokeStyle(lineWidth: 1.5, dash: [6, 4]))
                            .foregroundStyle(.tertiary)
                    )
                    .padding(12)
                    .allowsHitTesting(false)
                }
            }
            .overlay(
                RoundedRectangle(cornerRadius: 8)
                    .stroke(Color.accentColor, lineWidth: 2)
                    .opacity(ui.dropTargeted ? 1 : 0)
            )
            .onDrop(of: [.fileURL, .url, .plainText], isTargeted: $ui.dropTargeted, perform: handleDrop)
            HStack {
                TextField(kind == "net" ? "host or *.example.com" : "path, e.g. ~/clients/**", text: $ui.newTarget)
                    .onSubmit(add)
                if kind == "file" {
                    Picker("", selection: $ui.access) {
                        Text("Read+Write").tag("any")
                        Text("Read").tag("read")
                        Text("Write").tag("write")
                    }
                    .labelsHidden()
                    .frame(width: 100)
                }
                Button("Add", action: add)
                Button("Remove") {
                    for id in ui.selection { model.firewallCommand(["rm", id]) }
                    ui.selection = []
                }
                .disabled(ui.selection.isEmpty)
            }
            if let project = model.project {
                Toggle("Only in \(URL(fileURLWithPath: project).lastPathComponent)", isOn: $ui.thisProject)
                    .font(.caption)
            }
        }
    }

    /// Finder files and folders, browser links, text, or a rule dragged from the other list.
    private func handleDrop(_ providers: [NSItemProvider]) -> Bool {
        let project = ui.thisProject ? model.project : nil
        let access = ui.access
        var handled = false
        for provider in providers {
            if provider.hasItemConformingToTypeIdentifier(UTType.fileURL.identifier) {
                handled = true
                _ = provider.loadObject(ofClass: URL.self) { url, _ in
                    guard let url, url.isFileURL else { return }
                    DispatchQueue.main.async {
                        model.addDropped(displayPath(url), kind: "file", action: action, access: access, project: project)
                    }
                }
            } else if provider.hasItemConformingToTypeIdentifier(UTType.url.identifier) {
                handled = true
                _ = provider.loadObject(ofClass: URL.self) { url, _ in
                    guard let host = url?.host, !host.isEmpty else { return }
                    DispatchQueue.main.async { model.addDropped(host.lowercased(), kind: "net", action: action, project: project) }
                }
            } else if provider.canLoadObject(ofClass: NSString.self) {
                handled = true
                _ = provider.loadObject(ofClass: NSString.self) { item, _ in
                    guard let text = (item as? String)?.trimmingCharacters(in: .whitespacesAndNewlines), !text.isEmpty else { return }
                    DispatchQueue.main.async {
                        if text.hasPrefix("got-rule:") {
                            let id = String(text.dropFirst("got-rule:".count))
                            if let rule = model.rules.first(where: { $0.id == id }) { model.moveRule(rule, to: action) }
                        } else if let url = URL(string: text), let host = url.host, url.scheme?.hasPrefix("http") == true {
                            model.addDropped(host.lowercased(), kind: "net", action: action, project: project)
                        } else {
                            let isPath = text.hasPrefix("/") || text.hasPrefix("~")
                            model.addDropped(text, kind: isPath ? "file" : "net", action: action, access: access, project: project)
                        }
                    }
                }
            }
        }
        return handled
    }

    private func detail(_ rule: FirewallRule) -> String {
        var parts: [String] = []
        if rule.kind == "file" && rule.access != "any" { parts.append(rule.access + " only") }
        parts.append(rule.scope == "global" ? "all projects" : URL(fileURLWithPath: rule.scope).lastPathComponent)
        if rule.source != "user" { parts.append(rule.source == "seed" ? "built-in" : "from prompt") }
        if rule.hits > 0 { parts.append("\(rule.hits) hits") }
        return parts.joined(separator: " · ")
    }
}

struct FirewallWindow: View {
    @ObservedObject var model: GuardiansModel
    @StateObject private var ui = FirewallWindowState()

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            // Kill switches: the quick way to cut the agent off.
            if let f = model.firewall {
                GroupBox {
                    HStack(spacing: 16) {
                        FirewallControls(model: model, f: f)
                            .fixedSize()
                        Spacer()
                    }
                    .menuStyle(.borderlessButton)
                    .padding(6)
                }
            }
            HStack {
                Picker("", selection: $ui.tab) {
                    Text("Network").tag("net")
                    Text("Files").tag("file")
                    Text("Activity").tag("activity")
                }
                .pickerStyle(.segmented)
                .labelsHidden()
                .frame(width: 300)
                Spacer()
                TextField("Search", text: $ui.search).frame(width: 200)
            }
            if ui.tab == "activity" {
                List(Array((model.firewall?.recent ?? []).reversed().enumerated()), id: \.offset) { _, row in
                    HStack {
                        Text(row.action ?? "").frame(width: 70, alignment: .leading)
                            .foregroundStyle(row.action == "denied" ? .red : .secondary)
                        Text(describeTarget(kind: row.kind ?? "", target: row.target ?? "", access: row.access))
                            .font(.system(.body, design: .monospaced))
                        Spacer()
                        Text(row.tool ?? "").foregroundStyle(.secondary)
                    }
                }
            } else {
                HStack(alignment: .top, spacing: 16) {
                    RuleListPanel(model: model, kind: ui.tab, action: "allow", search: ui.search)
                    RuleListPanel(model: model, kind: ui.tab, action: "deny", search: ui.search)
                }
                .id(ui.tab)  // fresh input fields per tab
            }
            HStack {
                Text("Drag files, folders or links onto a list, or drag a rule to the other list. A block wins over an allow for the same target.")
                    .font(.caption).foregroundStyle(.secondary)
                Spacer()
                Toggle("Sync to Claude Code sandbox", isOn: Binding(
                    get: { model.firewall?.sync_sandbox ?? false },
                    set: { model.firewallCommand(["sync", $0 ? "--on" : "--off"]) }
                ))
                .help("Mirror the lists into Claude Code's sandbox so every process is covered. Applies to new sessions with the sandbox on.")
            }
        }
        .padding()
        .frame(minWidth: 900, minHeight: 560)
        .onAppear { model.refreshFirewall() }
    }
}

struct GuardiansMenu: View {
    @ObservedObject var model: GuardiansModel

    var body: some View {
        if let s = model.status {
            Text(s.version == "unknown" ? "Guardians of the Token" : "Guardians of the Token \(s.version)")
            Text(s.paused ? "Paused · \(s.pause_remaining ?? "") left" : "Guarding")
            Divider()
            let title = s.project.map { URL(fileURLWithPath: $0).lastPathComponent } ?? "All Projects"
            Text("\(title): ~\(s.tokens_saved.formatted()) tokens saved")
            Text("\(s.saved_operations.formatted()) saves · \(s.cost_saved.formatted(.currency(code: "USD")))")
            Divider()
            PrivacySection(privacy: s.privacy)
            Divider()
            FirewallSection(model: model)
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
        Menu("Projects") {
            Button(model.project == nil ? "✓ All Projects" : "All Projects") { model.project = nil }
            if let projects = model.status?.projects, !projects.isEmpty {
                Divider()
                ForEach(projects, id: \.path) { item in
                    let duplicate = projects.filter { $0.name == item.name }.count > 1
                    let label = duplicate ? (item.path as NSString).abbreviatingWithTildeInPath : item.name
                    let mark = item.path == model.project ? "✓ " : ""
                    Button("\(mark)\(label) · ~\(item.tokens_saved.formatted()) tokens") {
                        model.project = item.path
                    }
                }
            }
            Divider()
            Button("Choose Folder…") { model.chooseProject() }
        }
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
        Window("Access Rules", id: "firewall") {
            FirewallWindow(model: model)
        }
    }
}
