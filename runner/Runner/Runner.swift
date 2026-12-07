// The resident runner: one UI test that does not end until it is told to, or is idle. It serves requests from the
// computer that started it (see Server.swift) and acts through XCUITest, on any app.
//
// Settings come from the environment, which `xcodebuild` passes on from its TEST_RUNNER_ variables:
//
//   ISC_PORT       the port to listen on
//   ISC_BIND       the address to listen on: 127.0.0.1 on a simulator, the device's tunnel address on a device
//   ISC_CLI_KEY    the computer's Ed25519 public key, base64 of its 32 bytes. Only requests it signed are obeyed
//   ISC_IDLE       seconds without a request before it exits; default 600
//   ISC_HOST       the host app's bundle id
//
// It prints one line for the computer, which reads the output of `xcodebuild`:
//
//   ISC-READY {"version": ..., "port": ..., "key": <its own public key for this start>}

import XCTest

let runnerVersion = "1"

final class Runner: XCTestCase {
    // Failures that XCUITest records while a request is being handled, so the request can report them. They are not
    // passed on, so the test itself never fails and the runner keeps going.
    static var issues: [String] = []

    override func record(_ issue: XCTIssue) {
        Runner.issues.append(issue.compactDescription)
    }

    func testServe() throws {
        continueAfterFailure = true
        let env = ProcessInfo.processInfo.environment
        guard let port = env["ISC_PORT"].flatMap(UInt16.init), let key = env["ISC_CLI_KEY"] else {
            print("ISC-FAILED {\"error\": \"ISC_PORT and ISC_CLI_KEY are required\"}")
            return
        }
        let idle = env["ISC_IDLE"].flatMap(Double.init) ?? 600
        let ops = Ops(host: env["ISC_HOST"] ?? "")
        let server: Server
        do {
            server = try Server(bind: env["ISC_BIND"] ?? "127.0.0.1", port: port, cliKey: key, idle: idle) { request in
                // Each request runs on the main thread, one at a time, as XCUITest wants.
                DispatchQueue.main.sync { ops.handle(request) }
            }
        } catch {
            print("ISC-FAILED \(json(["error": "\(error)"]))")
            return
        }
        print("ISC-READY \(json(["version": runnerVersion, "port": Int(port), "key": server.publicKey, "pid": Int(getpid())]))")
        fflush(stdout)
        while !server.finished {
            RunLoop.main.run(mode: .default, before: Date(timeIntervalSinceNow: 0.2))
        }
        // Test pictures and files go with the runner, when it ends by itself.
        if ops.dirty, server.finishReason == "idle" {
            let cleaned = ops.handle(["op": "host", "arguments": ["-isc-op", "cleanup"], "allow": ["Delete"], "timeout": 30])
            print("ISC-CLEANUP \(json(cleaned))")
        }
        print("ISC-EXIT \(json(["reason": server.finishReason]))")
        fflush(stdout)
    }
}

func json(_ value: Any) -> String {
    guard let data = try? JSONSerialization.data(withJSONObject: value, options: [.sortedKeys]) else { return "{}" }
    return String(decoding: data, as: UTF8.self)
}
