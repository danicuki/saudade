import SaudadeCore
import SwiftUI

/// What deserves attention today: who to write to, this day in other years, what only the owner can
/// answer, and the people by closeness.
struct HomeView: View {
    private let api: API
    @State private var store: HomeStore
    @Environment(\.scenePhase) private var scenePhase

    init(api: API) {
        self.api = api
        _store = State(initialValue: HomeStore(api: api))
    }

    var body: some View {
        NavigationStack {
            Loaded(loader: store.home, retry: { await store.load() }) { home in
                if home.isEmpty {
                    ContentUnavailableView("Your map is still empty", systemImage: "person.2.slash",
                                           description: Text("Bring your archives in on your computer, and the people appear here."))
                } else {
                    list(home)
                }
            }
            .navigationTitle("Home")
            .toolbar {
                ToolbarItem(placement: .topBarTrailing) {
                    NavigationLink(value: Route.news) { Label("What's new", systemImage: "sparkles") }.accessibilityIdentifier("whats-new")
                }
            }
            .routes(api)
        }
        .task { await store.loadIfNeeded() }
        .onChange(of: scenePhase) {
            if scenePhase == .active { Task { await store.loadIfNeeded() } }
        }
    }

    private func list(_ home: Home) -> some View {
        List {
            if let failure = store.home.failure { StaleRow(failure: failure, retry: { await store.load() }) }
            reconnect
            thisDay
            waiting(home)
            if !home.campaigns.isEmpty {
                Section("Campaigns") {
                    ForEach(home.campaigns.prefix(3)) { item in
                        NavigationLink(value: Route.campaign(item.id)) { CampaignRow(item: item) }
                    }
                }
            }
            closeness(home.people)
        }
        .onPaper()
        .pullToRefresh { await store.load() }
        .accessibilityIdentifier("home")
    }

    // MARK: Who to reconnect with

    @ViewBuilder private var reconnect: some View {
        if let people = store.reconnections.value?.items {
            if !people.isEmpty {
                Section {
                    ForEach(people) { ReconnectRow(person: $0) }
                } header: {
                    Text("Who to reconnect with")
                } footer: {
                    Text("People who were close once, without former partners and those you do not want to contact.")
                }
            }
        } else if store.reconnections.failure == nil {
            Section("Who to reconnect with") {
                HStack(spacing: 12) {
                    ProgressView()
                    Text("Choosing among everybody…").foregroundStyle(.secondary)
                }
            }
        } else if store.reconnections.failure != .unavailable, store.home.failure == nil {
            Section("Who to reconnect with") {
                HStack {
                    Text("Could not load this part.").foregroundStyle(.secondary)
                    Spacer()
                    RetryButton { await store.load() }
                }
            }
        }
    }

    // MARK: This day in other years

    @ViewBuilder private var thisDay: some View {
        if let day = store.thisDay.value, !day.years.isEmpty {
            // One line of each year, the latest first; the whole day is one tap away.
            let years = day.years.reversed().filter { !$0.people.isEmpty }.prefix(3)
            Section("This day in other years") {
                ForEach(years) { year in
                    if let moment = year.people.first { MomentRow(moment: moment, year: year) }
                }
                NavigationLink(value: Route.thisDay) { Text("See the whole day") }
            }
        }
    }

    // MARK: What needs the owner

    @ViewBuilder private func waiting(_ home: Home) -> some View {
        if home.pairs.count + home.uncertainRoles + home.withoutRole.count > 0 {
            Section {
                if home.uncertainRoles > 0 {
                    NavigationLink(value: Route.uncertainRoles) {
                        waitingRow("\(home.uncertainRoles) uncertain roles", "Say who these people are to you", "questionmark.bubble")
                    }
                }
                if home.pairs.count > 0 {
                    NavigationLink(value: Route.review) {
                        waitingRow("\(home.pairs.count) pairs may be the same person", "Say who is who", "person.2.badge.gearshape")
                    }
                }
                if home.withoutRole.count > 0 {
                    NavigationLink(value: Route.people(.view("sem_papel"), title: String(localized: "No role"))) {
                        waitingRow("\(home.withoutRole.count) people close to you have no role", "Say who they are to you", "person.crop.circle.badge.questionmark")
                    }
                }
            } header: {
                Text("What needs you")
            } footer: {
                Text("Only you know the answer.")
            }
        }
    }

    private func waitingRow(_ title: LocalizedStringKey, _ detail: LocalizedStringKey, _ symbol: String) -> some View {
        Label {
            VStack(alignment: .leading, spacing: 2) {
                Text(title)
                Text(detail).font(.subheadline).foregroundStyle(.secondary)
            }
        } icon: {
            Image(systemName: symbol).foregroundStyle(.tint)
        }
    }

    // MARK: Closeness

    private func closeness(_ counts: Home.Counts) -> some View {
        Section("Your people") {
            ForEach(Band.allCases.filter { $0 != .none }) { band in
                NavigationLink(value: Route.people(.circle(band), title: band.title)) {
                    HStack(spacing: 12) {
                        Circle().fill(band.color).frame(width: 12, height: 12).accessibilityHidden(true)
                        VStack(alignment: .leading, spacing: 2) {
                            Text(verbatim: band.title)
                            Text(verbatim: band.hint).font(.subheadline).foregroundStyle(.secondary)
                        }
                        Spacer()
                        Text(counts.count(band), format: .number).foregroundStyle(.secondary).monospacedDigit()
                    }
                }
                .accessibilityIdentifier("band-row")
            }
        }
    }
}

extension PeopleQuery {
    static func view(_ code: String) -> PeopleQuery {
        var query = PeopleQuery()
        query.view = code
        return query
    }

    static func circle(_ band: Band) -> PeopleQuery {
        var query = PeopleQuery()
        query.circle = band.rawValue
        return query
    }
}

/// Somebody who was close: why, and one tap to write.
private struct ReconnectRow: View {
    let person: Reconnection
    @Environment(Session.self) private var session

    var body: some View {
        NavigationLink(value: Route.person(uid: person.uid, name: person.name)) {
            FaceRow {
                Avatar(uid: person.uid, name: person.name, band: Band(code: person.circleCode), hasPhoto: person.hasPhoto)
            } content: {
                VStack(alignment: .leading, spacing: 3) {
                    Text(verbatim: Words.name(person.name)).font(.headline).bookish()
                    ForEach(Array(person.reasons.prefix(2).enumerated()), id: \.offset) { _, reason in
                        Text(verbatim: session.text(reason)).font(.subheadline).foregroundStyle(.secondary)
                    }
                }
                Spacer(minLength: 4)
                if let reach = person.reach {
                    ReachButton(reach: reach, name: person.name) {
                        Image(systemName: Words.channelSymbol(reach.channel))
                            .font(.body.weight(.semibold))
                            .frame(width: 44, height: 44)
                            .background(Color.ember.opacity(0.14), in: .circle)
                    }
                    .buttonStyle(.borderless)
                }
            }
        }
    }
}

/// A conversation of this date in an earlier year.
struct MomentRow: View {
    let moment: ThisDay.Moment
    /// Shown when the line stands alone; inside the section of a year it is already said.
    var year: ThisDay.Year?

    var body: some View {
        NavigationLink(value: Route.person(uid: moment.uid, name: moment.name)) {
            FaceRow(alignment: .top) {
                Avatar(uid: moment.uid, name: moment.name, band: Band(code: moment.circleCode), hasPhoto: moment.hasPhoto)
            } content: {
                VStack(alignment: .leading, spacing: 3) {
                    Text(verbatim: Words.name(moment.name)).font(.headline).bookish()
                    if let words = moment.words, !words.text.isEmpty {
                        (words.mine ? Text("You: \(words.text)") : Text(verbatim: "“\(words.text)”")).font(.subheadline).lineLimit(2)
                    }
                    Text(verbatim: details).font(.footnote).foregroundStyle(.secondary)
                }
            }
        }
    }

    private var details: String {
        var parts: [String] = []
        if let year { parts.append(String(localized: "\(year.yearsAgo) years ago")) }
        parts.append(Words.channel(moment.channel))
        if moment.isFirst { parts.append(String(localized: "your first conversation")) }
        return parts.joined(separator: " · ")
    }
}
