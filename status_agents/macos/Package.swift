// swift-tools-version: 5.9
import PackageDescription

let package = Package(
    name: "XASSMacStatus",
    platforms: [.macOS(.v13)],
    products: [.executable(name: "XASSMacStatus", targets: ["XASSMacStatus"])],
    targets: [
        .executableTarget(name: "XASSMacStatus"),
        .testTarget(name: "XASSMacStatusTests", dependencies: ["XASSMacStatus"])
    ]
)