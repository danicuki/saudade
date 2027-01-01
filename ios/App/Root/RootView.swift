import Combine
import Network
import SaudadeCore
import SwiftUI
import UIKit

struct RootView: View {
    @Environment(Session.self) private var session
    @Environment(Lock.self) private var lock
    @State private var offered: PairingLink?
    @State private var refusedLink: PairingLink.Problem?

    var body: some View {
        content
            .overlay(alignment: .bottom) { NoticeView().padding(.bottom, 64) }
            .background(SceneReader { lock.attach($0) })
            .task {
                open()
                if UIApplication.shared.applicationState == .active { lock.didReturn() }   // it may be before the view listens
            }
            .task { await watchNetwork() }
            .onChange(of: session.phase, initial: true) { lock.guards(session.phase == .paired || session.phase == .opening) }
            .onOpenURL { url in
                do { offered = try PairingLink(url.absoluteString) } catch { refusedLink = error as? PairingLink.Problem }
            }
            .sheet(item: $offered) { PairingSheet(link: $0) }
            .alert("This link cannot be used", isPresented: Binding(has: $refusedLink), presenting: refusedLink) { _ in
                Button("OK") {}
            } message: { problem in
                Text(verbatim: problem.words)
            }
            // These arrive at once, before iOS keeps a picture of the screen for the app switcher.
            .onReceive(NotificationCenter.default.publisher(for: UIApplication.willResignActiveNotification)) { _ in lock.willResign() }
            .onReceive(NotificationCenter.default.publisher(for: UIApplication.didEnterBackgroundNotification)) { _ in lock.didLeave() }
            .onReceive(NotificationCenter.default.publisher(for: UIApplication.didBecomeActiveNotification)) { _ in
                open()
                lock.didReturn()
            }
    }

    @ViewBuilder private var content: some View {
        switch session.phase {
        case .opening: Color.paper.ignoresSafeArea()
        case .unpaired: WelcomeView()
        case .paired, .examples: Tabs(api: session.api).id(session.generation)
        }
    }

    private func open() {
        guard session.phase == .opening else { return }
        if Launch.showsExamples {
            session.showExamples()
        } else if UIApplication.shared.isProtectedDataAvailable {   // before that neither store can be read
            session.open(fresh: Launch.isFirst())
        }
    }

    /// Leaving home or arriving: the next question looks for the computer again.
    private func watchNetwork() async {
        var isFirst = true
        for await _ in NWPathMonitor() {
            if !isFirst { await session.networkChanged() }
            isFirst = false
        }
    }
}

extension Binding where Value == Bool {
    /// Whether there is a value; setting it to false clears the value.
    init<Held: Sendable>(has value: Binding<Held?>) {
        self.init(get: { value.wrappedValue != nil }, set: { if !$0 { value.wrappedValue = nil } })
    }
}

/// The tabs. Each keeps its own path, so coming back to one finds it as it was.
struct Tabs: View {
    enum Tab: String { case home, people, more }

    let api: API
    @State private var tab = Tab.home
    @State private var photos: Photos

    init(api: API) {
        self.api = api
        _photos = State(initialValue: Photos(api: api))
    }

    var body: some View {
        TabView(selection: $tab) {
            HomeView(api: api)
                .tabItem { Label("Home", systemImage: "house") }
                .tag(Tab.home)
            PeopleTab(api: api)
                .tabItem { Label("People", systemImage: "person.2") }
                .tag(Tab.people)
            MoreView(api: api)
                .tabItem { Label("More", systemImage: "ellipsis.circle") }
                .tag(Tab.more)
        }
        .environment(\.photos, photos)
    }
}

/// Where a tap leads, the same in every tab.
enum Route: Hashable {
    case person(uid: String, name: String)
    case people(PeopleQuery, title: String)
    case thisDay
    case uncertainRoles
}

extension View {
    func routes(_ api: API) -> some View {
        navigationDestination(for: Route.self) { route in
            switch route {
            case .person(let uid, let name): PersonView(uid: uid, name: name, api: api)
            case .people(let query, let title): PeopleList(api: api, query: query, title: title)
            case .thisDay: ThisDayView(api: api)
            case .uncertainRoles: UncertainRolesView(api: api)
            }
        }
    }
}

/// Finds the window scene a view is in.
private struct SceneReader: UIViewRepresentable {
    let found: @MainActor (UIWindowScene) -> Void

    final class Probe: UIView {
        var found: (@MainActor (UIWindowScene) -> Void)?
        override func didMoveToWindow() {
            super.didMoveToWindow()
            if let scene = window?.windowScene { found?(scene) }
        }
    }

    func makeUIView(context: Context) -> Probe {
        let probe = Probe()
        probe.isUserInteractionEnabled = false
        probe.found = found
        return probe
    }

    func updateUIView(_ probe: Probe, context: Context) {}
}
