// swift-tools-version:5.9
// ISCProbe: built into a debug build of the app being tested, it copies the app's log to a file that
// `ios-session-ctl logs` reads on an iPhone, where macOS lets only root read the system's log. See README.md, The probe.

import PackageDescription

let package = Package(
    name: "ISCProbe",
    platforms: [.iOS(.v15), .macOS(.v12)],
    products: [.library(name: "ISCProbe", targets: ["ISCProbe"])],
    targets: [.target(name: "ISCProbe")]
)
