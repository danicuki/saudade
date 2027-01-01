// swift-tools-version: 6.0
import PackageDescription

// Everything of the app that is not its look: the connection to the computer, what it answers and
// what the screens keep in memory. No UIKit and no SwiftUI here, so it also builds and runs its
// tests on Linux (`swift test`). It depends on no package from others.
let package = Package(
    name: "SaudadeCore",
    platforms: [.iOS(.v17), .macOS(.v14)],
    products: [.library(name: "SaudadeCore", targets: ["SaudadeCore"])],
    targets: [
        .target(name: "SaudadeCore"),
        .testTarget(name: "SaudadeCoreTests", dependencies: ["SaudadeCore"], exclude: ["Files"]),
    ],
    swiftLanguageModes: [.v6]
)
