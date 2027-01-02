import SaudadeCore
import SwiftUI

/// A person's page: how to reach them, the story, closeness over the years, and what is known, with
/// the long lists one tap further.
struct PersonView: View {
    private let api: API
    private let name: String
    @State private var store: PersonStore
    @State private var isEditing = false
    @State private var isListing = false
    @State private var isCommenting = false
    @State private var proving: LifeFact?
    @Environment(Notices.self) private var notices

    init(uid: String, name: String, api: API) {
        self.api = api
        self.name = name
        _store = State(initialValue: PersonStore(uid: uid, api: api))
    }

    var body: some View {
        Loaded(loader: store.person, retry: { await store.load() }) { page($0) }
            .navigationTitle(Text(verbatim: Words.name(store.person.value?.name ?? name)))
            .navigationBarTitleDisplayMode(.inline)
            .toolbar { toolbar }
            .sheet(isPresented: $isEditing) {
                if let person = store.person.value { EditPersonSheet(store: store, person: person) }
            }
            .sheet(isPresented: $isListing) {
                if let person = store.person.value { listSheet(person) }
            }
            .sheet(isPresented: $isCommenting) {
                CommentForm(api: api, about: NewComment(screen: .person, person: PersonLink(uid: store.uid, name: store.person.value?.name ?? name)))
            }
            .sheet(item: $proving) { ProofSheet(uid: store.uid, fact: $0, api: api) }
            .task { if store.person.value == nil { await store.load() } }
    }

    private func page(_ person: Person) -> some View {
        List {
            if let failure = store.person.failure { StaleRow(failure: failure, retry: { await store.load() }) }
            PersonHeader(person: person)
            PendingSection(store: store, said: person.said)
            if let story = person.story, !story.text.isEmpty {
                StorySection(story: story, judge: judge, write: person.isMe || store.work.isRunning ? nil : writeStory)
            } else if !person.isMe, person.isPerson {
                noStory
            }
            WorkSection(work: store.work)
            if let unwritten = store.unwritten {
                Section {
                    (unwritten == .story ? Text("The model on your computer did not write the story. Nothing changed.")
                        : Text("The model on your computer did not write the names of the topics. Nothing changed."))
                        .font(.footnote)
                        .foregroundStyle(.secondary)
                }
            }
            ClosenessSection(person: person)
            if !person.isMe { forYou(person) }
            if person.said.life.contains(where: { !$0.wrong }) { life(person.said.life.filter { !$0.wrong }) }
            recent(person)
            if !person.topics.isEmpty { topics(person.topics, inOtherLanguage: person.said.topicsInOtherLanguage) }
            if !person.facts.isEmpty { facts(person.facts) }
            people(person)
            more(person)
        }
        .onPaper()
        .pullToRefresh { await store.load() }
        .accessibilityIdentifier("person")
    }

    private var noStory: some View {
        Section {
            Button("Write the story", systemImage: "text.book.closed", action: writeStory).disabled(store.work.isRunning).accessibilityIdentifier("write-story")
        } header: {
            Text("Your story")
        } footer: {
            Text("The model on your computer reads your conversations and tells the story in a few sentences.")
        }
    }

    private func writeStory() {
        Task { do { try await store.writeStory() } catch { notices.complain(error) } }
    }

    // MARK: Who they are for the owner

    private func forYou(_ person: Person) -> some View {
        Section("Who they are to you") {
            Button { isEditing = true } label: {
                VStack(alignment: .leading, spacing: 8) {
                    if person.roles.isEmpty {
                        Text("No role yet").foregroundStyle(.secondary)
                    } else {
                        Flow { ForEach(person.roles) { Chip(text: Words.role($0), symbol: $0.isSaid ? "checkmark" : nil, color: $0.isSaid ? .ember : .secondary) } }
                    }
                    if let note = person.said.owner?.note, !note.isEmpty { Text(verbatim: note).foregroundStyle(.primary) }
                }
                .frame(maxWidth: .infinity, alignment: .leading)
                .contentShape(.rect)
            }
            .buttonStyle(.plain)
            .accessibilityHint("Opens the form to change it.")
            let lists = person.said.lists.filter { $0.member == true }
            Button { isListing = true } label: {
                if lists.isEmpty {
                    Label("Add to a list", systemImage: "text.badge.plus")
                } else {
                    Label { Text(verbatim: lists.map(\.name).formatted()).foregroundStyle(.primary) } icon: { Image(systemName: "list.bullet") }
                }
            }
        }
    }

    private func listSheet(_ person: Person) -> some View {
        ListSheet(api: api, title: String(localized: "Lists"), members: Set(person.said.lists.filter { $0.member == true }.map(\.id))) { list, wasMember in
            await change(wasMember ? String(localized: "Out of “\(list.name)”") : String(localized: "In “\(list.name)”")) {
                try await $0.setInList($1, list: list.id, member: !wasMember)
            }
        }
    }

    // MARK: Dated facts

    private func life(_ facts: [LifeFact]) -> some View {
        Section {
            ForEach(facts) { fact in
                Button { proving = fact } label: {
                    Label {
                        VStack(alignment: .leading, spacing: 2) {
                            Text(verbatim: fact.text).foregroundStyle(.primary)
                            HStack(spacing: 4) {
                                Text(verbatim: fact.when)
                                if fact.right { Image(systemName: "checkmark.circle.fill").foregroundStyle(.green).accessibilityLabel("you said it is right") }
                            }
                            .font(.subheadline)
                            .foregroundStyle(.secondary)
                        }
                    } icon: {
                        Image(systemName: Words.lifeKind(fact.kindCode))
                    }
                }
                .accessibilityHint("Shows the messages that tell it.")
                .swipeActions(edge: .leading) {
                    Button("Right", systemImage: "checkmark") { judgeLife(fact, right: fact.right ? nil : true) }.tint(.green)
                }
                .swipeActions(edge: .trailing) {
                    Button("Wrong", systemImage: "xmark") { judgeLife(fact, right: false) }.tint(.red)
                }
            }
        } header: {
            Text("Life line")
        } footer: {
            Text("What the messages tell, with dates.")
        }
    }

    private func judgeLife(_ fact: LifeFact, right: Bool?) {
        let back: Work = { _ = try await $0.judgeLife($1, key: fact.key, right: nil) }
        Task {
            await change(right == false ? String(localized: "Taken out of the life line") : String(localized: "Saved"),
                         undo: right == false ? back : nil) {
                _ = try await $0.judgeLife($1, key: fact.key, right: right)
            }
        }
    }

    // MARK: Messages

    @ViewBuilder private func recent(_ person: Person) -> some View {
        if let recent = store.preview.value, !recent.items.isEmpty {
            Section("Recent conversations") {
                ForEach(Array(recent.items.prefix(3).enumerated()), id: \.offset) { _, item in MessageRow(item: item, name: person.name) }
                NavigationLink(value: Route.messages(MessagesQuery(person: person.uid), title: Words.name(person.name))) { Text("All the conversations") }
                    .accessibilityIdentifier("all-conversations")
                NavigationLink(value: Route.ask(PersonLink(uid: person.uid, name: Words.name(person.name)))) { Text("Ask about your conversations") }
            }
        }
    }

    // MARK: What is known

    private func topics(_ topics: [Person.Topic], inOtherLanguage: Int) -> some View {
        Section("What you talk about") {
            ForEach(topics.filter { $0.verdict != "errado" }.prefix(6)) { topic in
                HStack {
                    Text(verbatim: topic.label)
                    Spacer()
                    Text(topic.share, format: .percent.precision(.fractionLength(0))).foregroundStyle(.secondary).monospacedDigit()
                }
                .accessibilityElement(children: .combine)
                .verdicts(topic.ref, topic.verdict) { judge(.topic, $0, $1) }
            }
            if inOtherLanguage > 0, !store.work.isRunning {
                Button("Write the names again in this language", systemImage: "character.bubble") {
                    Task { do { try await store.rewriteTopics() } catch { notices.complain(error) } }
                }
            }
        }
    }

    private func facts(_ facts: [Person.Fact]) -> some View {
        Section("Facts") {
            ForEach(facts.filter { $0.verdict != "errado" }) { fact in
                VStack(alignment: .leading, spacing: 2) {
                    Text(verbatim: Words.field(fact.field)).font(.footnote).foregroundStyle(.secondary)
                    Text(verbatim: Words.factValue(fact))
                    Text(verbatim: [Words.source(fact.source), fact.when].compactMap { $0 }.joined(separator: " · "))
                        .font(.footnote)
                        .foregroundStyle(.tertiary)
                }
                .accessibilityElement(children: .combine)
                .verdicts(fact.ref, fact.verdict) { judge(.fact, $0, $1) }
            }
        }
    }

    @ViewBuilder private func people(_ person: Person) -> some View {
        let ties = person.said.relations.people
        if !person.isMe {
            Section("People around them") {
                NavigationLink(value: Route.personTies(uid: person.uid, name: person.name)) { Label("Strongest ties", systemImage: "link") }
                    .accessibilityIdentifier("person-ties-row")
                ForEach(ties.prefix(5)) { tie in
                    NavigationLink(value: Route.person(uid: tie.uid, name: tie.name)) {
                        VStack(alignment: .leading, spacing: 2) {
                            Text(verbatim: tie.name).bookish()
                            Text(verbatim: tie.isSaid ? "\(tie.phrase) \(tie.name)" : String(localized: "likely: \(tie.phrase) \(tie.name)"))
                                .font(.subheadline)
                                .foregroundStyle(.secondary)
                        }
                    }
                }
                let named = Set(ties.prefix(5).map(\.uid))
                ForEach(person.mutual.filter { !named.contains($0.uid) }.prefix(5)) { other in
                    NavigationLink(value: Route.person(uid: other.uid, name: other.name)) {
                        VStack(alignment: .leading, spacing: 2) {
                            Text(verbatim: other.name).bookish()
                            Text("\(other.shared) groups in common").font(.subheadline).foregroundStyle(.secondary)
                        }
                    }
                }
            }
        }
    }

    private func more(_ person: Person) -> some View {
        Section {
            NavigationLink(value: Route.personDetails(store)) {
                Label("Addresses, groups and networks", systemImage: "point.3.connected.trianglepath.dotted")
            }
            if person.markedWrong > 0 {
                NavigationLink(value: Route.markedWrong(store)) {
                    LabeledContent { Text(person.markedWrong, format: .number) } label: { Label("Marked as wrong by you", systemImage: "hand.thumbsdown") }
                }
            }
        } footer: {
            if let merge = person.merge, merge.isWeak { Text("These addresses were joined by a guess. Have a look.") }
        }
    }

    // MARK: Actions

    @ToolbarContentBuilder private var toolbar: some ToolbarContent {
        ToolbarItemGroup(placement: .topBarTrailing) {
            if let person = store.person.value, !person.isMe {
                Button("Edit") { isEditing = true }.accessibilityIdentifier("edit")
                Menu {
                    Button("Add to a list", systemImage: "text.badge.plus") { isListing = true }
                    if person.said.keptOutByOwner {
                        Button("Contact again", systemImage: "person.crop.circle.badge.checkmark") {
                            act(.keepOut(false), String(localized: "\(person.name) can be suggested again"))
                        }
                    } else if !person.said.keptOutByRule {
                        Button("Do not contact", systemImage: "nosign", role: .destructive) {
                            act(.keepOut(true), String(localized: "\(person.name) will not be suggested any more"))
                        }
                    }
                    Section {
                        if person.isPerson {
                            Button("It is a company", systemImage: "building.2") {
                                act(.company, String(localized: "\(person.name) is now a company"))
                            }
                            Button("It is not a person", systemImage: "gearshape.2") {
                                act(.notPerson, String(localized: "\(person.name) left the list of people"))
                            }
                        } else {
                            Button("It is a person", systemImage: "person") {
                                act(.person, String(localized: "\(person.name) is a person"))
                            }
                        }
                    }
                    Button("Write a comment", systemImage: "exclamationmark.bubble") { isCommenting = true }
                } label: {
                    Label("More actions", systemImage: "ellipsis.circle")
                }
                .accessibilityIdentifier("actions")
            }
        }
    }

    private func act(_ action: API.Action, _ done: String) {
        Task { await notices.act(done) { try await store.act(action) } undo: { try await store.undo($0) } }
    }

    private func judge(_ area: API.Area, _ ref: String, _ right: Bool?) {
        let back: Work = { try await $0.judge($1, area, ref: ref, right: nil) }
        Task {
            await change(right == false ? String(localized: "Marked as wrong") : String(localized: "Saved"),
                         undo: right == false ? back : nil) {
                try await $0.judge($1, area, ref: ref, right: right)
            }
        }
    }

    private typealias Work = @Sendable (API, String) async throws -> Void

    private func change(_ done: String, undo: Work? = nil, _ work: Work) async {
        do {
            try await store.change(work)
            guard let undo else { return notices.say(done) }
            notices.say(done) {
                do { try await store.change(undo) } catch { notices.complain(error) }
            }
        } catch {
            notices.complain(error)
        }
    }
}

extension View {
    /// Right and wrong, on a swipe and on a long press. Tapping the same answer again takes it back.
    @ViewBuilder func verdicts(_ ref: String?, _ verdict: String?, _ judge: @escaping @MainActor (String, Bool?) -> Void) -> some View {
        if let ref {
            swipeActions(edge: .leading) {
                Button("Right", systemImage: "checkmark") { judge(ref, verdict == "ok" ? nil : true) }.tint(.green)
            }
            .swipeActions(edge: .trailing) {
                Button("Wrong", systemImage: "xmark") { judge(ref, false) }.tint(.red)
            }
            .contextMenu {
                Button(verdict == "ok" ? "Take back “right”" : "Right", systemImage: "checkmark") { judge(ref, verdict == "ok" ? nil : true) }
                Button("Wrong", systemImage: "xmark", role: .destructive) { judge(ref, false) }
            }
        } else {
            self
        }
    }
}
