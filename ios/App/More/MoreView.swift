import SaudadeCore
import SwiftUI

/// The computer this phone talks to, and how the app is protected.
struct MoreView: View {
    let api: API
    @State private var status = Loader<Connection.Status>()
    @State private var isLeaving = false
    @Environment(Session.self) private var session
    @Environment(Lock.self) private var lock
    @Environment(Notices.self) private var notices

    var body: some View {
        NavigationStack {
            List {
                Section {
                    NavigationLink(value: Route.news) { Label("What's new", systemImage: "sparkles") }
                    NavigationLink(value: Route.rewind) { Label("Rewind", systemImage: "clock.arrow.circlepath") }
                    NavigationLink(value: Route.review) { Label("Review", systemImage: "checklist") }
                    NavigationLink(value: Route.circles) { Label("Circles", systemImage: "circle.hexagongrid") }
                    NavigationLink(value: Route.closenessMap) { Label("Map", systemImage: "scope") }
                    NavigationLink(value: Route.places) { Label("Places", systemImage: "globe.americas") }
                    NavigationLink(value: Route.companies) { Label("Companies", systemImage: "building.2") }
                    NavigationLink(value: Route.ties) { Label("Ties", systemImage: "point.3.filled.connected.trianglepath.dotted") }
                    NavigationLink(value: Route.lists) { Label("Lists", systemImage: "list.bullet.rectangle") }
                    NavigationLink(value: Route.campaigns) { Label("Campaigns", systemImage: "paperplane") }
                    NavigationLink(value: Route.sources) { Label("Sources", systemImage: "tray.and.arrow.down") }
                    NavigationLink(value: Route.preferences) { Label("Preferences", systemImage: "slider.horizontal.3") }
                    NavigationLink(value: Route.comments) { Label("Comments", systemImage: "exclamationmark.bubble") }
                }
                if session.phase == .examples { examples } else { computer }
                protection
                Section {
                    LabeledContent("Version") { Text(verbatim: Self.version) }
                } header: {
                    Text("This app")
                } footer: {
                    Text("It keeps no names and no messages: everything comes from your computer and is gone when the app closes.")
                }
            }
            .navigationTitle("More")
            .routes(api)
            .onPaper()
            .pullToRefresh { await greet() }
            .accessibilityIdentifier("more")
        }
        .task { await greet() }
        .confirmationDialog("Disconnect this iPhone?", isPresented: $isLeaving, titleVisibility: .visible) {
            Button("Disconnect", role: .destructive) {
                Task {
                    if await !session.leave() {
                        notices.say(String(localized: "Disconnected. Your computer did not hear it: remove this iPhone there too."))
                    }
                }
            }
        } message: {
            Text("To use the app again you will need a new code from your computer.")
        }
    }

    private var examples: some View {
        Section {
            Button("Leave the examples") { Task { await session.leave() } }.accessibilityIdentifier("leave-examples")
        } header: {
            Text("Examples")
        } footer: {
            Text("These people are invented, and nothing you do here is saved.")
        }
    }

    private var computer: some View {
        Section {
            if let failure = status.failure {
                StaleRow(failure: failure, retry: greet)
            }
            if let hello = status.value?.hello {
                LabeledContent("Name") { Text(verbatim: hello.name) }
                LabeledContent("Saudade") { Text(verbatim: hello.version) }
                if hello.demo { Label("It is showing its example people", systemImage: "theatermasks") }
            } else if status.failure == nil {
                HStack(spacing: 12) {
                    ProgressView()
                    Text("Looking for your computer…").foregroundStyle(.secondary)
                }
            }
            if let address = status.value?.address {
                LabeledContent("Address in use") { Text(verbatim: address.description).monospaced().font(.footnote) }
            }
            Button("Disconnect this iPhone", role: .destructive) { isLeaving = true }
        } header: {
            Text("Your computer")
        }
    }

    private var protection: some View {
        @Bindable var lock = lock
        return Section {
            Toggle("Ask to open the app", isOn: $lock.asksToOpen).disabled(lock.isAsking)
        } header: {
            Text("Privacy")
        } footer: {
            if lock.cannotAsk {
                Text("This iPhone has no passcode, so there is nothing to ask for. Turn one on in Settings.")
            } else {
                Text("With Face ID, Touch ID or the passcode, when you have been away for more than a minute.")
            }
        }
    }

    private func greet() async {
        guard session.phase == .paired else { return }
        await status.load { [session] in
            guard let status = try await session.greet() else { throw Failure.unreachable }
            return status
        }
    }

    private static let version = Bundle.main.object(forInfoDictionaryKey: "CFBundleShortVersionString") as? String ?? "?"
}
