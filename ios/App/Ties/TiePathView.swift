import SaudadeCore
import SwiftUI

/// How two people are tied: straight, or through others.
struct TiePathView: View {
    let api: API
    @State private var one: PersonLink?
    @State private var other: PersonLink?
    @State private var path = Loader<TiePath>()
    @State private var choosing: End?

    private enum End: String, Identifiable { case one, other; var id: String { rawValue } }

    init(api: API, from one: PersonLink?) {
        self.api = api
        _one = State(initialValue: one)
    }

    var body: some View {
        List {
            Section {
                end("The first person", one, .one)
                end("The second person", other, .other)
            }
            if let one, let other { result(one, other) }
        }
        .onPaper()
        .navigationTitle("How are they tied?")
        .navigationBarTitleDisplayMode(.inline)
        .sheet(item: $choosing) { end in
            PeoplePicker("Choose somebody", api: api, picked: Set([one, other].compactMap { $0?.uid }), closesAfterOne: true) { person in
                let link = PersonLink(uid: person.uid, name: person.name)
                if end == .one { one = link } else { other = link }
            }
        }
        .task(id: [one?.uid, other?.uid]) { await load() }
        .accessibilityIdentifier("tie-path")
    }

    private func end(_ title: LocalizedStringKey, _ person: PersonLink?, _ which: End) -> some View {
        Button { choosing = which } label: {
            LabeledContent {
                if let person { Text(verbatim: Words.name(person.name)) } else { Text("Choose") }
            } label: {
                Text(title)
            }
        }
        .accessibilityIdentifier(which.rawValue)
    }

    @ViewBuilder private func result(_ one: PersonLink, _ other: PersonLink) -> some View {
        if let found = path.value {
            if !found.isBuilt {
                Text("The ties were not worked out yet.").foregroundStyle(.secondary)
            } else if let direct = found.direct {
                Section("Tied directly") {
                    Text(verbatim: Words.strength(direct).capitalizedFirst).font(.headline)
                    Text(verbatim: Words.shared(direct)).foregroundStyle(.secondary)
                }
            } else if found.isFound {
                Section("Tied through others") {
                    ForEach(Array(found.chain.enumerated()), id: \.offset) { place, step in
                        NavigationLink(value: Route.person(uid: step.uid, name: step.name)) {
                            VStack(alignment: .leading, spacing: 2) {
                                Text(verbatim: Words.name(step.name)).font(.headline).bookish()
                                if place < found.links.count {
                                    Label { Text(verbatim: Words.shared(found.links[place])) } icon: { Image(systemName: "arrow.down") }
                                        .font(.subheadline)
                                        .foregroundStyle(.secondary)
                                }
                            }
                        }
                    }
                }
            } else {
                Text("Your archive shows no way between \(Words.name(one.name)) and \(Words.name(other.name)).").foregroundStyle(.secondary)
            }
        } else if let failure = path.failure {
            StaleRow(failure: failure, retry: load)
        } else {
            ProgressView().frame(maxWidth: .infinity)
        }
    }

    private func load() async {
        path = Loader()
        guard let one, let other else { return }
        await path.load { [api] in try await api.tie(one.uid, other.uid) }
    }
}
