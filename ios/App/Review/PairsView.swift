import SaudadeCore
import SwiftUI

/// Two people who may be one, the most uncertain first.
struct PairsView: View {
    let api: API
    @State private var queue: Queue<Pair>
    @Environment(Notices.self) private var notices

    init(api: API) {
        self.api = api
        _queue = State(initialValue: Queue {
            let page = try await api.pairs()
            return (page.items, page.pending)
        })
    }

    var body: some View {
        QueueScreen(queue: queue) { pair in
            PairRows(pair: pair)
        } answers: { pair in
            TwoAnswers(no: "Different people", yes: "Same person") { same in queue.settle(api, notices) { try await api.decide(pair, same: same) } }
        }
        .navigationTitle("The same person?")
        .toolbar {
            ToolbarItem(placement: .topBarTrailing) {
                Menu("Not a person?", systemImage: "ellipsis.circle") {
                    if let pair = queue.current {
                        kinds("A", pair.a)
                        kinds("B", pair.b)
                    }
                }
                .disabled(queue.current == nil || queue.isSaving)
            }
        }
        .accessibilityIdentifier("pairs")
    }

    /// A company, a robot or a service is not asked about again.
    private func kinds(_ letter: String, _ side: Side) -> some View {
        Section {
            Button("It is a company", systemImage: "building.2") { leave(side, as: .company) }
            Button("It is a robot or a service", systemImage: "gearshape") { leave(side, as: .notPerson) }
        } header: {
            Text(verbatim: "\(letter): \(Words.name(side.name))")
        }
    }

    private func leave(_ side: Side, as kind: API.Action) {
        Task {
            do {
                let isTheirs: (Pair) -> Bool = { $0.a.uid == side.uid || $0.b.uid == side.uid }
                try await queue.answer(also: isTheirs) {
                    let before = try await api.act(kind, on: [side.uid]).undo
                    let back: Queue<Pair>.Undo = { [api] in try await api.undo(before) }
                    return before.isEmpty ? nil : back
                }
                notices.say(String(localized: "Saved"))
            } catch {
                notices.complain(error)
            }
        }
    }
}

/// Both people of a pair, and why they may be one.
struct PairRows: View {
    let pair: Pair

    var body: some View {
        Section {
            SideRows(side: pair.a)
        } header: {
            Text("Person A")
        }
        Section {
            SideRows(side: pair.b)
        } header: {
            Text("Person B")
        }
        Section {
            LabeledContent("Chance of being the same") { Text(verbatim: Words.chance(pair.chance)) }
            FactRows(facts: pair.facts ?? [])
        } header: {
            Text("Why they may be one")
        }
    }
}

/// The pairs the computer is almost certain about: each starts with its answer, and the owner changes
/// the few that are wrong.
struct LikelyView: View {
    @State private var store: LikelyStore
    private let api: API
    @State private var opened: Pair?
    @Environment(Notices.self) private var notices

    init(api: API) {
        self.api = api
        _store = State(initialValue: LikelyStore(api: api))
    }

    var body: some View {
        Loaded(loader: store.page, retry: { await store.load() }) { page in
            if page.items.isEmpty {
                ContentUnavailableView("Nothing is waiting", systemImage: "checkmark.circle",
                                       description: Text("New questions come when your computer finds them."))
            } else {
                list(page)
            }
        }
        .navigationTitle("Almost certain")
        .navigationBarTitleDisplayMode(.inline)
        .toolbar {
            ToolbarItem(placement: .topBarTrailing) {
                Button("Undo", systemImage: "arrow.uturn.backward") { act { try await store.undo() } }.disabled(!store.canUndo)
            }
        }
        .sheet(item: $opened) { pair in
            NavigationStack {
                List { PairRows(pair: pair) }
                    .onPaper()
                    .routes(api)
                    .toolbar { ToolbarItem(placement: .confirmationAction) { DoneButton() } }
            }
        }
        .task { if store.page.value == nil { await store.load() } }
        .accessibilityIdentifier("likely")
    }

    private func list(_ page: LikelyPage) -> some View {
        @Bindable var store = store
        return List {
            if let failure = store.page.failure { StaleRow(failure: failure) { await store.load() } }
            Section {
                ForEach(page.items) { pair in
                    VStack(alignment: .leading, spacing: 8) {
                        Button { opened = pair } label: {
                            VStack(alignment: .leading, spacing: 4) {
                                name(pair.a)
                                name(pair.b)
                            }
                            .frame(maxWidth: .infinity, alignment: .leading)
                            .contentShape(.rect)
                        }
                        .buttonStyle(.plain)
                        .accessibilityHint("Opens what is known about the two.")
                        Picker("Answer", selection: $store.choices[pair.id]) {
                            Text("Same").tag(LikelyStore.Choice?.some(.same))
                            Text("Different").tag(LikelyStore.Choice?.some(.different))
                            Text("Skip").tag(LikelyStore.Choice?.some(.skip))
                        }
                        .pickerStyle(.segmented)
                    }
                    .padding(.vertical, 4)
                }
            } header: {
                Text("\(page.items.count) of \(page.total)")
            } footer: {
                Text("Each starts with the computer's answer. Change the wrong ones and save.")
            }
        }
        .onPaper()
        .disabled(store.isSaving)
        .safeAreaInset(edge: .bottom) {
            Button { act { if try await store.save() > 0 { notices.say(String(localized: "Saved")) } } } label: {
                Text("Save: \(store.count(.same)) same, \(store.count(.different)) different").frame(maxWidth: .infinity)
            }
            .prominent()
            .controlSize(.large)
            .disabled(store.isSaving || store.count(.same) + store.count(.different) == 0)
            .padding(.horizontal)
            .padding(.vertical, 8)
            .background(.bar)
        }
    }

    private func name(_ side: Side) -> some View {
        HStack(alignment: .firstTextBaseline, spacing: 8) {
            Text(verbatim: Words.name(side.name)).font(.headline).bookish()
            Text(verbatim: ([Words.years(side.first, side.last)].compactMap { $0 } + side.origins.map(Words.source).prefix(2)).joined(separator: " · "))
                .font(.footnote)
                .foregroundStyle(.secondary)
                .lineLimit(1)
        }
    }

    private func act(_ work: @escaping @MainActor () async throws -> Void) {
        Task { do { try await work() } catch { notices.complain(error) } }
    }
}

struct DoneButton: View {
    @Environment(\.dismiss) private var dismiss
    var body: some View { Button("Done") { dismiss() } }
}
