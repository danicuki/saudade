import SaudadeCore
import SwiftUI

/// Somebody known by one name only, and the people it may be. More than one entry can be that person.
struct WhoIsView: View {
    let api: API
    @State private var queue: Queue<WhoIs>
    @State private var chosen: Set<Int> = []
    @Environment(Notices.self) private var notices

    init(api: API) {
        self.api = api
        _queue = State(initialValue: Queue {
            let items = try await api.whoIs().items
            return (items, items.count)
        })
    }

    var body: some View {
        QueueScreen(queue: queue) { question in
            Section { SideRows(side: question.person) } header: { Text("Who is this?") }
            ForEach(question.candidates) { candidate in
                Section {
                    SideRows(side: candidate.side, limit: 3)
                    Button { chosen.formSymmetricDifference([candidate.id]) } label: {
                        HStack {
                            Text("It is this one")
                            Spacer()
                            Image(systemName: chosen.contains(candidate.id) ? "checkmark.circle.fill" : "circle").imageScale(.large)
                        }
                    }
                    .accessibilityAddTraits(chosen.contains(candidate.id) ? .isSelected : [])
                    .accessibilityIdentifier("candidate")
                } header: {
                    Text("Chance: \(Words.chance(candidate.chance))")
                }
            }
        } answers: { question in
            Button { save(question) } label: {
                (chosen.isEmpty ? Text("None of these") : Text("It is the \(chosen.count) chosen")).frame(maxWidth: .infinity)
            }
            .prominent()
        }
        .navigationTitle("Who is this?")
        .onChange(of: queue.current?.id) { chosen = [] }
        .accessibilityIdentifier("who-is")
    }

    private func save(_ question: WhoIs) {
        let picked = question.candidates.map(\.id).filter(chosen.contains)
        queue.settle(api, notices) { try await api.decide(question, chosen: picked) }
    }
}

/// Entries with the same full name: the owner says which are one person.
struct SameNameView: View {
    let api: API
    @State private var queue: Queue<SameName>
    @State private var piles = Piles([])
    @Environment(Notices.self) private var notices

    init(api: API) {
        self.api = api
        _queue = State(initialValue: Queue {
            let items = try await api.sameNames().items
            return (items, items.count)
        })
    }

    var body: some View {
        QueueScreen(queue: queue) { group in
            Section {
                Button("All are one person", systemImage: "person") { piles.join() }
                Button("Each is another person", systemImage: "person.3") { piles.separate() }
            } header: {
                Text("\(group.entries.count) entries called \(group.name)")
            } footer: {
                Text("Give the same number to the entries of one person.")
            }
            ForEach(group.entries) { entry in
                Section {
                    SideRows(side: entry, limit: 3)
                    Picker("This is", selection: $piles[entry.identity]) {
                        ForEach(1...max(1, min(piles.people + 1, group.entries.count)), id: \.self) { Text("Person \($0)").tag($0) }
                    }
                }
            }
        } answers: { _ in
            Button { queue.settle(api, notices) { [piles] in try await api.decide(piles) } } label: {
                Text("Save: \(piles.people) people").frame(maxWidth: .infinity)
            }
            .prominent()
        }
        .navigationTitle("Same name")
        .onChange(of: queue.current?.id, initial: true) { piles = Piles(queue.current?.entries.map(\.identity) ?? []) }
        .accessibilityIdentifier("same-name")
    }
}

/// People the computer joined by itself on little evidence: the owner keeps them or takes them apart.
struct JoinedView: View {
    let api: API
    @State private var queue: Queue<Joined>
    @State private var kinds = Loader<JoinedPage>()
    /// One kind of evidence, "org" for joins with a company, or nil for all people.
    @State private var evidence: String?
    @Environment(Notices.self) private var notices

    init(api: API) {
        self.api = api
        _queue = State(initialValue: Queue(Self.ask(api, nil)))
    }

    private static func ask(_ api: API, _ evidence: String?) -> Queue<Joined>.Ask {
        {
            let page = try await api.joined(evidence: evidence)
            let total = evidence == "org" ? page.withCompanies : evidence.map { page.bands[$0] ?? 0 } ?? page.bands.values.reduce(0, +)
            return (page.items, max(total, page.items.count))
        }
    }

    var body: some View {
        QueueScreen(queue: queue) { joined in
            JoinedRows(joined: joined)
        } answers: { joined in
            TwoAnswers(no: "Different people", yes: "Same person") { same in queue.settle(api, notices) { try await api.decide(joined, same: same) } }
        }
        .navigationTitle("Joined by the computer")
        .toolbar {
            ToolbarItem(placement: .topBarTrailing) {
                Menu("Filters", systemImage: "line.3.horizontal.decrease.circle") {
                    Picker("Joined because of", selection: $evidence) {
                        Text("Everything").tag(String?.none)
                        ForEach(shown, id: \.0) { code, count in Text(verbatim: "\(Words.evidenceKind(code)) (\(count.formatted()))").tag(String?.some(code)) }
                    }
                }
            }
        }
        .task { if kinds.value == nil { await kinds.load { [api] in try await api.joined() } } }
        .onChange(of: evidence) { Task { await queue.change(Self.ask(api, evidence)) } }
        .accessibilityIdentifier("joined")
    }

    private var shown: [(String, Int)] {
        guard let page = kinds.value else { return [] }
        let bands = page.bands.filter { $0.value > 0 }.sorted { $0.value > $1.value }.map { ($0.key, $0.value) }
        return bands + (page.withCompanies > 0 ? [("org", page.withCompanies)] : [])
    }
}

private struct JoinedRows: View {
    let joined: Joined

    var body: some View {
        Section {
            NavigationLink(value: Route.person(uid: joined.uid, name: joined.name)) {
                FaceRow {
                    Avatar(uid: joined.uid, name: joined.name, band: .none, hasPhoto: joined.hasPhoto)
                } content: {
                    VStack(alignment: .leading, spacing: 3) {
                        Text(verbatim: Words.name(joined.name)).font(.headline).bookish()
                        Text(verbatim: Words.evidence(joined.evidence)).font(.subheadline).foregroundStyle(.secondary)
                    }
                }
            }
            if joined.isDoubtful {
                Label("Your other answers suggest they are different people.", systemImage: "exclamationmark.triangle").font(.subheadline)
            }
        }
        part("Part A", joined.a)
        part("Part B", joined.b)
        let facts = joined.candidate?.facts ?? []
        if !facts.isEmpty || joined.candidate?.chance != nil || !joined.sharedGroups.isEmpty {
            Section("Why they may be one") {
                if let chance = joined.candidate?.chance {
                    LabeledContent("Chance of being the same") { Text(verbatim: Words.chance(chance)) }
                }
                FactRows(facts: facts)
                if !joined.sharedGroups.isEmpty { Text("Groups in common: \(joined.sharedGroups.prefix(3).formatted())").font(.subheadline) }
            }
        }
    }

    private func part(_ title: LocalizedStringKey, _ part: Joined.Part) -> some View {
        Section(title) {
            VStack(alignment: .leading, spacing: 3) {
                Text(verbatim: part.names.isEmpty ? Words.name("") : part.names.formatted(.list(type: .and))).font(.headline).bookish()
                let work = part.cards.map { [$0.title, $0.org].filter { !$0.isEmpty }.joined(separator: " · ") }.filter { !$0.isEmpty }.withoutRepeats
                if let first = work.first { Text(verbatim: first).font(.subheadline).foregroundStyle(.secondary) }
                if let period = part.period, period.messages > 0 {
                    Text(verbatim: [Words.years(period.first, period.last), String(localized: "\(period.messages) messages")].compactMap { $0 }.joined(separator: " · "))
                        .font(.subheadline)
                        .foregroundStyle(.secondary)
                }
            }
            AccountLines(accounts: part.identities, limit: 6)
        }
    }
}

extension Words {
    static func evidenceKind(_ code: String) -> String {
        switch code {
        case "calib": String(localized: "your earlier answers")
        case "judge": String(localized: "compared by the model")
        case "approx": String(localized: "similar name")
        case "name": String(localized: "same name")
        case "written": String(localized: "contact they wrote")
        case "signature": String(localized: "email signature")
        case "org": String(localized: "with a company")
        default: code
        }
    }
}
