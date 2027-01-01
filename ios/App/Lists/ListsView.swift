import SaudadeCore
import SwiftUI

/// The groups the owner gathers.
struct ListsView: View {
    let api: API
    @State private var lists = Loader<[OwnerList]>()
    @State private var isAdding = false
    @State private var leaving: OwnerList?
    @Environment(Notices.self) private var notices

    var body: some View {
        Loaded(loader: lists, retry: load) { found in
            if found.isEmpty { empty } else { list(found) }
        }
        .navigationTitle("Your lists")
        .toolbar {
            ToolbarItem(placement: .topBarTrailing) {
                Button("New list", systemImage: "plus") { isAdding = true }.accessibilityIdentifier("new-list")
            }
        }
        .sheet(isPresented: $isAdding) {
            ListForm(title: "New list") { name, words in
                _ = try await api.createList(name, words: words)
                await load()
            }
        }
        .deleting($leaving) { list in
            try await api.deleteList(list.id)
            await load()
        }
        .task { await load() }
        .accessibilityIdentifier("lists")
    }

    private var empty: some View {
        ContentUnavailableView {
            Label("No list yet", systemImage: "list.bullet.rectangle")
        } description: {
            Text("Gather people yourself: a class, a trip, a team. Your computer suggests who may belong.")
        } actions: {
            Button("New list") { isAdding = true }.prominent()
        }
    }

    private func list(_ found: [OwnerList]) -> some View {
        List {
            if let failure = lists.failure { StaleRow(failure: failure, retry: load) }
            ForEach(found) { list in
                NavigationLink(value: Route.list(id: list.id, name: list.name)) {
                    LabeledContent {
                        Text(list.count, format: .number).monospacedDigit()
                    } label: {
                        Text(verbatim: list.name)
                        if !list.words.isEmpty { Text(verbatim: list.words.formatted(.list(type: .and))) }
                    }
                }
                .accessibilityIdentifier("list-row")
                .swipeActions { Button("Delete", systemImage: "trash") { leaving = list }.tint(.red) }
            }
        }
        .onPaper()
        .pullToRefresh(load)
    }

    private func load() async { await lists.load { [api] in try await api.lists() } }
}

extension View {
    /// Asks before a list goes away.
    func deleting(_ list: Binding<OwnerList?>, _ work: @escaping @MainActor (OwnerList) async throws -> Void) -> some View {
        modifier(DeletesList(list: list, work: work))
    }
}

private struct DeletesList: ViewModifier {
    @Binding var list: OwnerList?
    let work: @MainActor (OwnerList) async throws -> Void
    @Environment(Notices.self) private var notices

    func body(content: Content) -> some View {
        content.confirmationDialog("Delete the list “\(list?.name ?? "")”?", isPresented: $list.isPresent, titleVisibility: .visible, presenting: list) { list in
            Button("Delete", role: .destructive) {
                Task {
                    do {
                        try await work(list)
                        notices.say(String(localized: "List deleted"))
                    } catch {
                        notices.complain(error)
                    }
                }
            }
        } message: { _ in
            Text("The people stay in the map: only the list goes away.")
        }
    }
}

/// The name of a list and the words that help to find who belongs.
struct ListForm: View {
    let title: LocalizedStringKey
    @State var name = ""
    @State var words = ""
    let save: @MainActor (_ name: String, _ words: String) async throws -> Void

    @State private var isSaving = false
    @State private var failure: Failure?
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        NavigationStack {
            Form {
                if let failure {
                    Section { Label(Trouble(failure).title, systemImage: Trouble(failure).symbol) } footer: { Text(verbatim: Trouble(failure).detail) }
                }
                Section {
                    TextField("Name of the list", text: $name).accessibilityIdentifier("list-name")
                }
                Section {
                    TextField("Words, with commas between them", text: $words, axis: .vertical).textInputAutocapitalization(.never)
                } header: {
                    Text("Words that help to find")
                } footer: {
                    Text("Your computer suggests who wrote one of these words with you, and who is in a circle with one in its name. Without words, it looks for the name of the list.")
                }
            }
            .onPaper()
            .disabled(isSaving)
            .navigationTitle(title)
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) { Button("Cancel") { dismiss() } }
                ToolbarItem(placement: .confirmationAction) {
                    if isSaving { ProgressView() } else { Button("Save", action: go).disabled(name.trimmingCharacters(in: .whitespaces).isEmpty) }
                }
            }
        }
        .presentationDetents([.medium, .large])
    }

    private func go() {
        isSaving = true
        failure = nil
        Task {
            do {
                try await save(name.trimmingCharacters(in: .whitespaces), words)
                dismiss()
            } catch {
                failure = Failure(error)
                isSaving = false
            }
        }
    }
}
