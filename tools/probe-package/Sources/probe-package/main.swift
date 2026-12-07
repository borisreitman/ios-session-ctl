// probe-package add | remove | status <app.xcodeproj> [--target <name>] [--debug <configuration>]...
//               [--branch <branch> | --version <version>]
//
// add: this repository's package, by its URL; its ISCProbe product, linked into the app target; the compilation
// condition ISCPROBE in the Debug configuration (or those given with --debug), for the app's `#if ISCPROBE`; and, in
// every other configuration, ISCProbe.o excluded from the link (EXCLUDED_SOURCE_FILE_NAMES), so that those builds hold
// none of it. Xcode itself links a package product in every configuration.
// remove: all of that, from every target, and the package's pin in Package.resolved.
// status: what is there.
//
// The project is read and written with Tuist's XcodeProj, which writes it as Xcode does. Only project.pbxproj is
// written. The answer is JSON on stdout; an error goes to stderr, with exit status 1.

import Foundation
import PathKit
import XcodeProj

let repositoryURL = "https://github.com/borisreitman/ios-session-ctl"
let productName = "ISCProbe"
let excludedFile = "ISCProbe.o"
let excludedKey = "EXCLUDED_SOURCE_FILE_NAMES"
let flag = "ISCPROBE"
let conditionsKey = "SWIFT_ACTIVE_COMPILATION_CONDITIONS"

struct Failure: Error, CustomStringConvertible {
    let description: String
    init(_ description: String) { self.description = description }
}

func isOurs(_ url: String?) -> Bool {
    var url = (url ?? "").trimmingCharacters(in: .whitespaces).lowercased()
    while url.hasSuffix("/") { url.removeLast() }
    if url.hasSuffix(".git") { url.removeLast(4) }
    return url == repositoryURL.lowercased()
}

// ---- the command line -----------------------------------------------------------------------------------------

struct Options {
    var action = ""
    var project = ""
    var target: String?
    var debug: [String] = []
    var branch: String?
    var version: String?
}

func parse(_ arguments: [String]) throws -> Options {
    var options = Options()
    var positional: [String] = []
    var rest = arguments.makeIterator()
    while let argument = rest.next() {
        func value() throws -> String {
            guard let value = rest.next() else { throw Failure("\(argument) needs a value") }
            return value
        }
        switch argument {
        case "--target": options.target = try value()
        case "--debug": options.debug.append(try value())
        case "--branch": options.branch = try value()
        case "--version": options.version = try value()
        default:
            if argument.hasPrefix("--") { throw Failure("unknown option \(argument)") }
            positional.append(argument)
        }
    }
    let usage = "usage: probe-package add|remove|status <app.xcodeproj> [--target <name>] [--debug <configuration>]... "
        + "[--branch <branch> | --version <version>]"
    guard positional.count == 2, ["add", "remove", "status"].contains(positional[0]) else { throw Failure(usage) }
    if options.branch != nil, options.version != nil { throw Failure("--branch or --version, not both") }
    options.action = positional[0]
    options.project = positional[1]
    if options.debug.isEmpty { options.debug = ["Debug"] }
    return options
}

// ---- build settings that are lists ------------------------------------------------------------------------------

func values(_ setting: BuildSetting?) -> [String] {
    switch setting {
    case let .string(value)?: return value.split(separator: " ").map(String.init)
    case let .array(value)?: return value
    case nil: return []
    }
}

/// Add `token` to a list setting; where it is not set, set it to `fresh`.
func addToken(_ token: String, to key: String, in configuration: XCBuildConfiguration, fresh: String) {
    let setting = configuration.buildSettings[key]
    if values(setting).contains(token) { return }
    switch setting {
    case let .string(value)?: configuration.buildSettings[key] = .string("\(value) \(token)")
    case let .array(value)?: configuration.buildSettings[key] = .array(value + [token])
    case nil: configuration.buildSettings[key] = .string(fresh)
    }
}

/// Take `token` out of a list setting. If nothing, or only $(inherited), is left, the setting goes.
func removeToken(_ token: String, from key: String, in configuration: XCBuildConfiguration) {
    let setting = configuration.buildSettings[key]
    guard values(setting).contains(token) else { return }
    let left = values(setting).filter { $0 != token }
    if left.isEmpty || left == ["$(inherited)"] {
        configuration.buildSettings[key] = nil
    } else if case .array = setting {
        configuration.buildSettings[key] = .array(left)
    } else {
        configuration.buildSettings[key] = .string(left.joined(separator: " "))
    }
}

// ---- the project ------------------------------------------------------------------------------------------------

struct Project {
    let path: Path
    let xcodeproj: XcodeProj
    /// The project file as read, to check what a write changes.
    let original: Data
    var pbxproj: PBXProj { xcodeproj.pbxproj }

    init(_ given: String) throws {
        var path = Path(given).absolute()
        if path.lastComponent == "project.pbxproj" { path = path.parent() }
        guard path.extension == "xcodeproj", (path + "project.pbxproj").isFile else {
            throw Failure("No Xcode project at \(given) (give the .xcodeproj)")
        }
        self.path = path
        original = try (path + "project.pbxproj").read()
        xcodeproj = try XcodeProj(path: path)
    }

    func root() throws -> PBXProject {
        guard let project = try pbxproj.rootProject() else { throw Failure("\(path.lastComponent) has no root project") }
        return project
    }

    func target(_ name: String?) throws -> PBXNativeTarget {
        let targets = try root().targets.compactMap { $0 as? PBXNativeTarget }
        let found = name.map { name in targets.filter { $0.name == name } }
            ?? targets.filter { $0.productType == .application }
        guard found.count == 1 else {
            let what = name.map { "no target named \($0)" } ?? "\(found.count) app targets"
            let names = targets.map(\.name).joined(separator: ", ")
            throw Failure("\(path.lastComponent): \(what). Choose one with --target: \(names)")
        }
        return found[0]
    }

    func configurations(_ target: PBXNativeTarget) -> [XCBuildConfiguration] {
        target.buildConfigurationList?.buildConfigurations ?? []
    }

    func isOurProduct(_ product: XCSwiftPackageProductDependency?) -> Bool {
        guard let product else { return false }
        return product.productName == productName && isOurs(product.package?.repositoryURL)
    }

    func status(_ targetName: String?) throws -> [String: Any] {
        let target = try target(targetName)
        let package = try root().remotePackages.first { isOurs($0.repositoryURL) }
        let linked = (target.packageProductDependencies ?? []).contains { isOurProduct($0) }
        var excluded: [String] = [], included: [String] = [], flagged: [String] = []
        for configuration in configurations(target) {
            if values(configuration.buildSettings[excludedKey]).contains(excludedFile) {
                excluded.append(configuration.name)
            } else {
                included.append(configuration.name)
            }
            if values(configuration.buildSettings[conditionsKey]).contains(flag) { flagged.append(configuration.name) }
        }
        return [
            "project": path.string,
            "target": target.name,
            "package": package != nil,
            "requirement": package.map { requirement($0.versionRequirement) } ?? NSNull(),
            "linked": linked,
            "probeIn": linked ? included : [],
            "probeOutOf": excluded,
            "flag": [flag: flagged],
        ]
    }

    func add(_ options: Options) throws -> [String: Any] {
        let project = try root()
        let target = try target(options.target)
        let names = configurations(target).map(\.name)
        let missing = options.debug.filter { !names.contains($0) }
        guard missing.isEmpty else {
            throw Failure("\(target.name) has no configuration \(missing.joined(separator: ", ")); "
                + "it has \(names.joined(separator: ", "))")
        }
        if !(target.packageProductDependencies ?? []).contains(where: { isOurProduct($0) }) {
            // XcodeProj appends to these lists, which a project without packages may not have yet.
            if target.packageProductDependencies == nil { target.packageProductDependencies = [] }
            guard let frameworks = try target.frameworksBuildPhase() else {
                throw Failure("\(target.name) has no Frameworks build phase (Link Binary With Libraries)")
            }
            if frameworks.files == nil { frameworks.files = [] }
            // The package as it is already listed, if it is: XcodeProj refuses the same URL with another requirement.
            let existing = project.remotePackages.first { isOurs($0.repositoryURL) }
            let wanted: XCRemoteSwiftPackageReference.VersionRequirement =
                options.version.map { .upToNextMajorVersion($0) } ?? .branch(options.branch ?? "main")
            _ = try project.addSwiftPackage(
                repositoryURL: existing?.repositoryURL ?? repositoryURL,
                productName: productName,
                versionRequirement: existing?.versionRequirement ?? wanted,
                targetName: target.name
            )
        }
        for configuration in configurations(target) {
            if options.debug.contains(configuration.name) {
                addToken(flag, to: conditionsKey, in: configuration, fresh: "$(inherited) \(flag)")
            } else {
                addToken(excludedFile, to: excludedKey, in: configuration, fresh: excludedFile)
            }
        }
        try write()
        return try Project(path.string).status(target.name)
    }

    func remove() throws -> [String: Any] {
        let project = try root()
        let packages = project.remotePackages.filter { isOurs($0.repositoryURL) }
        var removed = !packages.isEmpty
        for target in project.targets {
            let products = (target.packageProductDependencies ?? []).filter { isOurProduct($0) }
            if products.isEmpty { continue }
            removed = true
            target.packageProductDependencies = target.packageProductDependencies?.filter { !isOurProduct($0) }
            if target.packageProductDependencies?.isEmpty == true { target.packageProductDependencies = nil }
            for phase in target.buildPhases {
                for file in phase.files ?? [] where isOurProduct(file.product) {
                    phase.files?.removeAll { $0 === file }
                    pbxproj.delete(object: file)
                }
            }
            products.forEach { pbxproj.delete(object: $0) }
        }
        // A product of ours that no target lists any more.
        for file in pbxproj.buildFiles where isOurProduct(file.product) { pbxproj.delete(object: file) }
        project.remotePackages.removeAll { isOurs($0.repositoryURL) }
        packages.forEach { pbxproj.delete(object: $0) }
        for configuration in pbxproj.buildConfigurations {
            removeToken(excludedFile, from: excludedKey, in: configuration)
            removeToken(flag, from: conditionsKey, in: configuration)
        }
        try write(clean: true)
        return ["project": path.string, "removed": removed, "unpinned": try unpin()]
    }

    /// project.pbxproj alone: XcodeProj's write of the whole project would also write its schemes and workspace.
    func write(clean: Bool = false) throws {
        guard let data = try pbxproj.dataRepresentation() else { throw Failure("XcodeProj wrote nothing") }
        try checkOnlyTheProbeChanges(from: original, to: data)
        if clean { try checkNothingLeft(in: data, of: "project.pbxproj", what: "Not written") }
        try (path + "project.pbxproj").write(data)
    }

    func unpin() throws -> Bool {
        let resolved = path + "project.xcworkspace/xcshareddata/swiftpm/Package.resolved"
        guard resolved.isFile,
              var data = try JSONSerialization.jsonObject(with: try resolved.read()) as? [String: Any],
              let pins = data["pins"] as? [[String: Any]] else { return false }
        let kept = pins.filter { !isOurs($0["location"] as? String) }
        if kept.count == pins.count { return false }
        data["pins"] = kept
        // As Xcode writes it: keys sorted, two spaces, "key" : value.
        var json = try JSONSerialization.data(withJSONObject: data, options: [.prettyPrinted, .sortedKeys, .withoutEscapingSlashes])
        json.append(contentsOf: Array("\n".utf8))
        try checkNothingLeft(in: json, of: "Package.resolved", what: "Not written")
        try resolved.write(json)
        return true
    }
}

// ---- the check before writing ----------------------------------------------------------------------------------

typealias Objects = [String: [String: Any]]

func readObjects(_ data: Data) throws -> (top: [String: Any], objects: Objects) {
    guard var top = try PropertyListSerialization.propertyList(from: data, format: nil) as? [String: Any],
          let objects = top.removeValue(forKey: "objects") as? Objects else {
        throw Failure("The project file does not read as a project")
    }
    return (top, objects)
}

/// The ids of the probe's own objects: the package, its ISCProbe product, and the build files that link it.
func probeIDs(_ objects: Objects) -> Set<String> {
    func isProbe(_ id: String?) -> Bool {
        guard let id, let object = objects[id] else { return false }
        switch object["isa"] as? String {
        case "XCRemoteSwiftPackageReference": return isOurs(object["repositoryURL"] as? String)
        case "XCSwiftPackageProductDependency": return object["productName"] as? String == productName && isProbe(object["package"] as? String)
        case "PBXBuildFile": return isProbe(object["productRef"] as? String)
        default: return false
        }
    }
    return Set(objects.keys.filter { isProbe($0) })
}

/// The project as it would be without the probe: its objects gone, and the references and settings to them.
func withoutProbe(_ objects: Objects) -> NSDictionary {
    let probe = probeIDs(objects)
    func strip(_ value: Any, key: String?) -> Any? {
        switch value {
        case let list as [Any]:
            let left = list.filter { !(($0 as? String).map(probe.contains) ?? false) }.compactMap { strip($0, key: nil) }
            // An empty list of packages is the same as none.
            return left.isEmpty && ["packageProductDependencies", "packageReferences"].contains(key ?? "") ? nil : left
        case var dictionary as [String: Any]:
            if key == "buildSettings" {
                for (setting, token) in [(excludedKey, excludedFile), (conditionsKey, flag)] {
                    guard let raw = dictionary[setting] else { continue }
                    let list = (raw as? [String]) ?? (raw as? String)?.split(separator: " ").map(String.init) ?? []
                    let left = list.filter { $0 != token }
                    dictionary[setting] = left.isEmpty || left == ["$(inherited)"] ? nil : left
                }
            }
            var out: [String: Any] = [:]
            for (k, v) in dictionary { if let kept = strip(v, key: k) { out[k] = kept } }
            return out
        default:
            return value
        }
    }
    var out: [String: Any] = [:]
    for (id, object) in objects where !probe.contains(id) { out[id] = strip(object, key: nil) }
    return out as NSDictionary
}

/// Refuse to write a project in which anything changed but the probe: XcodeProj may not keep all of a project.
func checkOnlyTheProbeChanges(from before: Data, to after: Data) throws {
    let (topBefore, objectsBefore) = try readObjects(before)
    let (topAfter, objectsAfter) = try readObjects(after)
    let old = withoutProbe(objectsBefore), new = withoutProbe(objectsAfter)
    let ids = Set(old.allKeys.map { "\($0)" }).union(new.allKeys.map { "\($0)" })
    let changed = ids.filter { !((old[$0] as? NSDictionary)?.isEqual(new[$0]) ?? (new[$0] == nil)) }.sorted()
    guard changed.isEmpty, (topBefore as NSDictionary).isEqual(to: topAfter) else {
        let which = changed.prefix(5).map { id -> String in
            let a = old[id] as? [String: Any] ?? [:], b = new[id] as? [String: Any] ?? [:]
            let keys = Set(a.keys).union(b.keys).filter { key in
                !((a[key] as AnyObject?)?.isEqual(b[key]) ?? (b[key] == nil))
            }.sorted()
            return "\(id) (\((a["isa"] ?? b["isa"]) ?? "?"): \(keys.joined(separator: ", ")))"
        }
        throw Failure("Not written: the project would change beyond the probe, in \(which.joined(separator: ", "))"
            + (changed.count > 5 ? " and \(changed.count - 5) more" : "") + ". XcodeProj may not keep everything in it.")
    }
}

/// After removing: a plain search of the text, whatever the structure says, for any mention of the probe.
let mentions = [productName, flag, "ios-session-ctl"]

func checkNothingLeft(in data: Data, of file: String, what: String) throws {
    let lines = String(decoding: data, as: UTF8.self).components(separatedBy: "\n").enumerated()
        .filter { _, line in mentions.contains { line.contains($0) } }
    guard lines.isEmpty else {
        let shown = lines.prefix(5).map { "\($0.offset + 1): \($0.element.trimmingCharacters(in: .whitespaces))" }
        throw Failure("\(what): \(file) would still mention the probe, at line \(shown.joined(separator: " | "))"
            + (lines.count > 5 ? " and \(lines.count - 5) more" : ""))
    }
}

func requirement(_ requirement: XCRemoteSwiftPackageReference.VersionRequirement?) -> Any {
    switch requirement {
    case let .upToNextMajorVersion(version)?: return ["kind": "upToNextMajorVersion", "minimumVersion": version]
    case let .upToNextMinorVersion(version)?: return ["kind": "upToNextMinorVersion", "minimumVersion": version]
    case let .range(from, to)?: return ["kind": "versionRange", "minimumVersion": from, "maximumVersion": to]
    case let .exact(version)?: return ["kind": "exactVersion", "version": version]
    case let .branch(branch)?: return ["kind": "branch", "branch": branch]
    case let .revision(revision)?: return ["kind": "revision", "revision": revision]
    case nil: return NSNull()
    }
}

do {
    let options = try parse(Array(CommandLine.arguments.dropFirst()))
    let project = try Project(options.project)
    let answer: [String: Any]
    switch options.action {
    case "add": answer = try project.add(options)
    case "remove": answer = try project.remove()
    default: answer = try project.status(options.target)
    }
    let json = try JSONSerialization.data(withJSONObject: answer, options: [.prettyPrinted, .sortedKeys, .withoutEscapingSlashes])
    print(String(decoding: json, as: UTF8.self))
} catch {
    FileHandle.standardError.write(Data("\(error)\n".utf8))
    exit(1)
}
