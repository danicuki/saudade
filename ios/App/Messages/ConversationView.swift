import SaudadeCore
import SwiftUI

/// What opens a conversation: which one, and where in it.
struct ConversationLink: Hashable {
    let id: String
    let title: String
    let source: String
    var words = ""
    /// Who it was opened from, to leave out of an email conversation what is with other people.
    var person: String?
    var voice = MessagesQuery.Voice.all
    /// A moment, in seconds since 1970.
    var at: Int?
}

/// A conversation as it was written: the latest messages first on the screen, the earlier ones as
/// the person goes up, a search, and the months to go to.
struct ConversationView: View {
    private let link: ConversationLink
    @State private var store: ConversationStore
    @State private var voice: VoicePlayer
    @State private var isSearching = false

    init(link: ConversationLink, api: API) {
        self.link = link
        _store = State(initialValue: ConversationStore(id: link.id, api: api, words: link.words, person: link.person, voice: link.voice, at: link.at))
        _voice = State(initialValue: VoicePlayer(api: api))
    }

    var body: some View {
        @Bindable var store = store
        content
            .frame(maxWidth: .infinity, maxHeight: .infinity)
            .background(Color.paper)
            .navigationTitle(Text(verbatim: title))
            .navigationBarTitleDisplayMode(.inline)
            .toolbar { toolbar }
            .searchable(text: $store.words, isPresented: $isSearching, prompt: Text("Words in this conversation"))
            .autocorrectionDisabled()
            .textInputAutocapitalization(.never)
            .environment(voice)
            .task { await store.openIfNeeded() }
            .onDisappear { voice.stop() }
    }

    private var title: String { store.about.map { Words.conversation($0) } ?? link.title }

    @ViewBuilder private var content: some View {
        if let about = store.about {
            messages(about)
                .overlay { if store.messages.isEmpty { ContentUnavailableView("No message to show", systemImage: "text.bubble") } }
                .safeAreaInset(edge: .top, spacing: 0) { others(about) }
                .safeAreaInset(edge: .bottom, spacing: 0) { foot }
        } else if let failure = store.failure {
            TroubleView(failure: failure) { await store.open() }
        } else {
            ProgressView().controlSize(.large)
        }
    }

    private func messages(_ about: Conversation) -> some View {
        @Bindable var store = store
        // Not a lazy stack: that one guesses the heights of the lines it did not draw yet, and while
        // the list is held at a message the two can go on correcting each other without end.
        return ScrollView {
            VStack(spacing: 0) {
                ForEach(lines) { line in
                    VStack(spacing: 8) {
                        if line.startsDay { DayMark(day: line.day) }
                        if about.source == "email" {
                            EmailCard(message: line.message, showsSubject: line.startsSubject, words: store.words, isFound: store.found == line.id)
                        } else {
                            Bubble(message: line.message, showsSender: about.isGroup && line.startsSender, words: store.words, isFound: store.found == line.id)
                        }
                    }
                    // The space is inside the lines: whatever is in the middle of the screen, it is one of them.
                    .padding(.horizontal, 12)
                    .padding(.vertical, about.source == "email" ? 7 : 2.5)
                }
            }
            .scrollTargetLayout()
            .padding(.vertical, 8)
        }
        .defaultScrollAnchor(store.startsAtEnd ? .bottom : nil)
        .scrollPosition(id: $store.visible, anchor: .center)
        .id(store.turn)
        .scrollDismissesKeyboard(.immediately)
        .overlay(alignment: .top) { if store.isLoadingEarlier || store.isLoading { waiting } }
        .overlay(alignment: .bottom) { if store.isLoadingLater { waiting } }
        .accessibilityIdentifier("conversation")
    }

    private var waiting: some View {
        ProgressView().padding(10).background(.regularMaterial, in: .circle).padding(8)
    }

    // MARK: Around the messages

    @ToolbarContentBuilder private var toolbar: some ToolbarContent {
        ToolbarItem(placement: .principal) {
            if let person = store.about?.person {
                NavigationLink(value: Route.person(uid: person.uid, name: person.name)) { heading }
                    .buttonStyle(.plain)
                    .accessibilityHint("Opens the person's page.")
            } else {
                heading
            }
        }
        ToolbarItemGroup(placement: .topBarTrailing) {
            if let months = store.about?.months, months.count > 1 {
                Menu {
                    ForEach(years(months), id: \.year) { year in
                        Menu {
                            ForEach(year.months, id: \.self) { month in
                                Button { store.go(toMonth: month) } label: { Text(verbatim: Day(month + "-01")?.monthAndYear ?? month) }
                            }
                        } label: {
                            Text(verbatim: year.year)
                        }
                    }
                } label: {
                    Label("Go to a month", systemImage: "calendar")
                }
                .accessibilityIdentifier("months")
            }
            Button("Search", systemImage: "magnifyingglass") { isSearching = true }
        }
    }

    private var heading: some View {
        VStack(spacing: 0) {
            Text(verbatim: title).font(.headline).bookish().lineLimit(1)
            HStack(spacing: 4) {
                Image(systemName: Words.channelSymbol(link.source)).imageScale(.small).accessibilityLabel(Text(verbatim: Words.channel(link.source)))
                if let about = store.about { Text("\(about.total) messages") }
            }
            .font(.caption)
            .foregroundStyle(.secondary)
        }
        .accessibilityElement(children: .combine)
    }

    private func years(_ months: [String]) -> [(year: String, months: [String])] {
        Dictionary(grouping: months) { String($0.prefix(4)) }.map { ($0.key, $0.value.sorted()) }.sorted { $0.0 > $1.0 }
    }

    /// An email conversation opened from somebody hides what is with other people only.
    @ViewBuilder private func others(_ about: Conversation) -> some View {
        if about.hidden > 0 || store.showsEveryone {
            HStack {
                if store.showsEveryone {
                    Text("The whole conversation is shown.")
                } else {
                    Text("\(about.hidden) messages with other people are left out.")
                }
                Spacer()
                Button(store.showsEveryone ? "Only with this person" : "Show all") { store.show(everyone: !store.showsEveryone) }
            }
            .font(.footnote)
            .padding(.horizontal, 16)
            .padding(.vertical, 8)
            .background(.bar)
        }
    }

    @ViewBuilder private var foot: some View {
        if let failure = store.failure {
            StaleRow(failure: failure) { await store.open() }
                .frame(maxWidth: .infinity, alignment: .leading)
                .padding(.horizontal, 16)
                .background(.bar)
        } else if store.isSeeking, !store.isLoading || !store.hits.isEmpty {
            HStack(spacing: 20) {
                Text(verbatim: place).monospacedDigit().accessibilityIdentifier("found")
                Spacer()
                Button("Previous match", systemImage: "chevron.up") { store.step(-1) }
                Button("Next match", systemImage: "chevron.down") { store.step(1) }
            }
            .labelStyle(.iconOnly)
            .disabled(store.hits.count < 2)
            .font(.body.weight(.medium))
            .padding(.horizontal, 16)
            .padding(.vertical, 12)
            .background(.bar)
        }
    }

    private var place: String {
        if store.hits.isEmpty { return String(localized: "Not in this conversation") }
        let (at, all) = ((store.hit + 1).formatted(), store.hitCount.formatted())
        return store.words.isEmpty ? String(localized: "Voice message \(at) of \(all)") : String(localized: "Match \(at) of \(all)")
    }

    // MARK: The lines

    /// A message with what it starts: a day, the turn of somebody in a group, a subject.
    private struct Line: Identifiable {
        let message: Message
        let day: Day
        let startsDay: Bool
        let startsSender: Bool
        let startsSubject: Bool
        var id: Int { message.id }
    }

    private var lines: [Line] {
        var out: [Line] = []
        out.reserveCapacity(store.messages.count)
        for message in store.messages {
            let day = Day(message.moment)
            let last = out.last
            let startsDay = last?.day != day
            out.append(Line(message: message, day: day, startsDay: startsDay,
                            startsSender: startsDay || last?.message.fromMe != message.fromMe || last?.message.sender != message.sender,
                            startsSubject: Words.subject(last?.message.subject) != Words.subject(message.subject)))
        }
        return out
    }
}

private struct DayMark: View {
    let day: Day

    var body: some View {
        Text(verbatim: day.long)
            .font(.footnote.weight(.medium))
            .foregroundStyle(.secondary)
            .padding(.top, 12)
            .accessibilityAddTraits(.isHeader)
    }
}

/// A message of a chat.
private struct Bubble: View {
    let message: Message
    let showsSender: Bool
    let words: String
    let isFound: Bool

    var body: some View {
        VStack(alignment: .trailing, spacing: 2) {
            VStack(alignment: .leading, spacing: 4) {
                if showsSender, !message.fromMe, let sender = message.sender { SenderName(sender: sender) }
                if message.isVoice {
                    VoiceBody(message: message, words: words)
                } else if message.kindCode != "text" || message.text.isEmpty {
                    Label { Text(verbatim: Words.messageKind(message.kindCode)).italic() } icon: { Image(systemName: Words.messageSymbol(message.kindCode)) }
                        .font(.subheadline)
                }
                if !message.text.isEmpty { Text(message.text.marked(words)).fixedSize(horizontal: false, vertical: true) }
            }
            Text(message.moment, format: .dateTime.hour().minute()).font(.caption2).opacity(0.75)
        }
        .foregroundStyle(message.fromMe ? Color.white : Color.primary)
        .padding(.horizontal, 12)
        .padding(.vertical, 8)
        .background(message.fromMe ? Color.emberFill : Color.bubble, in: .rect(cornerRadius: 18))
        .overlay { if isFound { RoundedRectangle(cornerRadius: 18).strokeBorder(.yellow, lineWidth: 3) } }
        .contextMenu {
            if let text = message.transcript ?? (message.text.isEmpty ? nil : message.text) {
                Button("Copy", systemImage: "doc.on.doc") { Clipboard.copy(text) }
            }
        }
        .frame(maxWidth: .infinity, alignment: message.fromMe ? .trailing : .leading)
        .padding(message.fromMe ? .leading : .trailing, 44)
        .accessibilityElement(children: message.isVoice ? .contain : .combine)
        .accessibilityHint(message.fromMe ? Text("Written by you") : Text(verbatim: ""))
    }
}

private struct SenderName: View {
    let sender: Party

    var body: some View {
        let name = Text(verbatim: Words.name(sender.name)).font(.footnote.weight(.semibold))
        if let uid = sender.uid, !uid.isEmpty {
            NavigationLink(value: Route.person(uid: uid, name: sender.name)) { name.foregroundStyle(.tint) }.buttonStyle(.plain)
        } else {
            name
        }
    }
}

/// An email of a conversation, with who it is from and to.
private struct EmailCard: View {
    let message: Message
    let showsSubject: Bool
    let words: String
    let isFound: Bool
    @State private var isOpen = false
    @Environment(\.openURL) private var openURL

    /// A longer email shows its start and a button.
    private static let long = 1200

    var body: some View {
        VStack(alignment: .leading, spacing: 8) {
            if showsSubject {
                Text((message.subject.flatMap { $0.isEmpty ? nil : $0 } ?? String(localized: "(no subject)")).marked(words))
                    .font(.headline)
                    .bookish()
            }
            HStack(alignment: .firstTextBaseline) {
                Text(verbatim: parties)
                Spacer()
                Text(message.moment, format: .dateTime.hour().minute())
            }
            .font(.footnote)
            .foregroundStyle(.secondary)
            if message.text.isEmpty {
                Text("This email has no text.").italic().foregroundStyle(.secondary)
            } else {
                Text(shown.marked(words)).textSelection(.enabled)
            }
            if isCut { Button("Show the whole email") { isOpen = true }.font(.subheadline) }
            if message.attachments > 0 {
                Label { Text("\(message.attachments) attachments") } icon: { Image(systemName: "paperclip") }.font(.footnote).foregroundStyle(.secondary)
            }
            if let gmail = message.gmail.flatMap(URL.init(string:)), gmail.scheme == "https" {
                Button("Open in Gmail", systemImage: "arrow.up.right.square") { openURL(gmail) }.font(.footnote)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
        .padding(14)
        .background(Color.bubble, in: .rect(cornerRadius: 16))
        .overlay(alignment: .leading) {
            if message.fromMe { UnevenRoundedRectangle(topLeadingRadius: 16, bottomLeadingRadius: 16).fill(Color.emberFill).frame(width: 4) }
        }
        .overlay { if isFound { RoundedRectangle(cornerRadius: 16).strokeBorder(.yellow, lineWidth: 3) } }
    }

    private var isCut: Bool { !isOpen && message.text.count > Self.long }

    /// The start of a long email, unless the words looked for come later in it.
    private var shown: String {
        guard isCut, message.text.places(of: words).isEmpty else { return message.text }
        return message.text.prefix(Self.long) + "…"
    }

    private var parties: String {
        func name(_ one: Message.Address) -> String {
            one.isMe ? String(localized: "you") : one.name.isEmpty ? one.email : one.name
        }
        let from = message.from.map(name) ?? (message.fromMe ? String(localized: "you") : "?")
        let to = (message.to ?? []).map(name)
        guard !to.isEmpty else { return from }
        let more = to.count > 3 ? " +\(to.count - 3)" : ""
        return "\(from) → \(to.prefix(3).joined(separator: ", "))\(more)"
    }
}
