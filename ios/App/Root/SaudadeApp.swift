import SaudadeCore
import SwiftUI

@main
struct SaudadeApp: App {
    @State private var session = Launch.session()
    @State private var lock = Lock()
    @State private var notices = Notices()

    var body: some Scene {
        WindowGroup {
            RootView()
                .environment(session)
                .environment(lock)
                .environment(notices)
                .tint(.ember)
        }
    }
}

/// How the app starts.
enum Launch {
    /// `-demo`: the invented people, with no computer and no network. The tests use it.
    static let showsExamples = ProcessInfo.processInfo.arguments.contains("-demo")

    @MainActor static func session() -> Session {
        Session(language: Words.language, vault: KeychainVault(), examples: {
            Examples(folder: Bundle.main.bundleURL.appendingPathComponent("Contract")).api
        }, makeTransport: { PinnedTransport(fingerprint: $0) })
    }

    /// True once: the first time after the app is installed. The Keychain outlives an app that was
    /// erased, and what an erased app kept must not come back.
    static func isFirst(_ settings: UserDefaults = .standard) -> Bool {
        defer { settings.set(true, forKey: "opened") }
        return !settings.bool(forKey: "opened")
    }
}
