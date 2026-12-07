// What the runner does for a request. Points are in screen points, with the origin at the top left.
//
//   ping                                   version, process id, running time
//   state     app                          the app's state: notRunning, background, suspended, foreground, ...
//   front     apps                         the first of them in front, else SpringBoard
//   dump      app [keys root]              the app's elements as a tree, if it is in front; and any system alert
//   query     app [type id label contains limit]   elements found by XCUITest's search, without their children
//   tap       x y [app expect]             tap a point, if `expect` (type, id, label, frame) is still at its frame
//   type      text [app field clear submit]  type into the field (tapped first) or into whatever has the focus
//   press     key                          home, volumeup, volumedown; enter, delete, tab, escape, space on the keyboard
//   swipe     x1 y1 x2 y2 [seconds]
//   launch    app [arguments]              start it afresh; activate: bring it to the front; terminate: end it
//   host      arguments [allow timeout]    start the host app for a job, press the system's allowed buttons, return
//                                          the job's result
//   dirty                                  test files were added: remove them on exiting by itself
//   stop                                  handled by the server: the runner exits

import XCTest

final class Ops {
    private let host: String
    private let started = Date()
    private let springboard = XCUIApplication(bundleIdentifier: "com.apple.springboard")
    // The app the last request named, to bring back after a job of the host app.
    private var lastApp: String?
    // Whether test pictures or files may be on the device, for the runner to remove when it exits.
    private(set) var dirty = false

    // Views that other processes draw in an app, which a snapshot of the whole app can miss. Each is read by itself.
    private let remoteRoots = ["Browse View (Picker)"]

    init(host: String) { self.host = host }

    func handle(_ request: [String: Any]) -> [String: Any] {
        Runner.issues = []
        let op = request["op"] as? String ?? ""
        if let app = request["app"] as? String, !app.isEmpty, app != host { lastApp = app }
        var answer: [String: Any]
        do {
            answer = try perform(op, request)
        } catch let failure as OpError {
            answer = ["error": failure.message, "code": failure.code]
        } catch {
            answer = ["error": "\(error)", "code": "failed"]
        }
        if answer["error"] == nil, !Runner.issues.isEmpty {
            answer = ["error": Runner.issues.joined(separator: "; "), "code": "xctest"]
        }
        return answer
    }

    private func perform(_ op: String, _ r: [String: Any]) throws -> [String: Any] {
        switch op {
        case "ping":
            return ["version": runnerVersion, "pid": Int(getpid()), "seconds": Date().timeIntervalSince(started)]
        case "state":
            return ["state": stateName(try app(r).state)]
        case "dump":
            return try dump(r)
        case "tap":
            return try tap(r)
        case "type":
            return try type(r)
        case "press":
            return try press(r)
        case "swipe":
            return try swipe(r)
        case "launch":
            let target = try app(r)
            target.launchArguments = r["arguments"] as? [String] ?? []
            target.launch()
            return ["state": stateName(target.state)]
        case "activate":
            let target = try app(r)
            target.activate()
            return ["state": stateName(target.state)]
        case "terminate":
            let target = try app(r)
            target.terminate()
            return ["state": stateName(target.state)]
        case "host":
            return try hostJob(r)
        case "query":
            return try query(r)
        case "front":
            return front(r)
        case "dirty":
            dirty = true
            return ["ok": true]
        default:
            throw OpError("unknown op \(op)", "bad-request")
        }
    }

    // ---- looking -----------------------------------------------------------------------------------------------

    private func app(_ r: [String: Any]) throws -> XCUIApplication {
        guard let id = r["app"] as? String, !id.isEmpty else { throw OpError("which app? give its bundle id", "bad-request") }
        return XCUIApplication(bundleIdentifier: id)
    }

    private func dump(_ r: [String: Any]) throws -> [String: Any] {
        let target = try app(r)
        let state = target.state
        var answer: [String: Any] = ["state": stateName(state)]
        if state == .runningForeground {
            let keys = r["keys"] as? Bool ?? false
            if let root = r["root"] as? String {
                let element = target.descendants(matching: .any).matching(
                    NSPredicate(format: "identifier == %@ OR label == %@", root, root)).firstMatch
                answer["tree"] = encode(try element.snapshot(), keys: keys)
            } else {
                var tree = encode(try target.snapshot(), keys: keys)
                var extra: [[String: Any]] = []
                for root in remoteRoots {
                    let element = target.descendants(matching: .any).matching(identifier: root).firstMatch
                    if element.exists, let snapshot = try? element.snapshot() {
                        extra.append(encode(snapshot, keys: keys))
                    }
                }
                if !extra.isEmpty {
                    tree["children"] = (tree["children"] as? [[String: Any]] ?? []) + extra
                }
                answer["tree"] = tree
            }
            let keyboard = target.keyboards.firstMatch
            if keyboard.exists {
                let f = keyboard.frame
                answer["keyboard"] = [round(f.minX), round(f.minY), round(f.width), round(f.height)]
            }
        }
        answer["alert"] = systemAlert()
        return answer
    }

    // Elements found by XCUITest's own search, which reaches into views that other processes draw in the app, such as
    // the system pickers, even where a snapshot from the top does not.
    private func query(_ r: [String: Any]) throws -> [String: Any] {
        let target = try app(r)
        var parts: [String] = []
        var args: [Any] = []
        if let id = r["id"] as? String { parts.append("identifier == %@"); args.append(id) }
        if let label = r["label"] as? String { parts.append("label == %@"); args.append(label) }
        if let contains = r["contains"] as? String {
            parts.append("(label CONTAINS[c] %@ OR identifier CONTAINS[c] %@ OR value CONTAINS[c] %@)")
            args += [contains, contains, contains]
        }
        let type = (r["type"] as? String).flatMap { name in typeNames.first(where: { $0.value == name })?.key }
            .flatMap { XCUIElement.ElementType(rawValue: $0) } ?? .any
        var found = target.descendants(matching: type)
        if !parts.isEmpty {
            found = found.matching(NSPredicate(format: parts.joined(separator: " AND "), argumentArray: args))
        }
        let limit = (r["limit"] as? Int) ?? 50
        var elements: [[String: Any]] = []
        for element in found.allElementsBoundByIndex.prefix(limit) {
            if let snapshot = try? element.snapshot() {
                var node = encode(snapshot, keys: false)
                node.removeValue(forKey: "children")
                elements.append(node)
            }
        }
        return ["elements": elements]
    }

    // The first of these apps that is in front; SpringBoard if none is, as on the home screen.
    private func front(_ r: [String: Any]) -> [String: Any] {
        for id in r["apps"] as? [String] ?? [] where XCUIApplication(bundleIdentifier: id).state == .runningForeground {
            return ["app": id]
        }
        return ["app": "com.apple.springboard"]
    }

    // A system alert, such as a permission prompt, belongs to SpringBoard, not to the app it is about.
    private func systemAlert() -> Any {
        let alert = springboard.alerts.firstMatch
        guard alert.exists, let snapshot = try? alert.snapshot() else { return NSNull() }
        return encode(snapshot, keys: false)
    }

    private func encode(_ s: XCUIElementSnapshot, keys: Bool) -> [String: Any] {
        var node: [String: Any] = ["type": typeName(s.elementType)]
        if !s.identifier.isEmpty { node["id"] = s.identifier }
        if !s.label.isEmpty { node["label"] = s.label }
        if !s.title.isEmpty { node["title"] = s.title }
        if let value = s.value {
            let text = "\(value)"
            if !text.isEmpty { node["value"] = text }
        }
        if let placeholder = s.placeholderValue, !placeholder.isEmpty { node["placeholder"] = placeholder }
        let f = s.frame
        node["frame"] = [round(f.minX), round(f.minY), round(f.width), round(f.height)]
        if !s.isEnabled { node["enabled"] = false }
        if s.isSelected { node["selected"] = true }
        if s.elementType == .keyboard && !keys { return node }
        let children = s.children.map { encode($0, keys: keys) }
        if !children.isEmpty { node["children"] = children }
        return node
    }

    private func round(_ v: CGFloat) -> Double { (Double(v) * 10).rounded() / 10 }

    // ---- acting ------------------------------------------------------------------------------------------------

    private func point(_ r: [String: Any], _ x: String, _ y: String) throws -> CGVector {
        guard let px = number(r[x]), let py = number(r[y]) else { throw OpError("\(x) and \(y) are required", "bad-request") }
        return CGVector(dx: px, dy: py)
    }

    private func number(_ v: Any?) -> Double? {
        if let n = v as? NSNumber { return n.doubleValue }
        if let s = v as? String { return Double(s) }
        return nil
    }

    // The coordinate space of the whole screen. SpringBoard is always there, and spans it.
    private func screen(_ offset: CGVector) -> XCUICoordinate {
        springboard.coordinate(withNormalizedOffset: .zero).withOffset(offset)
    }

    // Whether an element like `expect` is still where it was. The tree is read again, so this costs one snapshot.
    private func stillThere(_ target: XCUIApplication, _ expect: [String: Any]) throws -> Bool {
        let snapshot = try target.snapshot()
        let want = expect["frame"] as? [Double] ?? []
        func same(_ s: XCUIElementSnapshot) -> Bool {
            guard typeName(s.elementType) == expect["type"] as? String,
                  s.identifier == (expect["id"] as? String ?? ""),
                  s.label == (expect["label"] as? String ?? ""), want.count == 4 else { return false }
            let f = s.frame
            return abs(Double(f.minX) - want[0]) < 1 && abs(Double(f.minY) - want[1]) < 1
                && abs(Double(f.width) - want[2]) < 1 && abs(Double(f.height) - want[3]) < 1
        }
        func search(_ s: XCUIElementSnapshot) -> Bool {
            same(s) || s.children.contains(where: search)
        }
        return search(snapshot)
    }

    private func tap(_ r: [String: Any]) throws -> [String: Any] {
        let at = try point(r, "x", "y")
        if let expect = r["expect"] as? [String: Any] {
            let target = try app(r)
            guard target.state == .runningForeground else { throw OpError("the app is not in front", "stale") }
            guard try stillThere(target, expect) else { throw OpError("the element has moved or changed", "stale") }
        }
        screen(at).tap()
        return ["ok": true]
    }

    private func type(_ r: [String: Any]) throws -> [String: Any] {
        let target = try app(r)
        guard let text = r["text"] as? String else { throw OpError("text is required", "bad-request") }
        if let field = r["field"] as? [String: Any], let frame = field["frame"] as? [Double], frame.count == 4 {
            // A field in a system picker may not be in the app's snapshot: the caller found it by a query instead.
            if r["check"] as? Bool != false {
                guard try stillThere(target, field) else { throw OpError("the field has moved or changed", "stale") }
            }
            // Tapped in the middle: the ends of a field may hold buttons, such as a search field's microphone.
            screen(CGVector(dx: frame[0] + frame[2] / 2, dy: frame[1] + frame[3] / 2)).tap()
            // The keyboard of a field in a system picker, such as the Files picker's search, may be in SpringBoard's
            // tree and not the app's.
            let deadline = Date().addingTimeInterval(3)
            func shown() -> Bool { target.keyboards.firstMatch.exists || springboard.keyboards.firstMatch.exists }
            while !shown() && Date() < deadline { Thread.sleep(forTimeInterval: 0.2) }
            guard shown() else {
                throw OpError("no keyboard came up for the field", "no-keyboard")
            }
            if r["clear"] as? Bool ?? true {
                let current = (field["value"] as? String) ?? ""
                if !current.isEmpty {
                    // Select all, wherever the caret went, and delete it.
                    target.typeKey("a", modifierFlags: .command)
                    target.typeText(XCUIKeyboardKey.delete.rawValue)
                }
            } else {
                target.typeKey(XCUIKeyboardKey.downArrow.rawValue, modifierFlags: .command)  // to the end
            }
        }
        target.typeText(text)
        if r["submit"] as? Bool ?? false { target.typeText("\n") }
        return ["ok": true]
    }

    private func press(_ r: [String: Any]) throws -> [String: Any] {
        let key = (r["key"] as? String ?? "").lowercased()
        let device = XCUIDevice.shared
        switch key {
        case "home": device.press(.home)
        #if !targetEnvironment(simulator)
        case "volumeup": device.press(.volumeUp)
        case "volumedown": device.press(.volumeDown)
        #endif
        default:
            let keys = ["enter": "\n", "return": "\n", "delete": XCUIKeyboardKey.delete.rawValue,
                        "tab": "\t", "escape": XCUIKeyboardKey.escape.rawValue, "space": " "]
            guard let typed = keys[key] else { throw OpError("unknown key \(key)", "bad-request") }
            try app(r).typeText(typed)
        }
        return ["ok": true]
    }

    private func swipe(_ r: [String: Any]) throws -> [String: Any] {
        let from = try point(r, "x1", "y1")
        let to = try point(r, "x2", "y2")
        let seconds = max(0.05, number(r["seconds"]) ?? 0.3)
        let distance = hypot(to.dx - from.dx, to.dy - from.dy)
        let velocity = XCUIGestureVelocity(max(100, distance / seconds))
        screen(from).press(forDuration: 0.05, thenDragTo: screen(to), withVelocity: velocity, thenHoldForDuration: 0.05)
        return ["ok": true]
    }

    // ---- the host app's jobs -----------------------------------------------------------------------------------

    private func hostJob(_ r: [String: Any]) throws -> [String: Any] {
        guard !host.isEmpty else { throw OpError("the runner was started without ISC_HOST", "bad-request") }
        let app = XCUIApplication(bundleIdentifier: host)
        let arguments = r["arguments"] as? [String] ?? []
        app.launchArguments = arguments
        let previous = lastApp.map { XCUIApplication(bundleIdentifier: $0) }.flatMap { $0.state == .runningForeground ? $0 : nil }
        if arguments.contains("add-photo") { dirty = true }
        let allow = Set(r["allow"] as? [String] ?? [])
        let deadline = Date().addingTimeInterval(number(r["timeout"]) ?? 30)
        app.launch()
        let result = app.descendants(matching: .any)["isc.result"]
        var pressed: [String] = []
        while Date() < deadline {
            if result.exists {
                let label = result.label
                let answer = (try? JSONSerialization.jsonObject(with: Data(label.utf8))) as? [String: Any] ?? ["raw": label]
                if arguments.contains("cleanup"), answer["ok"] as? Bool == true { dirty = false }
                previous?.activate()
                return ["result": answer, "pressed": pressed]
            }
            // The photo library's prompts: some are SpringBoard's, some are shown inside the app.
            for owner in [springboard, app] {
                let alert = owner.alerts.firstMatch
                guard alert.exists else { continue }
                if let button = alert.buttons.allElementsBoundByIndex.first(where: { allow.contains($0.label) }) {
                    pressed.append(button.label)
                    button.tap()
                } else {
                    let labels = alert.buttons.allElementsBoundByIndex.map(\.label)
                    throw OpError("a system alert asks \"\(alert.label)\" with \(labels); none of them is allowed here", "alert")
                }
            }
            Thread.sleep(forTimeInterval: 0.2)
        }
        throw OpError("the host app gave no result in time", "timeout")
    }
}

struct OpError: Error {
    let message: String
    let code: String
    init(_ message: String, _ code: String) {
        self.message = message
        self.code = code
    }
}

func stateName(_ state: XCUIApplication.State) -> String {
    switch state {
    case .notRunning: return "notRunning"
    case .runningBackgroundSuspended: return "suspended"
    case .runningBackground: return "background"
    case .runningForeground: return "foreground"
    default: return "unknown"
    }
}

private let typeNames: [UInt: String] = [
    0: "any", 1: "other", 2: "application", 3: "group", 4: "window", 5: "sheet", 6: "drawer", 7: "alert", 8: "dialog",
    9: "button", 10: "radioButton", 11: "radioGroup", 12: "checkBox", 13: "disclosureTriangle", 14: "popUpButton",
    15: "comboBox", 16: "menuButton", 17: "toolbarButton", 18: "popover", 19: "keyboard", 20: "key",
    21: "navigationBar", 22: "tabBar", 23: "tabGroup", 24: "toolbar", 25: "statusBar", 26: "table", 27: "tableRow",
    28: "tableColumn", 29: "outline", 30: "outlineRow", 31: "browser", 32: "collectionView", 33: "slider",
    34: "pageIndicator", 35: "progressIndicator", 36: "activityIndicator", 37: "segmentedControl", 38: "picker",
    39: "pickerWheel", 40: "switch", 41: "toggle", 42: "link", 43: "image", 44: "icon", 45: "searchField",
    46: "scrollView", 47: "scrollBar", 48: "staticText", 49: "textField", 50: "secureTextField", 51: "datePicker",
    52: "textView", 53: "menu", 54: "menuItem", 55: "menuBar", 56: "menuBarItem", 57: "map", 58: "webView",
    59: "incrementArrow", 60: "decrementArrow", 61: "timeline", 62: "ratingIndicator", 63: "valueIndicator",
    64: "splitGroup", 65: "splitter", 66: "relevanceIndicator", 67: "colorWell", 68: "helpTag", 69: "matte",
    70: "dockItem", 71: "ruler", 72: "rulerMarker", 73: "grid", 74: "levelIndicator", 75: "cell", 76: "layoutArea",
    77: "layoutItem", 78: "handle", 79: "stepper", 80: "tab", 81: "touchBar", 82: "statusItem",
]

func typeName(_ type: XCUIElement.ElementType) -> String {
    typeNames[type.rawValue] ?? "type\(type.rawValue)"
}
