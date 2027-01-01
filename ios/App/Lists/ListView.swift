import SaudadeCore
import SwiftUI
import UniformTypeIdentifiers

/// One of the owner's lists: who is in it, and who may be.
struct ListView: View {
    private enum Sheet: String, Identifiable { case add, edit, emails; var id: String { rawValue } }

    private let api: API
    private let name: String
    @State private var store: ListStore
    @State private var suggested = Loader<ListSuggestions>()
    @State private var sheet: Sheet?
    @State private var leaving: OwnerList?
    @Environment(Notices.self) private var notices
    @Environment(\.dismiss) private var dismiss

    init(id: Int, name: String, api: API) {
        self.api = api
        self.name = name
        _store = State(initialValue: ListStore(api: api, id: id))
    }

    var body: some View {
        Loaded(loader: store.page, retry: load) { page in
            List {
                if let failure = store.page.failure { StaleRow(failure: failure, retry: load) }
                waiting(page.list)
                people(page)
            }
            .onPaper()
            .pullToRefresh(load)
        }
        .navigationTitle(Text(verbatim: store.page.value?.list.name ?? name))
        .toolbar { toolbar }
        .sheet(item: $sheet) { sheet in
            if let page = store.page.value { content(of: sheet, page) }
        }
        .deleting($leaving) { list in
            try await api.deleteList(list.id)
            dismiss()
        }
        .task { await load() }
        .accessibilityIdentifier("list")
    }

    // MARK: Who may be in it

    private func waiting(_ list: OwnerList) -> some View {
        Section {
            if let total = suggested.value?.total, total > 0 {
                NavigationLink(value: Route.listSuggestions(list.id)) {
                    LabeledContent { Text(total, format: .number).monospacedDigit() } label: { Label("Who may belong", systemImage: "person.crop.circle.badge.questionmark") }
                }
                .accessibilityIdentifier("suggestions")
            } else if suggested.value != nil {
                Text("Nobody to suggest now. Other words may find more people.").foregroundStyle(.secondary)
            } else if suggested.isLoading {
                HStack(spacing: 12) {
                    ProgressView()
                    Text("Looking for who may belong…").foregroundStyle(.secondary)
                }
            }
            if list.unmatched + list.aside > 0 {
                NavigationLink(value: Route.listAddresses(list.id)) {
                    LabeledContent { Text(list.unmatched, format: .number).monospacedDigit() } label: { Label("Emails of nobody here", systemImage: "at") }
                }
                .accessibilityIdentifier("addresses")
            }
        }
    }

    // MARK: Who is in it

    private func people(_ page: ListPage) -> some View {
        Section {
            if page.people.isEmpty { Text("Nobody yet: answer the suggestions or add somebody by name.").foregroundStyle(.secondary) }
            ForEach(page.people) { person in
                PersonLine(person: person)
                    .swipeActions { Button("Take out", systemImage: "minus.circle") { remove(person) }.tint(.red) }
                    .contextMenu { Button("Take out of the list", systemImage: "minus.circle") { remove(person) } }
            }
        } header: {
            Text("\(page.list.count) people")
        }
    }

    private func remove(_ person: PersonRow) { change(person, member: false, String(localized: "\(person.name) is not in the list")) }

    private func change(_ person: PersonRow, member: Bool, _ done: String) {
        Task { await set(person, member: member, done) }
    }

    private func set(_ person: PersonRow, member: Bool, _ done: String) async {
        do {
            let change = try await store.set(person.uid, member: member)
            notices.say(done) {
                do { try await store.takeBack(change) } catch { notices.complain(error) }
            }
        } catch {
            notices.complain(error)
        }
    }

    // MARK: Changing the list

    private var toolbar: some ToolbarContent {
        ToolbarItemGroup(placement: .topBarTrailing) {
            Button("Add somebody", systemImage: "person.badge.plus") { sheet = .add }.accessibilityIdentifier("add")
            Menu("More actions", systemImage: "ellipsis.circle") {
                Button("Name and words", systemImage: "pencil") { sheet = .edit }
                Button("Add by email", systemImage: "at") { sheet = .emails }
                Section { Button("Delete the list", systemImage: "trash", role: .destructive) { leaving = store.page.value?.list } }
            }
            .disabled(store.page.value == nil)
        }
    }

    @ViewBuilder private func content(of sheet: Sheet, _ page: ListPage) -> some View {
        switch sheet {
        case .add:
            PeoplePicker("Add somebody", api: api, picked: Set(page.people.map(\.uid))) { person in
                await set(person, member: true, String(localized: "\(person.name) is in the list"))
            }
        case .edit:
            ListForm(title: "Name and words", name: page.list.name, words: page.list.words.joined(separator: ", ")) { name, words in
                _ = try await api.changeList(page.list.id, name: name, words: words)
                await load()
            }
        case .emails:
            EmailsSheet(api: api, list: page.list) { await load() }
        }
    }

    private func load() async {
        async let people: Void = store.load()
        async let more: Void = suggested.load { [api, id = store.id] in try await api.suggestions(id) }
        _ = await (people, more)
    }
}

/// Brings people into a list by their email addresses, from any text that has them.
private struct EmailsSheet: View {
    let api: API
    let list: OwnerList
    let changed: @MainActor () async -> Void

    @State private var text = ""
    @State private var replaces = false
    @State private var isOpening = false
    @State private var isSaving = false
    @State private var failure: Failure?
    @State private var result: ImportedAddresses?
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        NavigationStack {
            Form {
                if let failure {
                    Section { Label(Trouble(failure).title, systemImage: Trouble(failure).symbol) } footer: { Text(verbatim: Trouble(failure).detail) }
                }
                if let result {
                    Section {
                        LabeledContent("Emails read") { Text(result.read, format: .number) }
                        LabeledContent("People found") { Text(result.people, format: .number) }
                        LabeledContent("Of nobody here") { Text(result.unmatched, format: .number) }
                    } footer: {
                        if result.unmatched > 0 { Text("The ones of nobody here wait in the list, for you to say whose they are.") }
                    }
                }
                Section {
                    TextField("Emails, in any text", text: $text, axis: .vertical)
                        .lineLimit(5...12)
                        .keyboardType(.emailAddress)
                        .textInputAutocapitalization(.never)
                        .autocorrectionDisabled()
                    Button("Choose a file", systemImage: "doc") { isOpening = true }
                    if list.addresses > 0 { Toggle("Replace the \(list.addresses) already here", isOn: $replaces) }
                } footer: {
                    Text("Paste them, or choose a .csv or .txt file, like the subscribers of a newsletter. Who has one of them goes into the list.")
                }
            }
            .onPaper()
            .disabled(isSaving)
            .navigationTitle("Add by email")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) { Button("Close") { dismiss() } }
                ToolbarItem(placement: .confirmationAction) {
                    if isSaving { ProgressView() } else { Button("Add", action: save).disabled(text.isEmpty) }
                }
            }
            .fileImporter(isPresented: $isOpening, allowedContentTypes: [.commaSeparatedText, .plainText]) { open($0) }
        }
    }

    private func open(_ picked: Result<URL, any Error>) {
        guard case .success(let file) = picked else { return }
        let isOurs = file.startAccessingSecurityScopedResource()
        defer { if isOurs { file.stopAccessingSecurityScopedResource() } }
        guard let data = try? Data(contentsOf: file) else { return failure = .unreadable }
        text = String(data: data, encoding: .utf8) ?? String(data: data, encoding: .isoLatin1) ?? ""
    }

    private func save() {
        isSaving = true
        (failure, result) = (nil, nil)
        Task {
            do {
                result = try await api.importAddresses(text, into: list.id, replacing: replaces)
                text = ""
                await changed()
            } catch {
                failure = Failure(error)
            }
            isSaving = false
        }
    }
}
