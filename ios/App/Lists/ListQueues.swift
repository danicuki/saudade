import SaudadeCore
import SwiftUI

/// Who may belong to a list, one at a time, with what they said.
struct ListSuggestionsView: View {
    let api: API
    let list: Int
    @State private var queue: Queue<ListSuggestions.Item>
    @State private var said = Loader<ListEvidence>()
    @Environment(Notices.self) private var notices

    init(api: API, list: Int) {
        (self.api, self.list) = (api, list)
        _queue = State(initialValue: api.suggestionQueue(list))
    }

    var body: some View {
        QueueScreen(queue: queue) { item in
            Section {
                NavigationLink(value: Route.person(uid: item.person.uid, name: item.person.name)) {
                    SomeoneRow(person: item.person, details: Words.role(code: item.person.mainRole))
                }
                ForEach(reasons(item), id: \.self) { Text(verbatim: $0).font(.subheadline) }
            }
            if item.mentions > 0 { messages }
        } answers: { item in
            TwoAnswers(no: "Not in the list", yes: "In the list") { answer(item, $0) }
        }
        .navigationTitle("Who may belong")
        .task(id: queue.current?.id) {
            guard let item = queue.current, item.mentions > 0 else { return }
            await said.load { [api, list] in try await api.evidence(list, of: item.person.uid) }
        }
        .accessibilityIdentifier("list-suggestions")
    }

    private func reasons(_ item: ListSuggestions.Item) -> [String] {
        let words = item.words.map { "“\($0)”" }.formatted(.list(type: .and))
        let circles = item.circles.map { "“\($0)”" }.formatted(.list(type: .and))
        return [item.mentions > 0 ? String(localized: "\(item.mentions) messages with \(words)") : nil,
                item.circles.isEmpty ? nil : String(localized: "In the circle \(circles)"),
                Words.closeness(today: item.person.today, peak: item.person.peak)?.capitalizedFirst].compactMap { $0 }
    }

    private var messages: some View {
        Section("What was said") {
            if said.isLoading || said.value == nil && said.failure == nil {
                ProgressView().frame(maxWidth: .infinity)
            } else if let failure = said.failure {
                Text(verbatim: Trouble(failure).title).foregroundStyle(.secondary)
            } else if let found = said.value {
                ForEach(Array(found.items.enumerated()), id: \.offset) { _, one in
                    VStack(alignment: .leading, spacing: 4) {
                        Text(one.passage)
                        Text(verbatim: source(one)).font(.footnote).foregroundStyle(.secondary)
                    }
                    .accessibilityElement(children: .combine)
                }
                if found.total > found.items.count { Text("and \(found.total - found.items.count) more").foregroundStyle(.secondary) }
            }
        }
    }

    private func source(_ one: ListEvidence.Item) -> String {
        let place = one.group.map { $0.isEmpty ? String(localized: "Group without a name") : $0 } ?? Words.channel(one.channel)
        let date = Date(timeIntervalSince1970: one.time).formatted(.dateTime.day().month(.abbreviated).year())
        return [one.mine ? String(localized: "you") : nil, place, date].compactMap { $0 }.joined(separator: " · ")
    }

    private func answer(_ item: ListSuggestions.Item, _ member: Bool) {
        Task {
            do {
                try await queue.answer {
                    let change = try await api.setInList(item.person.uid, list: list, member: member)
                    let back: Queue<ListSuggestions.Item>.Undo = { [api, list] in try await api.setInList(change.uid, list: list, member: change.before) }
                    return back
                }
            } catch {
                notices.complain(error)
            }
        }
    }
}

extension ListEvidence.Item {
    /// The words around the one looked for, with a mark on it.
    var passage: AttributedString {
        var found = AttributedString(word)
        found[AttributeScopes.SwiftUIAttributes.BackgroundColorAttribute.self] = Color.yellow
        found[AttributeScopes.SwiftUIAttributes.ForegroundColorAttribute.self] = Color.black
        return AttributedString(before) + found + AttributedString(after)
    }
}

extension String {
    var capitalizedFirst: String { prefix(1).localizedUppercase + dropFirst() }
}

/// Email addresses brought into a list that nobody has: whose is each?
struct ListAddressesView: View {
    let api: API
    let list: Int
    @State private var queue: Queue<LooseAddresses.Item>
    @State private var isSearching = false
    @State private var showsAside = false
    @Environment(Notices.self) private var notices

    init(api: API, list: Int) {
        (self.api, self.list) = (api, list)
        _queue = State(initialValue: api.looseAddressQueue(list))
    }

    var body: some View {
        QueueScreen(queue: queue) { item in
            Section {
                VStack(alignment: .leading, spacing: 4) {
                    Text(verbatim: item.written).font(.headline).textSelection(.enabled)
                    if !item.hint.isEmpty { Text(verbatim: item.hint).foregroundStyle(.secondary) }
                }
                if let holder = item.holder {
                    if holder.isOwner {
                        Text("This email is yours.")
                    } else {
                        NavigationLink(value: Route.person(uid: holder.uid, name: holder.name)) { Text("\(Words.name(holder.name)) has it, and is not a person.") }
                    }
                } else if !item.canLink {
                    Text("This is not a valid email, so nobody can have it.")
                }
            } footer: {
                Text("It came with the emails you added to the list, and nobody in the map has it.")
            }
            if item.holder == nil, item.canLink { whose(item) }
        } answers: { item in
            Button { aside(item) } label: { Text("Nobody I keep here").frame(maxWidth: .infinity) }
                .buttonStyle(.bordered)
                .accessibilityIdentifier("aside")
        }
        .navigationTitle("Whose is this email?")
        .toolbar {
            ToolbarItem(placement: .secondaryAction) { Button("The ones put aside", systemImage: "archivebox") { showsAside = true } }
        }
        .sheet(isPresented: $isSearching) {
            if let item = queue.current {
                PeoplePicker("Whose is this email?", api: api, words: item.hint, closesAfterOne: true) { await link(item, to: $0.uid) }
            }
        }
        .sheet(isPresented: $showsAside) { AsideSheet(api: api, list: list) { await queue.load() } }
        .accessibilityIdentifier("list-addresses")
    }

    private func whose(_ item: LooseAddresses.Item) -> some View {
        Section("It belongs to") {
            ForEach(item.candidates) { candidate in
                Button { Task { await link(item, to: candidate.person.uid) } } label: {
                    SomeoneRow(person: candidate.person, details: [why(candidate.why), candidate.email].filter { !$0.isEmpty }.joined(separator: " · ")) {
                        Image(systemName: "link").foregroundStyle(.tint).accessibilityHidden(true)
                    }
                }
                .buttonStyle(.plain)
                .accessibilityHint("The email becomes theirs, and they go into the list.")
            }
            Button("Somebody else", systemImage: "magnifyingglass") { isSearching = true }
        }
        .disabled(queue.isSaving)
    }

    private func why(_ code: String) -> String {
        switch code {
        case "file": String(localized: "same name")
        case "name": String(localized: "name like the address")
        case "address": String(localized: "another email that starts the same")
        default: ""
        }
    }

    private func link(_ item: LooseAddresses.Item, to uid: String) async {
        do {
            try await queue.answer {
                let linked = try await api.link(item.address, to: uid, list: list)
                notices.say(String(localized: "\(linked.email) is now of \(Words.name(linked.name))"))
                let back: Queue<LooseAddresses.Item>.Undo = { [api] in try await api.removeEmail(linked.email, from: linked.uid) }
                return back
            }
        } catch {
            notices.complain(error)
        }
    }

    private func aside(_ item: LooseAddresses.Item) {
        Task {
            do {
                try await queue.answer {
                    try await api.setAside(item.address, true, list: list)
                    let back: Queue<LooseAddresses.Item>.Undo = { [api, list] in try await api.setAside(item.address, false, list: list) }
                    return back
                }
            } catch {
                notices.complain(error)
            }
        }
    }
}

/// The addresses the owner put aside, to bring one back.
private struct AsideSheet: View {
    let api: API
    let list: Int
    let changed: @MainActor () async -> Void
    @State private var found = Loader<LooseAddresses>()
    @State private var failure: Failure?

    var body: some View {
        NavigationStack {
            Loaded(loader: found, retry: load) { page in
                if page.items.isEmpty {
                    ContentUnavailableView("None was put aside", systemImage: "archivebox")
                } else {
                    List {
                        if let failure = failure ?? found.failure { Label(Trouble(failure).title, systemImage: Trouble(failure).symbol) }
                        ForEach(page.items) { item in
                            LabeledContent {
                                Button("Bring back") { bringBack(item) }.buttonStyle(.bordered)
                            } label: {
                                Text(verbatim: item.written)
                                if !item.hint.isEmpty { Text(verbatim: item.hint) }
                            }
                        }
                    }
                    .onPaper()
                }
            }
            .navigationTitle("Put aside")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar { ToolbarItem(placement: .confirmationAction) { DoneButton() } }
        }
        .task { await load() }
    }

    private func load() async { await found.load { [api, list] in try await api.looseAddresses(list, aside: true) } }

    private func bringBack(_ item: LooseAddresses.Item) {
        Task {
            do {
                try await api.setAside(item.address, false, list: list)
                failure = nil
                await load()
                await changed()
            } catch {
                failure = Failure(error)
            }
        }
    }
}
