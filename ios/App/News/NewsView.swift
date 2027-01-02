import SaudadeCore
import SwiftUI

/// Who appeared and which conversations moved since the owner last looked.
struct NewsView: View {
    private let api: API
    @State private var store: NewsStore
    @State private var showsGroups = false
    @Environment(Notices.self) private var notices

    init(api: API) {
        self.api = api
        _store = State(initialValue: NewsStore(api: api))
    }

    var body: some View {
        Loaded(loader: store.page, retry: store.load) { news in
            List {
                if let failure = store.page.failure { StaleRow(failure: failure, retry: store.load) }
                period(news)
                if news.isEmpty { nothing(news) }
                people(news.people)
                conversations(news.conversations)
                groups(news.groups)
            }
            .onPaper()
            .pullToRefresh(store.load)
        }
        .navigationTitle("What's new")
        .toolbar {
            ToolbarItem(placement: .topBarTrailing) {
                Button("Mark all as seen", systemImage: "checkmark.circle", action: markSeen).disabled(store.page.value?.isEmpty != false)
            }
        }
        .task { if store.page.value == nil { await store.load() } }
        .onAppear { store.comeBack() }
        .onDisappear { store.leave() }
        .accessibilityIdentifier("news")
    }

    private func period(_ news: News) -> some View {
        Section {
            Picker("Since", selection: $store.period) {
                Text("Last visit").tag(NewsPeriod.lastVisit)
                Text("7 days").tag(NewsPeriod.week)
                Text("30 days").tag(NewsPeriod.month)
                Text("90 days").tag(NewsPeriod.season)
            }
            .pickerStyle(.segmented)
            .listRowBackground(Color.clear)
            .listRowInsets(EdgeInsets())
        } footer: {
            if let since = news.since {
                if store.period == .lastVisit, news.isFirstVisit {
                    Text("This is your first visit: the last 30 days, since \(since.long).")
                } else {
                    Text("Since \(since.long)")
                }
            }
        }
    }

    private func nothing(_ news: News) -> some View {
        Section {
            Label("Nothing new", systemImage: "checkmark.circle").foregroundStyle(.secondary)
        } footer: {
            Text("New messages appear after your computer brings them in.")
        }
    }

    // MARK: Who appeared

    @ViewBuilder private func people(_ part: News.Part<NewPerson>) -> some View {
        if !part.items.isEmpty {
            Section {
                ForEach(part.items) { one in
                    NavigationLink(value: Route.person(uid: one.person.uid, name: one.person.name)) { NewPersonRow(one: one) }
                        .accessibilityIdentifier("new-person")
                        .onAppear { if one.id == part.items.last?.id { more(.people) } }
                }
                if part.hasMore { MoreRow() }
            } header: {
                Text("\(part.total) new people")
            }
        }
    }

    // MARK: What moved

    @ViewBuilder private func conversations(_ part: News.Part<Moved>) -> some View {
        if !part.items.isEmpty {
            Section {
                ForEach(part.items) { one in
                    NavigationLink(value: Route.person(uid: one.person.uid, name: one.person.name)) { MovedRow(one: one) }
                        .swipeActions { messages(one.person) }
                        .contextMenu { messages(one.person) }
                        .onAppear { if one.id == part.items.last?.id { more(.conversations) } }
                }
                if part.hasMore { MoreRow() }
            } header: {
                Text("You talked with \(part.total) people")
            } footer: {
                Text("The closest first.")
            }
        }
    }

    private func messages(_ person: Someone) -> some View {
        NavigationLink(value: Route.messages(MessagesQuery(person: person.uid), title: Words.name(person.name))) { Label("Messages", systemImage: "bubble.left.and.bubble.right") }
            .tint(.accentColor)
    }

    @ViewBuilder private func groups(_ part: News.Part<MovedGroup>) -> some View {
        if !part.items.isEmpty {
            Section {
                DisclosureGroup(isExpanded: $showsGroups) {
                    ForEach(part.items) { group in
                        NavigationLink(value: Route.conversation(ConversationLink(id: group.id, title: group.title, source: group.channel))) {
                            VStack(alignment: .leading, spacing: 2) {
                                Text(verbatim: group.title.isEmpty ? String(localized: "Group without a name") : group.title)
                                NewsDetails(channels: [group.channel], messages: group.messages, day: group.day)
                            }
                            .accessibilityElement(children: .combine)
                        }
                        .onAppear { if group.id == part.items.last?.id { more(.groups) } }
                    }
                    if part.hasMore { MoreRow() }
                } label: {
                    Label("\(part.total) groups", systemImage: "person.3")
                }
            }
        }
    }

    private func more(_ part: NewsStore.Part) { Task { await store.more(part) } }

    private func markSeen() {
        Task {
            do {
                let change = try await store.markSeen()
                notices.say(String(localized: "Marked as seen")) { [store, notices] in
                    do { try await store.takeBack(change) } catch { notices.complain(error) }
                }
            } catch {
                notices.complain(error)
            }
        }
    }
}

/// The end of a list whose next lines are on their way.
private struct MoreRow: View {
    var body: some View { ProgressView().frame(maxWidth: .infinity) }
}

private struct NewPersonRow: View {
    let one: NewPerson

    var body: some View {
        FaceRow {
            Avatar(uid: one.person.uid, name: one.person.name, band: Band(code: one.circleCode), hasPhoto: one.person.hasPhoto)
        } content: {
            VStack(alignment: .leading, spacing: 3) {
                Text(verbatim: Words.name(one.person.name)).font(.headline).bookish()
                if one.hasTalked {
                    SmallNote("your first conversation", systemImage: "sparkles").foregroundStyle(.tint)
                    NewsDetails(channels: one.channels, messages: one.messages, day: one.day)
                } else {
                    Text("Came with \(one.sources.map(Words.source).formatted(.list(type: .and)))").font(.subheadline).foregroundStyle(.secondary)
                }
            }
        }
        .accessibilityElement(children: .combine)
    }
}

private struct MovedRow: View {
    let one: Moved

    var body: some View {
        FaceRow {
            Avatar(uid: one.person.uid, name: one.person.name, band: Band(code: one.circleCode), hasPhoto: one.person.hasPhoto)
        } content: {
            VStack(alignment: .leading, spacing: 3) {
                Text(verbatim: Words.name(one.person.name)).font(.headline).bookish()
                if let years = one.yearsOfSilence, years > 0 { SmallNote("after \(years) years without a word", systemImage: "sunrise").foregroundStyle(.tint) }
                NewsDetails(channels: one.channels.map(\.code), messages: one.messages, day: one.day)
            }
        }
        .accessibilityElement(children: .combine)
    }
}

/// By which apps, how many messages, and when the last one was.
private struct NewsDetails: View {
    let channels: [String]
    let messages: Int
    let day: Day?

    var body: some View {
        Flow(spacing: 6) {
            ForEach(channels, id: \.self) { code in
                Image(systemName: Words.channelSymbol(code)).imageScale(.small).accessibilityLabel(Text(verbatim: Words.channel(code)))
            }
            Text("\(messages) messages")
            if let day { Text(verbatim: "· \(day.brief())") }
        }
        .font(.subheadline)
        .foregroundStyle(.secondary)
    }
}
