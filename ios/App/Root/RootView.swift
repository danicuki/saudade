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
            .alert("This link cannot be used", isPresented: $refusedLink.isPresent, presenting: refusedLink) { _ in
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
        case .paired, .examples: Tabs(api: session.api, remembers: session.phase == .paired).id(session.generation)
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

extension Optional {
    /// Whether there is a value; setting it to false clears it. `$problem.isPresent` is what an alert
    /// asks for, with no binding made of closures: the compiler of Xcode 26 crashes on some of them.
    var isPresent: Bool {
        get { self != nil }
        set { if !newValue { self = nil } }
    }
}

/// The tabs. Each keeps its own path, so coming back to one finds it as it was.
struct Tabs: View {
    enum Tab: String { case home, people, ask, messages, more }

    let api: API
    @State private var tab = Tab.home
    @State private var photos: Photos
    /// Here, so that a question asked in one tab is followed in all of them.
    @State private var questions: AskStore
    @State private var bands = Bands.usual
    @Environment(\.scenePhase) private var scenePhase

    /// `remembers`: the questions come back the next time; not the ones to the examples.
    init(api: API, remembers: Bool) {
        self.api = api
        _photos = State(initialValue: Photos(api: api))
        _questions = State(initialValue: AskStore(api: api, memory: remembers ? .phone : .none))
    }

    var body: some View {
        TabView(selection: $tab) {
            HomeView(api: api)
                .tabItem { Label("Home", systemImage: "house") }
                .tag(Tab.home)
            PeopleTab(api: api)
                .tabItem { Label("People", systemImage: "person.2") }
                .tag(Tab.people)
            AskTab(api: api)
                .tabItem { Label("Ask", systemImage: "sparkle.magnifyingglass") }
                .tag(Tab.ask)
            MessagesTab(api: api)
                .tabItem { Label("Messages", systemImage: "bubble.left.and.bubble.right") }
                .tag(Tab.messages)
            MoreView(api: api)
                .tabItem { Label("More", systemImage: "ellipsis.circle") }
                .tag(Tab.more)
        }
        .environment(\.photos, photos)
        .environment(questions)
        .environment(\.bands, bands)
        // Asked again when the app comes back: the steps of closeness are a preference.
        .task(id: scenePhase) {
            while scenePhase == .active, !Task.isCancelled {
                if let known = try? await api.meta().bands { return bands = known }
                try? await Task.sleep(for: .seconds(20))
            }
        }
    }
}

/// Where a tap leads, the same in every tab.
enum Route: Hashable {
    case person(uid: String, name: String)
    case personDetails(PersonStore)
    case markedWrong(PersonStore)
    case people(PeopleQuery, title: String)
    case messages(MessagesQuery, title: String)
    case conversation(ConversationLink)
    case ask(PersonLink)
    case markedAnswers
    case searchIndex
    case thisDay
    case rewind
    case rewindYear(Int)
    case uncertainRoles
    case review
    case pairs
    case likely
    case whoIs
    case sameName
    case joined
    case circles
    case circle(key: String, name: String)
    case circleEmails([CirclePage.MemberEmail])
    case closenessMap
    case places
    case worldMap(PlacesFilter)
    case companies
    case company(uid: String, name: String)
    case relations
    case ties
    case personTies(uid: String, name: String)
    case tiePath(PersonLink?)
    case lists
    case list(id: Int, name: String)
    case listSuggestions(Int)
    case listAddresses(Int)
    case news
    case comments
    case quality
    case sources
    case source(SourcesPage.Source)
    case preferences
    case preferenceGroup(PreferencesStore, Preferences.Group)
    case preference(PreferencesStore, String)
    case ownAddresses(PreferencesStore)
    case campaigns
    case campaign(Int)
    case recipient(CampaignStore, String)
    case groupDraft(CampaignStore, String)
    case campaignLeftOut(CampaignStore)
}

extension View {
    func routes(_ api: API) -> some View {
        navigationDestination(for: Route.self) { route in
            switch route {
            case .person(let uid, let name): PersonView(uid: uid, name: name, api: api)
            case .personDetails(let store): PersonDetailsView(store: store)
            case .markedWrong(let store): MarkedWrongView(store: store)
            case .people(let query, let title): PeopleList(api: api, query: query, title: title)
            case .messages(let query, let title): MessagesList(api: api, query: query, title: title)
            case .conversation(let link): ConversationView(link: link, api: api)
            case .ask(let person): AskView(api: api, about: person).navigationBarTitleDisplayMode(.inline)
            case .markedAnswers: MarkedAnswersView(api: api)
            case .searchIndex: SearchIndexView(api: api)
            case .thisDay: ThisDayView(api: api)
            case .rewind: RewindView(api: api)
            case .rewindYear(let year): RewindYearView(api: api, year: year)
            case .uncertainRoles: UncertainRolesView(api: api)
            case .review: ReviewView(api: api)
            case .pairs: PairsView(api: api)
            case .likely: LikelyView(api: api)
            case .whoIs: WhoIsView(api: api)
            case .sameName: SameNameView(api: api)
            case .joined: JoinedView(api: api)
            case .circles: CirclesView(api: api)
            case .circle(let key, let name): CircleView(key: key, name: name, api: api)
            case .circleEmails(let emails): CircleEmailsView(emails: emails)
            case .closenessMap: ClosenessMapView(api: api)
            case .places: PlacesView(api: api)
            case .worldMap(let filter): WorldMapView(api: api, filter: filter)
            case .companies: CompaniesView(api: api)
            case .company(let uid, let name): CompanyView(uid: uid, name: name, api: api)
            case .relations: RelationsView(api: api)
            case .ties: TiesView(api: api)
            case .personTies(let uid, let name): PersonTiesView(uid: uid, name: name, api: api)
            case .tiePath(let person): TiePathView(api: api, from: person)
            case .lists: ListsView(api: api)
            case .list(let id, let name): ListView(id: id, name: name, api: api)
            case .listSuggestions(let id): ListSuggestionsView(api: api, list: id)
            case .listAddresses(let id): ListAddressesView(api: api, list: id)
            case .news: NewsView(api: api)
            case .comments: CommentsView(api: api)
            case .quality: QualityView(api: api)
            case .sources: SourcesView(api: api)
            case .source(let source): SourceView(source: source)
            case .preferences: PreferencesView(api: api)
            case .preferenceGroup(let store, let group): PreferenceGroupView(store: store, group: group)
            case .preference(let store, let key): PreferenceEditor(store: store, key: key)
            case .ownAddresses(let store): OwnAddressesView(store: store)
            case .campaigns: CampaignsView(api: api)
            case .campaign(let id): CampaignView(id: id, api: api)
            case .recipient(let store, let uid): RecipientView(store: store, uid: uid)
            case .groupDraft(let store, let key): GroupDraftView(store: store, key: key)
            case .campaignLeftOut(let store): CampaignLeftOutView(store: store)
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
