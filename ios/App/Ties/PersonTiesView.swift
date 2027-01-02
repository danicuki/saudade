import SaudadeCore
import SwiftUI

/// The people somebody is most tied to, with the owner in their place among them.
struct PersonTiesView: View {
    let uid: String
    let name: String
    let api: API
    @State private var ties = Loader<PersonTies>()

    var body: some View {
        Loaded(loader: ties, retry: load) { found in
            List {
                if let failure = ties.failure { StaleRow(failure: failure, retry: load) }
                if !found.isBuilt {
                    Text("The ties were not worked out yet.").foregroundStyle(.secondary)
                } else if found.ties.isEmpty {
                    Text("Your archive shows no tie with anybody else.").foregroundStyle(.secondary)
                } else {
                    Section {
                        ForEach(Array(found.ties.enumerated()), id: \.element.id) { place, item in
                            if place == found.owner?.above { you(found) }
                            row(item)
                        }
                        if let owner = found.owner, owner.above >= found.ties.count { you(found) }
                    } header: {
                        Text(summary(found))
                    } footer: {
                        Text("Your archive shows your own conversations, but only the places that two other people share. So the order says more than the numbers.")
                    }
                    Section {
                        NavigationLink(value: Route.tiePath(PersonLink(uid: uid, name: name))) {
                            Label("How are they tied to somebody else?", systemImage: "point.topleft.down.to.point.bottomright.curvepath")
                        }
                        .accessibilityIdentifier("tie-path-from")
                    }
                }
            }
            .onPaper()
            .pullToRefresh { await load() }
        }
        .navigationTitle(Text(verbatim: Words.name(name)))
        .navigationBarTitleDisplayMode(.inline)
        .task { await load() }
        .accessibilityIdentifier("person-ties")
    }

    private func summary(_ found: PersonTies) -> String {
        let above = found.owner?.above ?? 0
        return above == 0 ? String(localized: "You are their strongest tie") : String(localized: "More tied to \(above) people than to you")
    }

    private func you(_ found: PersonTies) -> some View {
        HStack {
            Label("You", systemImage: "person.crop.circle.fill").font(.headline)
            Spacer()
            if let today = found.today { Text("\(Int(today.rounded())) of 100 today").font(.subheadline).foregroundStyle(.secondary) }
        }
        .listRowBackground(Color.accentColor.opacity(0.12))
        .accessibilityElement(children: .combine)
        .accessibilityIdentifier("ties-you")
    }

    private func row(_ item: PersonTies.Item) -> some View {
        NavigationLink(value: Route.personTies(uid: item.uid, name: item.name)) {
            VStack(alignment: .leading, spacing: 2) {
                Text(verbatim: Words.name(item.name)).font(.headline).bookish()
                Text(verbatim: Words.strength(item.tie).capitalizedFirst).font(.subheadline)
                Text(verbatim: Words.shared(item.tie)).font(.subheadline).foregroundStyle(.secondary)
            }
        }
        .contextMenu {
            NavigationLink(value: Route.person(uid: item.uid, name: item.name)) { Label("Open their page", systemImage: "person") }
        }
    }

    private func load() async { await ties.load { [api, uid] in try await api.ties(of: uid) } }
}
