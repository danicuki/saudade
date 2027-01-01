import SaudadeCore
import SwiftUI

struct MessagesTab: View {
    let api: API

    var body: some View {
        NavigationStack {
            MessagesList(api: api, query: MessagesQuery(), title: String(localized: "Messages"))
                .navigationBarTitleDisplayMode(.large)
                .routes(api)
        }
    }
}

/// The conversations of every channel, the latest first, with a search in all that was written. Also
/// opened from a person's page, with the conversations they are in.
struct MessagesList: View {
    private let title: String
    private let start: MessagesQuery
    @State private var store: MessagesStore
    @State private var isFiltering = false

    init(api: API, query: MessagesQuery, title: String) {
        self.title = title
        start = query
        _store = State(initialValue: MessagesStore(api: api, query: query))
    }

    var body: some View {
        @Bindable var store = store
        content
            .navigationTitle(Text(verbatim: title))
            .searchable(text: $store.query.words, prompt: Text("Words in any message"))
            .autocorrectionDisabled()
            .textInputAutocapitalization(.never)
            .toolbar {
                ToolbarItem(placement: .topBarTrailing) {
                    Button { isFiltering = true } label: {
                        Label("Filters", systemImage: store.query.filterCount > 0
                            ? "line.3.horizontal.decrease.circle.fill" : "line.3.horizontal.decrease.circle")
                    }
                    .accessibilityValue(store.query.filterCount > 0 ? Text("\(store.query.filterCount) filters in use") : Text(verbatim: ""))
                    .accessibilityIdentifier("filters")
                }
            }
            .sheet(isPresented: $isFiltering) {
                MessagesFilterSheet(query: store.query, channels: store.answer?.channels ?? [:], voice: store.answer?.voice) { store.query = $0 }
            }
            .task { await store.loadIfNeeded() }
    }

    @ViewBuilder private var content: some View {
        if store.total == nil, let failure = store.failure {
            TroubleView(failure: failure) { await store.reload() }
        } else if store.total == nil {
            ProgressView().controlSize(.large).frame(maxWidth: .infinity, maxHeight: .infinity)
        } else if store.rows.isEmpty, !store.isLoading, store.failure == nil {
            nothing
        } else {
            list
        }
    }

    @ViewBuilder private var nothing: some View {
        let words = store.query.words.trimmingCharacters(in: .whitespaces)
        if store.query.filterCount > 0 {
            ContentUnavailableView {
                Label("No conversation with these filters", systemImage: "line.3.horizontal.decrease.circle")
            } actions: {
                Button("Clear the filters") {
                    var query = start
                    query.words = store.query.words
                    store.query = query
                }
                .prominent()
            }
        } else if !words.isEmpty {
            ContentUnavailableView.search(text: words)
        } else {
            ContentUnavailableView("No conversation yet", systemImage: "bubble.left.and.bubble.right",
                                   description: Text("Conversations appear here when your computer reads an archive of messages."))
        }
    }

    private var list: some View {
        List {
            if let failure = store.failure { StaleRow(failure: failure) { await store.reload() } }
            Section {
                ForEach(store.rows) { row in
                    ConversationLine(row: row, query: store.query)
                        .listRowBackground(Color.clear)
                        .onAppear { if row.id == store.rows.last?.id { store.loadMore() } }
                }
            } header: {
                HStack {
                    Text("\(store.total ?? 0) conversations")
                    Spacer()
                    if store.isLoading { ProgressView().controlSize(.small) }
                }
                .textCase(nil)
            } footer: {
                if store.isLoadingMore { ProgressView().frame(maxWidth: .infinity) }
            }
        }
        .listStyle(.plain)
        .scrollDismissesKeyboard(.immediately)
        .onPaper()
        .pullToRefresh { await store.reload() }
        .accessibilityIdentifier("messages")
    }
}

/// One conversation of the list.
private struct ConversationLine: View {
    let row: ConversationRow
    let query: MessagesQuery

    var body: some View {
        NavigationLink(value: Route.conversation(ConversationLink(id: row.id, title: name, source: row.source, words: query.words,
                                                                 person: query.person ?? row.person?.uid, voice: query.voice))) {
            HStack(alignment: .top, spacing: 12) {
                face
                VStack(alignment: .leading, spacing: 2) {
                    HStack(alignment: .firstTextBaseline, spacing: 6) {
                        Text(verbatim: name).font(.headline).bookish().lineLimit(1)
                        Spacer(minLength: 4)
                        if let day = Day(row.lastDay) { Text(verbatim: day.brief()).font(.footnote).foregroundStyle(.secondary) }
                    }
                    if !row.subject.isEmpty { Text(row.subject.marked(query.words)).font(.subheadline.weight(.medium)).lineLimit(1) }
                    Text(snippet).font(.subheadline).foregroundStyle(.secondary).lineLimit(2)
                    Label { Text("\(row.count) messages") } icon: { Image(systemName: Words.channelSymbol(row.source)) }
                        .font(.footnote)
                        .foregroundStyle(.secondary)
                        .accessibilityLabel(Text(verbatim: "\(Words.channel(row.source)), \(String(localized: "\(row.count) messages"))"))
                }
            }
        }
        .accessibilityIdentifier("conversation-row")
    }

    private var name: String {
        let name = row.person?.name ?? row.title
        if row.isGroup, name.isEmpty { return String(localized: "Group without a name") }
        return row.others > 0 ? "\(Words.name(name)) +\(row.others)" : Words.name(name)
    }

    @ViewBuilder private var face: some View {
        if let person = row.person {
            Avatar(uid: person.uid, name: person.name, band: person.band, hasPhoto: person.hasPhoto)
        } else {
            Image(systemName: row.isGroup ? "person.3.fill" : Words.channelSymbol(row.source))
                .font(.system(size: 16))
                .foregroundStyle(.secondary)
                .frame(width: 44, height: 44)
                .background(Color.secondary.opacity(0.14), in: .circle)
                .padding(3)
                .accessibilityHidden(true)
        }
    }

    private var snippet: AttributedString {
        let text = switch row.snippetKind {
        case _ where !row.snippet.isEmpty: row.snippet
        case "voice": Words.voice(row.snippetSeconds)
        default: Words.messageKind(row.snippetKind)
        }
        return (row.snippetFromMe ? String(localized: "You: \(text)") : text).marked(query.words)
    }
}

/// The filters of the list of conversations. Nothing changes behind until the person says so.
private struct MessagesFilterSheet: View {
    @State var query: MessagesQuery
    let channels: [String: Int]
    let voice: ConversationsPage.Voice?
    let apply: (MessagesQuery) -> Void
    @Environment(\.dismiss) private var dismiss

    private static let years = Array((1985...max(1985, Day().year)).reversed())

    var body: some View {
        NavigationStack {
            Form {
                Section("Channels") {
                    ForEach(shown, id: \.self) { channel in
                        Button { query.channels.formSymmetricDifference([channel]) } label: {
                            HStack {
                                Label { Text(verbatim: Words.channel(channel)).foregroundStyle(.primary) } icon: { Image(systemName: Words.channelSymbol(channel)) }
                                Spacer()
                                Text(channels[channel] ?? 0, format: .number).foregroundStyle(.secondary).monospacedDigit()
                                Image(systemName: "checkmark").fontWeight(.semibold).opacity(query.channels.contains(channel) ? 1 : 0).accessibilityHidden(true)
                            }
                        }
                        .accessibilityAddTraits(query.channels.contains(channel) ? .isSelected : [])
                    }
                }
                Section {
                    Picker("Written by", selection: $query.way) {
                        Text("Anybody").tag(MessagesQuery.Way.both)
                        Text("You").tag(MessagesQuery.Way.sent)
                        Text("Others").tag(MessagesQuery.Way.received)
                    }
                    Picker("Groups", selection: $query.groups) {
                        Text("Included").tag(MessagesQuery.Groups.with)
                        Text("Left out").tag(MessagesQuery.Groups.without)
                        Text("Only groups").tag(MessagesQuery.Groups.only)
                    }
                    if voice?.any == true || query.voice != .all {
                        Picker("Voice messages", selection: $query.voice) {
                            Text("All messages").tag(MessagesQuery.Voice.all)
                            Text("Only voice messages").tag(MessagesQuery.Voice.voice)
                            Text("Only the ones with their sound").tag(MessagesQuery.Voice.audio)
                        }
                    }
                }
                Section("Period") {
                    year("From", $query.from)
                    year("To", $query.to)
                }
                if query.filterCount > 0 {
                    Section { Button("Clear the filters", role: .destructive) { clear() } }
                }
            }
            .onPaper()
            .navigationTitle("Filters")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) { Button("Cancel") { dismiss() } }
                ToolbarItem(placement: .confirmationAction) {
                    Button("Show") {
                        if let from = query.from, let to = query.to, from > to { (query.from, query.to) = (to, from) }
                        apply(query)
                        dismiss()
                    }
                    .accessibilityIdentifier("show")
                }
            }
        }
        .presentationDetents([.medium, .large])
    }

    /// The channels with something in them, the busiest first.
    private var shown: [String] {
        channels.filter { $0.value > 0 || query.channels.contains($0.key) }
            .sorted { ($0.value, $1.key) > ($1.value, $0.key) }.map(\.key)
    }

    private func year(_ name: LocalizedStringKey, _ value: Binding<Int?>) -> some View {
        Picker(name, selection: value) {
            Text("Any year").tag(Int?.none)
            ForEach(Self.years, id: \.self) { Text(verbatim: String($0)).tag(Int?.some($0)) }
        }
    }

    private func clear() {
        let words = query.words
        query = MessagesQuery(person: query.person)
        query.words = words
    }
}
