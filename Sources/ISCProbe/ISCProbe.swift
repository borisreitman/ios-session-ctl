// ISCProbe: built into a debug build of the app being tested, it lets ios-session-ctl and the app's plugin see inside
// the app. Everything goes through files in the app's container, which the computer reads and writes with simctl or
// devicectl: there is no server and no port.
//
//   #if DEBUG
//   import ISCProbe
//   #endif
//   ...
//   #if DEBUG
//   ISCProbe.start()                                         // once, early: in App.init or didFinishLaunching
//   ISCProbe.handle("cart") { _ in ["items": cart.count] }   // optional: what this app's plugin may ask for
//   #endif
//
// It offers three things, in Library/Caches/ios-session-ctl/:
//
//   log.jsonl     the app's own os_log and Logger entries, and what it prints to stdout and stderr, as JSON lines.
//                 Past 2 MB it becomes log.1.jsonl. `ios-session-ctl logs` reads it on an iPhone.
//   state.json    values the app sets with ISCProbe.set(key, value), for its plugin: asc.probe_state()
//   requests/     calls from its plugin, asc.probe_call(name, ...), to the handlers the app registered with
//   answers/      ISCProbe.handle(name). Each is answered in answers/<id>.json
//   probe.json    that the probe runs: its version, process id, and the handlers registered
//   files/        files a handler writes for its plugin to copy to the computer: asc.probe_pull(name, destination).
//                 ISCProbe.files is this folder. It is emptied when the probe starts, and by the built-in handler
//                 probe.remove-files, which asc.probe_pull calls after copying.
//
// Handlers run on the main actor, while the app is running in front. They are not guarded as taps are: register only
// what a test may do.
//
// Everything below is compiled in debug builds only. In any other build, these functions do nothing.

import Foundation
#if DEBUG
import OSLog
#endif

public enum ISCProbe {
    /// Start: copy the app's log, publish its state, answer its plugin. Call it once, early; later calls do nothing.
    /// What Apple's frameworks log in the app's process (subsystems com.apple.*) is left out, as it is most of the log
    /// and would push the app's own lines out of the file; `systemLog: true` keeps it.
    public static func start(systemLog: Bool = false) {
        #if DEBUG
        Probe.shared.start(systemLog: systemLog)
        #endif
    }

    /// Publish a value for the app's plugin, which reads it with `asc.probe_state()`. The value must be something JSON
    /// can hold (strings, numbers, booleans, arrays, dictionaries with string keys); anything else is published as its
    /// description. nil removes the key.
    public static func set(_ key: String, _ value: Any?) {
        #if DEBUG
        Probe.shared.set(key, value)
        #endif
    }

    /// Register what the app's plugin may ask for, with `asc.probe_call(name, key=value, ...)`. The handler gets the
    /// arguments and returns something JSON can hold, or throws; it runs on the main actor. A second handler of the
    /// same name replaces the first.
    public static func handle(_ name: String, _ handler: @escaping @MainActor ([String: Any]) throws -> Any) {
        #if DEBUG
        Probe.shared.handle(name, handler)
        #endif
    }

    /// The folder where a handler puts a file for its plugin to copy to the computer, with
    /// `asc.probe_pull(name, destination)`, which then removes it. In debug builds; nil in others.
    public static var files: URL? {
        #if DEBUG
        return Probe.shared.files
        #else
        return nil
        #endif
    }

    /// The folder the probe writes in, in debug builds; nil in others.
    public static var folder: URL? {
        #if DEBUG
        return Probe.shared.folder
        #else
        return nil
        #endif
    }
}

public struct ISCProbeError: Error, CustomStringConvertible {
    public let description: String
    public init(_ description: String) { self.description = description }
}

#if DEBUG
final class Probe {
    static let shared = Probe()
    static let version = "2"
    static let maxBytes = 2_000_000
    static let maxLine = 16_000

    let folder: URL
    private let pid = Int(getpid())
    // Files, state and handlers are touched on `writing` only.
    private let writing = DispatchQueue(label: "ios-session-ctl.probe.write")
    private let reading = DispatchQueue(label: "ios-session-ctl.probe.read")
    // Copying the log can take seconds once the process has logged much, so it has a queue of its own: requests,
    // read on `reading`, are not kept waiting.
    private let logReading = DispatchQueue(label: "ios-session-ctl.probe.log")
    private var started = false
    private var systemLog = false
    private var handle: FileHandle?
    private var size = 0
    private var state: [String: Any] = [:]
    private var stateDue = false
    private var handlers: [String: @MainActor ([String: Any]) throws -> Any] = [:]
    // The OSLogStore reader, on `logReading`: the newest entry copied, and those copied that have its date, so none is
    // copied twice.
    private var timers: [DispatchSourceTimer] = []
    private var last: Date?
    private var seen = Set<String>()

    var log: URL { folder.appendingPathComponent("log.jsonl") }
    var older: URL { folder.appendingPathComponent("log.1.jsonl") }
    var requests: URL { folder.appendingPathComponent("requests", isDirectory: true) }
    var answers: URL { folder.appendingPathComponent("answers", isDirectory: true) }
    var files: URL { folder.appendingPathComponent("files", isDirectory: true) }

    init() {
        let caches = FileManager.default.urls(for: .cachesDirectory, in: .userDomainMask)[0]
        folder = caches.appendingPathComponent("ios-session-ctl", isDirectory: true)
    }

    func start(systemLog: Bool) {
        let first: Bool = writing.sync {
            if started { return false }
            started = true
            self.systemLog = systemLog
            for directory in [folder, requests, answers, files] {
                try? FileManager.default.createDirectory(at: directory, withIntermediateDirectories: true)
            }
            // Requests, answers and files of an earlier run are no longer wanted.
            for directory in [requests, answers, files] {
                for name in (try? FileManager.default.contentsOfDirectory(atPath: directory.path)) ?? [] {
                    try? FileManager.default.removeItem(at: directory.appendingPathComponent(name))
                }
            }
            // After asc.probe_pull has copied files: remove them, or with no names, all.
            handlers["probe.remove-files"] = { [files] arguments in
                let names = (arguments["names"] as? [String]) ?? ((try? FileManager.default.contentsOfDirectory(atPath: files.path)) ?? [])
                var removed = 0
                for name in names where !name.contains("/") && !name.hasPrefix(".") {
                    if (try? FileManager.default.removeItem(at: files.appendingPathComponent(name))) != nil { removed += 1 }
                }
                return ["removed": removed]
            }
            writeState()
            writeInfo()
            return true
        }
        guard first else { return }
        append(["source": "probe", "level": "info", "message": "started"])
        capture(STDOUT_FILENO, as: "stdout")
        capture(STDERR_FILENO, as: "stderr")
        readLog()
        every(0.5) { [weak self] in self?.serve() }
    }

    private func every(_ seconds: Double, on queue: DispatchQueue? = nil, _ work: @escaping () -> Void) {
        let timer = DispatchSource.makeTimerSource(queue: queue ?? reading)
        timer.schedule(deadline: .now(), repeating: seconds, leeway: .milliseconds(100))
        timer.setEventHandler(handler: work)
        timer.resume()
        timers.append(timer)
    }

    private static func write(_ object: Any, to url: URL) {
        let value = JSONSerialization.isValidJSONObject(object) ? object : ["error": "not JSON: \(object)"]
        guard let data = try? JSONSerialization.data(withJSONObject: value, options: [.sortedKeys]) else { return }
        try? data.write(to: url, options: .atomic)
    }

    private func writeInfo() {
        Probe.write(["version": Probe.version, "pid": pid, "started": Date().timeIntervalSince1970,
                     "handlers": handlers.keys.sorted()], to: folder.appendingPathComponent("probe.json"))
    }

    // ---- state ----------------------------------------------------------------------------------------------

    func set(_ key: String, _ value: Any?) {
        let plain = value.map(Probe.plain)
        writing.async {
            self.state[key] = plain
            guard self.started, !self.stateDue else { return }
            // Many changes at once are written once.
            self.stateDue = true
            self.writing.asyncAfter(deadline: .now() + 0.1) {
                self.stateDue = false
                self.writeState()
            }
        }
    }

    private func writeState() {
        Probe.write(["t": Date().timeIntervalSince1970, "values": state], to: folder.appendingPathComponent("state.json"))
    }

    /// A value as JSON holds it: itself if it can, else its description.
    static func plain(_ value: Any) -> Any {
        switch value {
        case let value as String: return value
        case let value as Bool: return value
        case let value as Int: return value
        case let value as Double: return value.isFinite ? value : "\(value)"
        case let value as NSNumber: return value
        case let value as Date: return value.timeIntervalSince1970
        case let value as URL: return value.absoluteString
        case let value as [Any]: return value.map(plain)
        case let value as [String: Any]: return value.mapValues(plain)
        case is NSNull: return NSNull()
        default: return String(describing: value)
        }
    }

    // ---- handlers -------------------------------------------------------------------------------------------

    func handle(_ name: String, _ handler: @escaping @MainActor ([String: Any]) throws -> Any) {
        writing.async {
            self.handlers[name] = handler
            if self.started { self.writeInfo() }
        }
    }

    /// Answer the requests the computer has put in requests/, and remove answers nobody took.
    private func serve() {
        let files = FileManager.default
        for name in (try? files.contentsOfDirectory(atPath: requests.path)) ?? [] where name.hasSuffix(".json") {
            let url = requests.appendingPathComponent(name)
            guard let data = try? Data(contentsOf: url),
                  let request = try? JSONSerialization.jsonObject(with: data) as? [String: Any] else {
                // Not yet whole, perhaps: left for the next look, unless it has been there a while.
                let age = (try? files.attributesOfItem(atPath: url.path)[.modificationDate] as? Date).map { -$0.timeIntervalSinceNow }
                if (age ?? 0) > 10 { try? files.removeItem(at: url) }
                continue
            }
            try? files.removeItem(at: url)
            let id = (request["id"] as? String) ?? String(name.dropLast(5))
            let call = request["name"] as? String ?? ""
            let arguments = request["arguments"] as? [String: Any] ?? [:]
            let handler = writing.sync { handlers[call] }
            guard let handler else {
                let known = writing.sync { handlers.keys.sorted() }
                answer(id, ["error": "no handler '\(call)'; the app registered: \(known.joined(separator: ", "))"])
                continue
            }
            Task { @MainActor in
                let reply: [String: Any]
                do {
                    reply = ["result": Probe.plain(try handler(arguments))]
                } catch {
                    reply = ["error": "\(error)"]
                }
                self.answer(id, reply)
            }
        }
        for name in (try? files.contentsOfDirectory(atPath: answers.path)) ?? [] {
            let url = answers.appendingPathComponent(name)
            if let date = try? files.attributesOfItem(atPath: url.path)[.modificationDate] as? Date, -date.timeIntervalSinceNow > 120 {
                try? files.removeItem(at: url)
            }
        }
    }

    private func answer(_ id: String, _ reply: [String: Any]) {
        guard id.allSatisfy({ $0.isLetter || $0.isNumber || $0 == "-" }) else { return }
        writing.async {
            Probe.write(["id": id, "t": Date().timeIntervalSince1970].merging(reply) { $1 },
                        to: self.answers.appendingPathComponent("\(id).json"))
        }
    }

    // ---- the log file ---------------------------------------------------------------------------------------

    func append(_ record: [String: Any]) {
        var record = record
        record["t"] = record["t"] ?? Date().timeIntervalSince1970
        record["pid"] = pid
        if let message = record["message"] as? String, message.utf8.count > Probe.maxLine {
            record["message"] = String(decoding: Array(message.utf8.prefix(Probe.maxLine)), as: UTF8.self) + "…"
        }
        guard var line = try? JSONSerialization.data(withJSONObject: record, options: [.sortedKeys]) else { return }
        line.append(10)
        writing.async { self.write(line) }
    }

    private func write(_ line: Data) {
        if handle == nil || size + line.count > Probe.maxBytes {
            open(rotating: handle != nil)
        }
        guard let handle else { return }
        do {
            try handle.write(contentsOf: line)
            size += line.count
        } catch {
            try? handle.close()
            self.handle = nil
        }
    }

    private func open(rotating: Bool) {
        let files = FileManager.default
        try? handle?.close()
        handle = nil
        if rotating {
            try? files.removeItem(at: older)
            try? files.moveItem(at: log, to: older)
        }
        if !files.fileExists(atPath: log.path) {
            files.createFile(atPath: log.path, contents: nil)
        }
        guard let opened = try? FileHandle(forWritingTo: log) else { return }
        size = Int((try? opened.seekToEnd()) ?? 0)
        handle = opened
    }

    // ---- stdout and stderr ----------------------------------------------------------------------------------

    /// Send what is written to `fd` through a pipe, copying each line to the log, and passing it all on to where it
    /// went before, such as Xcode's console.
    private func capture(_ fd: Int32, as source: String) {
        if fd == STDOUT_FILENO {
            setvbuf(stdout, nil, _IOLBF, 0)  // print() lines arrive as they are printed, not when a buffer fills
        }
        var ends: [Int32] = [0, 0]
        guard pipe(&ends) == 0 else { return }
        let original = dup(fd)
        guard original >= 0, dup2(ends[1], fd) >= 0 else {
            close(ends[0])
            close(ends[1])
            return
        }
        close(ends[1])
        let reader = ends[0]
        let thread = Thread { [self] in
            var buffer = [UInt8](repeating: 0, count: 4096)
            var pending: [UInt8] = []
            while true {
                let count = read(reader, &buffer, buffer.count)
                if count <= 0 { break }
                buffer.withUnsafeBytes { _ = Darwin.write(original, $0.baseAddress, count) }
                pending.append(contentsOf: buffer[0..<count])
                while let newline = pending.firstIndex(of: 10) {
                    emit(pending[..<newline], source)
                    pending.removeSubrange(...newline)
                }
                if pending.count > Probe.maxLine {
                    emit(pending[...], source)
                    pending.removeAll()
                }
            }
        }
        thread.name = "ios-session-ctl.probe.\(source)"
        thread.start()
    }

    private func emit(_ bytes: ArraySlice<UInt8>, _ source: String) {
        append(["source": source, "message": String(decoding: bytes, as: UTF8.self)])
    }

    // ---- os_log and Logger ----------------------------------------------------------------------------------

    private func readLog() {
        let store: OSLogStore
        do {
            store = try OSLogStore(scope: .currentProcessIdentifier)
        } catch {
            append(["source": "probe", "level": "error", "message": "cannot read the app's log: \(error)"])
            return
        }
        every(1.0, on: logReading) { [weak self] in self?.copyLog(store) }
    }

    /// The entries since the last copied: the first time, all of this process's.
    private func copyLog(_ store: OSLogStore) {
        let position = last.map { store.position(date: $0) }
        guard let entries = try? store.getEntries(at: position) else { return }
        for case let entry as OSLogEntryLog in entries {
            let key = "\(entry.date.timeIntervalSince1970)|\(entry.subsystem)|\(entry.composedMessage)"
            if let last {
                if entry.date < last || (entry.date == last && seen.contains(key)) { continue }
            }
            if let last, entry.date == last {
                seen.insert(key)
            } else {
                last = entry.date
                seen = [key]
            }
            if !systemLog && entry.subsystem.hasPrefix("com.apple.") { continue }
            append([
                "source": "log", "level": Probe.level(entry.level), "subsystem": entry.subsystem,
                "category": entry.category, "message": entry.composedMessage, "t": entry.date.timeIntervalSince1970,
            ])
        }
    }

    static func level(_ level: OSLogEntryLog.Level) -> String {
        switch level {
        case .debug: return "debug"
        case .info: return "info"
        case .notice: return "notice"
        case .error: return "error"
        case .fault: return "fault"
        default: return "default"
        }
    }
}
#endif
