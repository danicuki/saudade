import SaudadeCore
import SwiftUI

/// The filters of the list. Nothing changes behind until the person says so.
struct FilterSheet: View {
    let api: API
    @State var query: PeopleQuery
    let start: PeopleQuery
    let apply: (PeopleQuery) -> Void

    @State private var meta = Loader<Meta>()
    @State private var places = Loader<PlaceFilters>()
    @State private var lists = Loader<[OwnerList]>()
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        NavigationStack {
            Form {
                if let failure = meta.failure ?? places.failure ?? lists.failure {
                    Section { StaleRow(failure: failure, retry: load) }
                }
                Section {
                    Picker("Closeness", selection: $query.circle) {
                        Text("Any").tag("")
                        Text("With closeness").tag("ranking")
                        ForEach(Band.allCases) { Text(verbatim: $0.title).tag($0.rawValue) }
                    }
                    Picker("Role", selection: $query.role) {
                        Text("Any").tag("")
                        ForEach(RoleCode.allCases) { Text(verbatim: $0.title).tag($0.rawValue) }
                    }
                    Picker("Show only", selection: $query.view) {
                        Text("Everybody").tag("")
                        Text("Cooled off").tag("esfriaram")
                        Text("No role").tag("sem_papel")
                        Text("No working email").tag("sem_email_ok")
                        Text("Possible duplicates").tag("duplicatas")
                    }
                    if let lists = lists.value, !lists.isEmpty {
                        Picker("List", selection: $query.list) {
                            Text("Any").tag(Int?.none)
                            ForEach(lists) { Text(verbatim: $0.name).tag(Int?.some($0.id)) }
                        }
                    }
                }
                Section {
                    if let countries = places.value?.countries, !countries.isEmpty {
                        Picker("Country", selection: $query.country) {
                            Text("Any").tag("")
                            ForEach(countries) { Text(verbatim: "\($0.name) (\($0.count.formatted()))").tag($0.code) }
                        }
                        .pickerStyle(.navigationLink)
                    }
                    if let languages = meta.value?.languages, languages.count > 1 {
                        Picker("Language", selection: $query.language) {
                            Text("Any").tag("")
                            ForEach(languages, id: \.self) { Text(verbatim: Words.language($0)).tag($0) }
                        }
                    }
                    if meta.value?.asksGender == true {
                        Picker("Gender", selection: $query.gender) {
                            Text("Any").tag("")
                            Text("Women").tag("f")
                            Text("Men").tag("m")
                            Text("Not identified").tag("none")
                        }
                    }
                }
                Section {
                    if let channels = meta.value?.channels, !channels.isEmpty {
                        Picker("Conversation in", selection: $query.channel) {
                            Text("Any channel").tag("")
                            ForEach(channels, id: \.self) { Text(verbatim: Words.channel($0)).tag($0) }
                        }
                        .pickerStyle(.navigationLink)
                    }
                    Toggle("Include people you never talked with", isOn: $query.everyone)
                }
                if query.filterCount > 0, query != cleared {
                    Section { Button("Clear the filters", role: .destructive) { query = cleared } }
                }
            }
            .onPaper()
            .navigationTitle("Filters")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) { Button("Cancel") { dismiss() } }
                ToolbarItem(placement: .confirmationAction) {
                    Button("Show") {
                        apply(query)
                        dismiss()
                    }
                    .accessibilityIdentifier("show")
                }
            }
        }
        .presentationDetents([.medium, .large])
        .task { await load() }
    }

    private var cleared: PeopleQuery {
        var out = start
        out.words = query.words
        out.sort = query.sort
        return out
    }

    private func load() async {
        async let offers: Void = meta.load { [api] in try await api.meta() }
        async let countries: Void = places.load { [api] in try await api.places() }
        async let named: Void = lists.load { [api] in try await api.lists() }
        _ = await (offers, countries, named)
    }
}
