import SaudadeCore
import SwiftUI

/// How two people close to the owner relate to each other, where the computer is in doubt. What
/// follows by logic from earlier answers comes first.
struct RelationsView: View {
    let api: API
    @State private var queue: Queue<RelationQuestion>
    @State private var found = Loader<Deductions>()
    @State private var isDeducing = false
    @State private var showsConflicts = false
    @Environment(Notices.self) private var notices

    init(api: API) {
        self.api = api
        _queue = State(initialValue: Queue {
            async let asked = api.relationQuestions()
            async let deduced = api.deductions()
            let (questions, logic) = try await (asked, deduced)
            let first = Set(logic.items.map(\.id))
            return (logic.items + questions.items.filter { !first.contains($0.id) }, logic.total + questions.total)
        })
    }

    var body: some View {
        QueueScreen(queue: queue) { question in
            Section {
                side(question.a)
                side(question.b)
            } header: {
                Text(question.isDeduced ? "Deduced by logic" : "How are they related?")
            } footer: {
                if let reason = question.reason, !reason.isEmpty { Text(verbatim: reason.capitalizedFirst) }
            }
            Section {
                ForEach(question.answers) { word in
                    Button { save(question, word.code) } label: {
                        HStack {
                            Text(verbatim: word.label.capitalizedFirst)
                            Spacer()
                            if word.code == question.relation, let chance = question.chance {
                                Text("Chance: \(Words.chance(chance))").font(.subheadline).foregroundStyle(.secondary)
                            }
                        }
                    }
                    .disabled(queue.isSaving)
                    .accessibilityIdentifier("relation-word")
                }
            } header: {
                Text("To \(Words.name(question.a.name)), \(Words.name(question.b.name)) is")
            }
        } answers: { question in
            HStack(spacing: 12) {
                Button { save(question, "nenhuma") } label: { Text("No relation").frame(maxWidth: .infinity) }
                    .buttonStyle(.bordered)
                    .accessibilityIdentifier("no")
                RelationMenu(choices: found.value?.choices ?? []) { save(question, $0) } label: {
                    Text("Another word").frame(maxWidth: .infinity)
                }
                .buttonStyle(.bordered)
            }
        }
        .navigationTitle("How are they related?")
        .toolbar {
            ToolbarItemGroup(placement: .secondaryAction) {
                Button("Deduce kinship", systemImage: "sparkles") { deduce() }.disabled(isDeducing)
                if let conflicts = found.value?.conflicts, !conflicts.isEmpty {
                    Button("Answers that do not fit: \(conflicts.count)", systemImage: "exclamationmark.triangle") { showsConflicts = true }
                }
            }
        }
        .sheet(isPresented: $showsConflicts) { RelationConflicts(api: api, found: found) }
        .task { await found.load { [api] in try await api.deductions() } }
        .accessibilityIdentifier("relations")
    }

    private func side(_ side: RelationQuestion.Side) -> some View {
        NavigationLink(value: Route.person(uid: side.uid, name: side.name)) {
            FaceRow {
                Avatar(uid: side.uid, name: side.name, band: .none, hasPhoto: side.hasPhoto)
            } content: {
                VStack(alignment: .leading, spacing: 2) {
                    Text(verbatim: Words.name(side.name)).font(.headline).bookish()
                    if let today = side.today { Text("\(Int(today.rounded())) of 100 today").font(.subheadline).foregroundStyle(.secondary) }
                }
            }
        }
    }

    private func save(_ question: RelationQuestion, _ code: String) {
        Task {
            do {
                try await queue.answer { [api] in
                    try await api.setRelation(question, code)
                    let back: Queue<RelationQuestion>.Undo = { try await api.setRelation(question, nil) }
                    return back
                }
            } catch {
                notices.complain(error)
            }
        }
    }

    private func deduce() {
        isDeducing = true
        Task {
            defer { isDeducing = false }
            do {
                let logic = try await api.deduceRelations()
                await found.load { logic }
                notices.say(logic.total == 0 ? String(localized: "Nothing new follows from your answers")
                                             : String(localized: "\(logic.total) kinships follow from your answers"))
                await queue.load()
            } catch {
                notices.complain(error)
            }
        }
    }
}

/// Every word for a relation, by group.
struct RelationMenu<Name: View>: View {
    let choices: [RelationQuestions.Group]
    let pick: @MainActor (String) -> Void
    @ViewBuilder let label: Name

    var body: some View {
        Menu {
            ForEach(choices.filter { $0.code != "nenhuma" }) { group in
                Section {
                    ForEach(group.items) { choice in
                        Button { pick(choice.word.code) } label: {
                            Text(verbatim: choice.word.label.capitalizedFirst)
                            if let hint = choice.hint { Text(verbatim: hint) }
                        }
                    }
                } header: {
                    Text(verbatim: group.title)
                }
            }
        } label: {
            label
        }
        .disabled(choices.isEmpty)
    }
}

/// What the owner said that does not fit the rest, to change or take back.
private struct RelationConflicts: View {
    let api: API
    let found: Loader<Deductions>
    @State private var isSaving = false
    @Environment(Notices.self) private var notices

    var body: some View {
        NavigationStack {
            List {
                ForEach(found.value?.conflicts ?? []) { item in
                    Section {
                        LabeledContent { Text(verbatim: (item.label ?? "").capitalizedFirst) } label: {
                            Text("To \(Words.name(item.a.name)), \(Words.name(item.b.name)) is")
                        }
                        RelationMenu(choices: found.value?.choices ?? []) { save(item, $0) } label: { Text("Another word") }
                        Button("Take your answer back", role: .destructive) { save(item, nil) }
                    } footer: {
                        if let conflict = item.conflict { Text(verbatim: conflict.capitalizedFirst) }
                    }
                }
                if found.value?.conflicts.isEmpty == true { Text("Every answer fits the others.").foregroundStyle(.secondary) }
            }
            .disabled(isSaving)
            .onPaper()
            .navigationTitle("Answers that do not fit")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar { ToolbarItem(placement: .confirmationAction) { DoneButton() } }
        }
        .presentationDetents([.medium, .large])
    }

    private func save(_ item: RelationQuestion, _ code: String?) {
        isSaving = true
        Task {
            defer { isSaving = false }
            do {
                try await api.setRelation(item, code)
                await found.load { [api] in try await api.deductions() }
            } catch {
                notices.complain(error)
            }
        }
    }
}
