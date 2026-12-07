// One signed request per connection, in lines of JSON, as android-session-ctl's helper does. Both ends sign with
// Ed25519 and no key is shared. New nonces make each signature good once.
//
//   CLI:    {"nonce": <random>}
//   runner: {"nonce": <random>, "signature": over "runner", the CLI's nonce and its own}
//   CLI:    {"request": <the request, as a string of JSON>, "signature": over "cli", both nonces and that string}
//   runner: the answer, one line of JSON. It is not signed.
//
// The parts signed are joined with "\n".

import CryptoKit
import Foundation

final class Server {
    let publicKey: String
    private(set) var finished = false
    private(set) var finishReason = ""

    private let own = Curve25519.Signing.PrivateKey()
    private let cli: Curve25519.Signing.PublicKey
    private let handler: ([String: Any]) -> [String: Any]
    private let idle: Double
    private var lastRequest = Date()
    private var busy = false
    private let lock = NSLock()
    private var listener: Int32 = -1

    init(bind: String, port: UInt16, cliKey: String, idle: Double, handler: @escaping ([String: Any]) -> [String: Any]) throws {
        guard let raw = Data(base64Encoded: cliKey), let key = try? Curve25519.Signing.PublicKey(rawRepresentation: raw) else {
            throw ServerError("ISC_CLI_KEY is not a base64 Ed25519 public key")
        }
        cli = key
        publicKey = own.publicKey.rawRepresentation.base64EncodedString()
        self.handler = handler
        self.idle = idle
        listener = try Server.listen(bind, port)
        Thread { [weak self] in self?.accept() }.start()
        Thread { [weak self] in self?.watchIdle() }.start()
    }

    func finish(_ reason: String) {
        lock.lock()
        defer { lock.unlock() }
        if finished { return }
        finishReason = reason
        finished = true
        close(listener)
    }

    private static func listen(_ host: String, _ port: UInt16) throws -> Int32 {
        var hints = addrinfo()
        hints.ai_flags = AI_NUMERICHOST | AI_PASSIVE
        hints.ai_socktype = SOCK_STREAM
        var info: UnsafeMutablePointer<addrinfo>?
        guard getaddrinfo(host, String(port), &hints, &info) == 0, let first = info else {
            throw ServerError("cannot use the address \(host)")
        }
        defer { freeaddrinfo(info) }
        let fd = socket(first.pointee.ai_family, SOCK_STREAM, 0)
        guard fd >= 0 else { throw ServerError("socket: \(String(cString: strerror(errno)))") }
        var yes: Int32 = 1
        setsockopt(fd, SOL_SOCKET, SO_REUSEADDR, &yes, socklen_t(MemoryLayout<Int32>.size))
        guard bind(fd, first.pointee.ai_addr, first.pointee.ai_addrlen) == 0 else {
            let message = String(cString: strerror(errno))
            close(fd)
            throw ServerError("cannot listen on \(host) port \(port): \(message)")
        }
        guard Darwin.listen(fd, 8) == 0 else {
            close(fd)
            throw ServerError("listen: \(String(cString: strerror(errno)))")
        }
        return fd
    }

    private func accept() {
        while !finished {
            let fd = Darwin.accept(listener, nil, nil)
            if fd < 0 {
                if finished { return }
                continue
            }
            Thread { [weak self] in
                self?.serve(fd)
                close(fd)
            }.start()
        }
    }

    private func watchIdle() {
        while !finished {
            Thread.sleep(forTimeInterval: min(5, max(0.5, idle / 4)))
            lock.lock()
            let quiet = !busy && Date().timeIntervalSince(lastRequest) >= idle
            lock.unlock()
            if quiet { finish("idle") }
        }
    }

    private func serve(_ fd: Int32) {
        var timeout = timeval(tv_sec: 10, tv_usec: 0)
        setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &timeout, socklen_t(MemoryLayout<timeval>.size))
        let reader = LineReader(fd)
        guard let hello = reader.next().flatMap(Server.object), let theirs = hello["nonce"] as? String else { return }
        let mine = UUID().uuidString.replacingOccurrences(of: "-", with: "").lowercased()
        guard let signature = try? own.signature(for: Data("runner\n\(theirs)\n\(mine)".utf8)) else { return }
        send(fd, ["nonce": mine, "signature": signature.base64EncodedString()])

        guard let signed = reader.next().flatMap(Server.object),
              let body = signed["request"] as? String,
              let given = (signed["signature"] as? String).flatMap({ Data(base64Encoded: $0) }) else { return }
        guard cli.isValidSignature(given, for: Data("cli\n\(theirs)\n\(mine)\n\(body)".utf8)) else {
            send(fd, ["error": "not signed by the computer that started this runner", "code": "key"])
            return
        }
        guard let request = Server.object(body) else {
            send(fd, ["error": "the request is not a JSON object", "code": "bad-request"])
            return
        }

        lock.lock()
        busy = true
        lastRequest = Date()
        lock.unlock()
        defer {
            lock.lock()
            busy = false
            lastRequest = Date()
            lock.unlock()
        }
        if request["op"] as? String == "stop" {
            send(fd, ["ok": true])
            finish("stop")
            return
        }
        send(fd, handler(request))
    }

    private func send(_ fd: Int32, _ value: [String: Any]) {
        let data = Data((json(value) + "\n").utf8)
        data.withUnsafeBytes { buffer in
            var offset = 0
            while offset < buffer.count {
                let sent = Darwin.send(fd, buffer.baseAddress! + offset, buffer.count - offset, 0)
                if sent <= 0 { return }
                offset += sent
            }
        }
    }

    private static func object(_ line: String) -> [String: Any]? {
        (try? JSONSerialization.jsonObject(with: Data(line.utf8))) as? [String: Any]
    }
}

struct ServerError: Error, CustomStringConvertible {
    let description: String
    init(_ description: String) { self.description = description }
}

final class LineReader {
    private let fd: Int32
    private var buffer = Data()

    init(_ fd: Int32) { self.fd = fd }

    func next() -> String? {
        while true {
            if let newline = buffer.firstIndex(of: 10) {
                let line = buffer[buffer.startIndex..<newline]
                buffer.removeSubrange(buffer.startIndex...newline)
                return String(decoding: line, as: UTF8.self)
            }
            if buffer.count > 4_000_000 { return nil }
            var chunk = [UInt8](repeating: 0, count: 65536)
            let count = recv(fd, &chunk, chunk.count, 0)
            if count <= 0 { return nil }
            buffer.append(contentsOf: chunk[0..<count])
        }
    }
}
