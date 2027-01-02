import SaudadeCore
import SwiftUI

/// Companies, shops and services: apart from the people, in no count, map or circle.
struct CompaniesView: View {
    let api: API
    @State private var store: SearchStore<CompaniesQuery>

    init(api: API) {
        self.api = api
        _store = State(initialValue: SearchStore(api: api, query: CompaniesQuery()))
    }

    var body: some View {
        @Bindable var store = store
        content
            .background(Color.paper)
            .navigationTitle("Companies")
            .searchable(text: $store.query.words, prompt: Text("Name, email, or domain"))
            .autocorrectionDisabled()
            .textInputAutocapitalization(.never)
            .toolbar {
                ToolbarItem(placement: .topBarTrailing) {
                    Menu("Sort", systemImage: "arrow.up.arrow.down") {
                        Picker("Sort by", selection: $store.query.sort) {
                            Text("Most messages").tag(CompaniesQuery.Sort.volume)
                            Text("Last contact").tag(CompaniesQuery.Sort.last)
                            Text("Name").tag(CompaniesQuery.Sort.name)
                        }
                    }
                }
            }
            // Coming back from a company that became a person, the list must not keep it.
            .task { await store.reload() }
            .accessibilityIdentifier("companies")
    }

    @ViewBuilder private var content: some View {
        if store.total == nil, let failure = store.failure {
            TroubleView(failure: failure) { await store.reload() }
        } else if store.total == nil {
            ProgressView().controlSize(.large).frame(maxWidth: .infinity, maxHeight: .infinity)
        } else if store.rows.isEmpty, !store.isLoading, store.failure == nil {
            if store.query.words.isEmpty {
                ContentUnavailableView("No companies here", systemImage: "building.2",
                                       description: Text("Your computer sets them apart from the people when it updates."))
            } else {
                ContentUnavailableView.search(text: store.query.words)
            }
        } else {
            list
        }
    }

    private var list: some View {
        List {
            if let failure = store.failure { StaleRow(failure: failure) { await store.reload() } }
            Section {
                ForEach(store.rows) { company in
                    row(company).onAppear { if company.uid == store.rows.last?.uid { store.loadMore() } }
                }
            } header: {
                Text("\(store.total ?? 0) companies and services")
            } footer: {
                if store.isLoadingMore { ProgressView().frame(maxWidth: .infinity) }
            }
        }
        .scrollDismissesKeyboard(.immediately)
        .onPaper()
        .pullToRefresh { await store.reload() }
    }

    private func row(_ company: Company) -> some View {
        NavigationLink(value: Route.company(uid: company.uid, name: company.name)) {
            VStack(alignment: .leading, spacing: 2) {
                HStack(alignment: .firstTextBaseline, spacing: 6) {
                    Text(verbatim: Words.name(company.name)).font(.headline)
                    if company.keptOut { Image(systemName: "nosign").font(.footnote).foregroundStyle(.red).accessibilityLabel("do not contact") }
                }
                if !company.domains.isEmpty { Text(verbatim: company.domains.joined(separator: ", ")).font(.subheadline).foregroundStyle(.secondary) }
                Text(verbatim: details(company)).font(.subheadline).foregroundStyle(.secondary)
            }
        }
        .accessibilityIdentifier("company-row")
    }

    /// "1,204 messages · 3 of your people there · 9 Mar".
    private func details(_ company: Company) -> String {
        var parts: [String] = []
        if company.received + company.sent > 0 { parts.append(String(localized: "\(company.received + company.sent) messages")) }
        if company.people > 0 { parts.append(String(localized: "\(company.people) of your people there")) }
        if let last = Day(company.last) { parts.append(last.brief()) }
        return parts.isEmpty ? String(localized: "no messages") : parts.joined(separator: " · ")
    }
}
