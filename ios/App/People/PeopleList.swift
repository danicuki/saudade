import SaudadeCore
import SwiftUI

struct PeopleTab: View {
    let api: API

    var body: some View {
        NavigationStack {
            PeopleList(api: api, query: PeopleQuery(), title: String(localized: "People"))
                .navigationBarTitleDisplayMode(.large)
                .routes(api)
        }
    }
}

/// The list of people with its search, filters and order. Also opened from Home, already filtered.
struct PeopleList: View {
    private let api: API
    private let title: String
    /// What the screen opened with: clearing the filters goes back to it.
    private let start: PeopleQuery
    @State private var store: PeopleStore
    @State private var isFiltering = false
    @State private var listing: PersonRow?
    @Environment(Notices.self) private var notices

    init(api: API, query: PeopleQuery, title: String) {
        self.api = api
        self.title = title
        start = query
        _store = State(initialValue: PeopleStore(api: api, query: query))
    }

    var body: some View {
        @Bindable var store = store
        content
            .background(Color.paper)
            .navigationTitle(Text(verbatim: title))
            .searchable(text: $store.query.words, prompt: Text("Name, email, or phone"))
            .autocorrectionDisabled()
            .textInputAutocapitalization(.never)
            .toolbar { toolbar($store.query.sort) }
            .sheet(isPresented: $isFiltering) {
                FilterSheet(api: api, query: store.query, start: start) { store.query = $0 }
            }
            .sheet(item: $listing) { person in
                ListSheet(api: api, title: Words.name(person.name), members: []) { list, _ in
                    await act(.list(list.id), person, String(localized: "\(person.name) is in “\(list.name)”"))
                }
            }
            .task { await store.loadIfNeeded() }
    }

    @ViewBuilder private var content: some View {
        if store.total == nil, let failure = store.failure {
            TroubleView(failure: failure) { await store.reload() }
        } else if store.total == nil {
            ProgressView().controlSize(.large).frame(maxWidth: .infinity, maxHeight: .infinity)
        } else if store.rows.isEmpty, !store.isLoading, store.failure == nil {
            nobody
        } else {
            list
        }
    }

    @ViewBuilder private var nobody: some View {
        let words = store.query.words.trimmingCharacters(in: .whitespaces)
        if store.query.filterCount > start.filterCount {
            ContentUnavailableView {
                Label("Nobody with these filters", systemImage: "line.3.horizontal.decrease.circle")
            } actions: {
                Button("Clear the filters") { clearFilters() }.prominent()
            }
        } else if !words.isEmpty {
            ContentUnavailableView.search(text: words)
        } else {
            ContentUnavailableView("Nobody here", systemImage: "person.2")
        }
    }

    private var list: some View {
        List {
            if let failure = store.failure { StaleRow(failure: failure) { await store.reload() } }
            Section {
                ForEach(store.rows) { person in
                    PersonLine(person: person)
                        .listRowBackground(Color.clear)
                        .swipeActions(edge: .trailing, allowsFullSwipe: false) { keepOut(person) }
                        .swipeActions(edge: .leading) {
                            Button("Add to a list", systemImage: "text.badge.plus") { listing = person }.tint(.indigo)
                        }
                        .contextMenu { menu(person) }
                        .onAppear { if person.uid == store.rows.last?.uid { store.loadMore() } }
                }
            } header: {
                HStack {
                    Text("\(store.total ?? 0) people")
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
        .accessibilityIdentifier("people")
    }

    private func toolbar(_ sort: Binding<PeopleQuery.Sort>) -> some ToolbarContent {
        ToolbarItemGroup(placement: .topBarTrailing) {
            Menu {
                Picker("Sort by", selection: sort) {
                    Text("Closeness").tag(PeopleQuery.Sort.closeness)
                    Text("Closeness today").tag(PeopleQuery.Sort.today)
                    Text("Closeness at its peak").tag(PeopleQuery.Sort.peak)
                    Text("Last contact").tag(PeopleQuery.Sort.last)
                    Text("Name").tag(PeopleQuery.Sort.name)
                }
            } label: {
                Label("Sort", systemImage: "arrow.up.arrow.down")
            }
            Button {
                isFiltering = true
            } label: {
                Label("Filters", systemImage: store.query.filterCount > 0
                    ? "line.3.horizontal.decrease.circle.fill" : "line.3.horizontal.decrease.circle")
            }
            .accessibilityValue(store.query.filterCount > 0 ? Text("\(store.query.filterCount) filters in use") : Text(verbatim: ""))
            .accessibilityIdentifier("filters")
        }
    }

    private func clearFilters() {
        var query = start
        query.words = store.query.words
        query.sort = store.query.sort
        store.query = query
    }

    // MARK: Actions on one person

    @ViewBuilder private func keepOut(_ person: PersonRow) -> some View {
        if person.keptOutByOwner {
            Button("Contact again", systemImage: "person.crop.circle.badge.checkmark") {
                Task { await act(.keepOut(false), person, String(localized: "\(person.name) can be suggested again")) }
            }
            .tint(.green)
        } else if !person.keptOut {
            Button("Do not contact", systemImage: "nosign") {
                Task { await act(.keepOut(true), person, String(localized: "\(person.name) will not be suggested any more")) }
            }
            .tint(.red)
        }
    }

    @ViewBuilder private func menu(_ person: PersonRow) -> some View {
        Menu("Who they are to you", systemImage: "person.text.rectangle") {
            ForEach(RoleCode.allCases) { role in
                Button {
                    Task { await act(.role(role), person, "\(person.name): \(role.label)") }
                } label: {
                    if person.roles.contains(where: { $0.tag == role.rawValue && !$0.isPast }) {
                        Label { Text(verbatim: role.title) } icon: { Image(systemName: "checkmark") }
                    } else {
                        Text(verbatim: role.title)
                    }
                }
            }
            Section {
                Button("None of these roles") {
                    Task { await act(.noRole, person, String(localized: "\(person.name): none of these roles")) }
                }
                Button("Back to the computer's guess") {
                    Task { await act(.forgetRoles, person, String(localized: "\(person.name): back to the guess")) }
                }
            }
        }
        Button("Add to a list", systemImage: "text.badge.plus") { listing = person }
        Section { keepOut(person) }
        Section {
            Button("It is a company", systemImage: "building.2") {
                Task { await act(.company, person, String(localized: "\(person.name) is now a company")) }
            }
            Button("It is not a person", systemImage: "gearshape.2") {
                Task { await act(.notPerson, person, String(localized: "\(person.name) left the list of people")) }
            }
        }
    }

    private func act(_ action: API.Action, _ person: PersonRow, _ done: String) async {
        await notices.act(done) { try await store.act(action, on: person.uid) } undo: { try await store.undo($0) }
    }
}

/// One person of the list.
struct PersonLine: View {
    let person: PersonRow
    @Environment(Session.self) private var session

    var body: some View {
        NavigationLink(value: Route.person(uid: person.uid, name: person.name)) {
            FaceRow {
                Avatar(uid: person.uid, name: person.name, band: person.band, hasPhoto: person.hasPhoto)
            } content: {
                VStack(alignment: .leading, spacing: 2) {
                    HStack(alignment: .firstTextBaseline, spacing: 6) {
                        Text(verbatim: Words.name(person.name)).font(.headline).bookish()
                        if person.keptOut {
                            Image(systemName: "nosign").font(.footnote).foregroundStyle(.red).accessibilityLabel("do not contact")
                        }
                    }
                    if !details.isEmpty { Text(verbatim: details).font(.subheadline).foregroundStyle(.secondary) }
                    if let other = person.duplicate?.other {
                        SmallNote("May be the same as \(other)", systemImage: "person.2").foregroundStyle(.tint)
                    }
                    Text(verbatim: times).font(.footnote).foregroundStyle(.secondary)
                }
            }
        }
        .accessibilityIdentifier("person-row")
    }

    /// "friend · Lisbon, Portugal": who they are, or what tells them apart from a namesake.
    private var details: String {
        let role = person.roles.first { $0.tag == person.mainRole } ?? person.roles.first
        var parts = [role.map(Words.role), person.place?.label].compactMap { $0 }.filter { !$0.isEmpty }
        if parts.isEmpty, !person.hint.isEmpty { parts = [person.hint] }
        return parts.joined(separator: " · ")
    }

    private var times: String {
        guard let last = Day(person.last) else { return person.band.title }
        return "\(person.band.title) · \(last.ago())"
    }
}
