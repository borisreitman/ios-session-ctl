// The runner's host app. It holds no test logic. It exists for three things:
//
//  - the UI-test runner needs a target app;
//  - its Documents folder is shown in the Files app (On My iPhone > Session Ctl), so the system file picker finds what
//    `add-file` puts there;
//  - it holds the photo library permission, so it adds the test pictures and removes them again.
//
// The runner starts it with arguments for one job, and reads the outcome from the element `isc.result`, whose label is
// JSON: {"ok": true, ...} or {"ok": false, "error": "..."}.
//
//   -isc-op add-photo -isc-file <name in Library/Caches/isc-inbox> -isc-date <seconds since 1970> [-isc-tag <tag>]
//   -isc-op remove-photos [-isc-tag <tag>]    the pictures this app added with that tag, or all; the system asks to
//                                             confirm
//   -isc-op remove-files [-isc-path <path under Documents>]     that file or folder; all of Documents without one
//   -isc-op cleanup                  remove-files for all, the inbox, then remove-photos

import Photos
import SwiftUI

@main
struct HostApp: App {
    @StateObject private var job = Job()

    var body: some Scene {
        WindowGroup {
            VStack(spacing: 12) {
                Text("ios-session-ctl").font(.headline)
                Text("Test pictures and files live here. Nothing to do by hand.")
                    .font(.footnote)
                    .multilineTextAlignment(.center)
                if let result = job.result {
                    Text(result)
                        .font(.caption2.monospaced())
                        .accessibilityIdentifier("isc.result")
                        .accessibilityLabel(result)
                }
            }
            .padding()
            .task { await job.run(ProcessInfo.processInfo.arguments) }
        }
    }
}

@MainActor
final class Job: ObservableObject {
    @Published var result: String?

    func run(_ arguments: [String]) async {
        guard let op = value(arguments, "-isc-op") else { return }
        var answer: [String: Any]
        do {
            answer = try await perform(op, arguments)
            answer["ok"] = true
        } catch {
            answer = ["ok": false, "error": "\(error)"]
        }
        answer["op"] = op
        let data = (try? JSONSerialization.data(withJSONObject: answer, options: [.sortedKeys])) ?? Data()
        result = String(decoding: data, as: UTF8.self)
    }

    private func perform(_ op: String, _ arguments: [String]) async throws -> [String: Any] {
        switch op {
        case "add-photo":
            guard let file = value(arguments, "-isc-file"), let date = value(arguments, "-isc-date").flatMap(Double.init)
            else { throw Failure("add-photo needs -isc-file and -isc-date") }
            let tag = value(arguments, "-isc-tag") ?? ""
            return try await addPhoto(Store.inbox.appendingPathComponent(file), Date(timeIntervalSince1970: date), tag)
        case "remove-photos":
            return try await removePhotos(value(arguments, "-isc-tag"))
        case "remove-files":
            return try removeFiles(value(arguments, "-isc-path"))
        case "cleanup":
            var answer = try removeFiles(nil)
            try? FileManager.default.removeItem(at: Store.inbox)
            answer["photos"] = try await removePhotos(nil)["removed"]
            return answer
        default:
            throw Failure("unknown op \(op)")
        }
    }

    private func value(_ arguments: [String], _ name: String) -> String? {
        guard let i = arguments.firstIndex(of: name), i + 1 < arguments.count else { return nil }
        return arguments[i + 1]
    }

    // ---- pictures ----------------------------------------------------------------------------------------------

    private func authorize() async throws {
        var status = PHPhotoLibrary.authorizationStatus(for: .readWrite)
        if status == .notDetermined {
            status = await PHPhotoLibrary.requestAuthorization(for: .readWrite)
        }
        guard status == .authorized else {
            throw Failure("no full access to the photo library (\(status.rawValue)); allow it in Settings > Session Ctl > Photos")
        }
    }

    private func addPhoto(_ file: URL, _ date: Date, _ tag: String) async throws -> [String: Any] {
        guard FileManager.default.fileExists(atPath: file.path) else { throw Failure("no file \(file.lastPathComponent) in the inbox") }
        defer { try? FileManager.default.removeItem(at: file) }
        try await authorize()
        var identifier: String?
        try await PHPhotoLibrary.shared().performChanges {
            let request = PHAssetCreationRequest.forAsset()
            let options = PHAssetResourceCreationOptions()
            options.originalFilename = file.lastPathComponent
            request.addResource(with: .photo, fileURL: file, options: options)
            request.creationDate = date
            identifier = request.placeholderForCreatedAsset?.localIdentifier
        }
        guard let identifier else { throw Failure("the photo library gave no identifier") }
        Store.addPhoto(identifier, tag)
        return ["id": identifier, "date": date.timeIntervalSince1970]
    }

    private func removePhotos(_ tag: String?) async throws -> [String: Any] {
        let chosen = Store.photos().filter { tag == nil || $0.tag == tag }
        let ids = chosen.map(\.id)
        if ids.isEmpty { return ["removed": 0] }
        try await authorize()
        let assets = PHAsset.fetchAssets(withLocalIdentifiers: ids, options: nil)
        if assets.count > 0 {
            // The system asks the person to confirm; the runner presses Delete.
            try await PHPhotoLibrary.shared().performChanges { PHAssetChangeRequest.deleteAssets(assets) }
        }
        Store.forgetPhotos(Set(ids))
        return ["removed": assets.count]
    }

    // ---- files -------------------------------------------------------------------------------------------------

    private func removeFiles(_ path: String?) throws -> [String: Any] {
        let manager = FileManager.default
        let documents = Store.documents.standardizedFileURL
        if let path, !path.isEmpty {
            let target = documents.appendingPathComponent(path).standardizedFileURL
            guard target.path.hasPrefix(documents.path + "/") else { throw Failure("\(path) is outside Documents") }
            guard manager.fileExists(atPath: target.path) else { return ["removed": 0] }
            try manager.removeItem(at: target)
            // Folders this leaves empty go too, up to Documents.
            var folder = target.deletingLastPathComponent()
            while folder.path != documents.path,
                  (try? manager.contentsOfDirectory(atPath: folder.path))?.isEmpty == true {
                try manager.removeItem(at: folder)
                folder = folder.deletingLastPathComponent()
            }
            return ["removed": 1]
        }
        let items = (try? manager.contentsOfDirectory(at: documents, includingPropertiesForKeys: nil)) ?? []
        for item in items { try manager.removeItem(at: item) }
        return ["removed": items.count]
    }
}

struct Failure: Error, CustomStringConvertible {
    let description: String
    init(_ description: String) { self.description = description }
}

// Where things are, and which pictures this app added. The list is in Library, which the Files app does not show.
enum Store {
    static var documents: URL { FileManager.default.urls(for: .documentDirectory, in: .userDomainMask)[0] }
    static var library: URL { FileManager.default.urls(for: .libraryDirectory, in: .userDomainMask)[0] }
    static var inbox: URL { library.appendingPathComponent("Caches/isc-inbox") }
    static var photoList: URL { library.appendingPathComponent("isc-photos.json") }

    struct Photo: Codable {
        let id: String
        let tag: String
    }

    static func photos() -> [Photo] {
        guard let data = try? Data(contentsOf: photoList) else { return [] }
        return (try? JSONDecoder().decode([Photo].self, from: data)) ?? []
    }

    static func save(_ photos: [Photo]) {
        try? JSONEncoder().encode(photos).write(to: photoList, options: .atomic)
    }

    static func addPhoto(_ id: String, _ tag: String) {
        save(photos() + [Photo(id: id, tag: tag)])
    }

    static func forgetPhotos(_ ids: Set<String>) {
        save(photos().filter { !ids.contains($0.id) })
    }
}
