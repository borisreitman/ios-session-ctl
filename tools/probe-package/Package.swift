// swift-tools-version:5.9
// probe-package: puts ISCProbe into an app's Xcode project, or takes it out, through Tuist's XcodeProj. It is a package of
// its own, so that apps depending on ISCProbe (the package at the repository's root) never fetch XcodeProj.
// `ios-session-ctl probe-package` builds and runs it. See ../../README.md, The probe.

import PackageDescription

let package = Package(
    name: "probe-package",
    platforms: [.macOS(.v14)],
    dependencies: [
        // Tuist's 9.17.8 with one fix (keep a product's local package when writing; every release so far drops it), from
        // a fork. Pinned to a commit: another version may write the project file differently.
        .package(url: "https://github.com/borisreitman/XcodeProj.git", revision: "02f2ba94abd5052ca2d3680b7428d33aac1584b1"),
        .package(url: "https://github.com/kylef/PathKit.git", .upToNextMinor(from: "1.0.1")),
    ],
    targets: [
        .executableTarget(
            name: "probe-package",
            dependencies: [
                .product(name: "XcodeProj", package: "XcodeProj"),
                .product(name: "PathKit", package: "PathKit"),
            ]
        ),
    ]
)
