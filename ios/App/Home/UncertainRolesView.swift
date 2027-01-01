import SaudadeCore
import SwiftUI

/// People the computer is in doubt about: one tap confirms its guess, another picks the right role.
struct UncertainRolesView: View {
    let api: API
    @State private var people = Loader<UncertainRoles>()
    @Environment(Notices.self) private var notices

    var body: some View {
        Loaded(loader: people, retry: load) { found in
            if found.items.isEmpty {
                ContentUnavailableView("Nothing is waiting", systemImage: "checkmark.circle",
                                       description: Text("There is no role in doubt."))
            } else {
                List {
                    if let failure = people.failure { StaleRow(failure: failure, retry: load) }
                    Section {
                        ForEach(found.items) { row($0) }
                    } footer: {
                        Text("Your answer also teaches the computer about the others.")
                    }
                }
                .onPaper()
                .pullToRefresh { await load() }
            }
        }
        .navigationTitle("Uncertain roles")
        .task { if people.value == nil { await load() } }
        .accessibilityIdentifier("uncertain-roles")
    }

    private func row(_ person: UncertainRoles.Item) -> some View {
        let guess = person.uncertain.first.flatMap(RoleCode.init(rawValue:))
        return NavigationLink(value: Route.person(uid: person.uid, name: person.name)) {
            FaceRow {
                Avatar(uid: person.uid, name: person.name, band: .none, hasPhoto: person.hasPhoto)
            } content: {
                VStack(alignment: .leading, spacing: 3) {
                    Text(verbatim: Words.name(person.name)).font(.headline).bookish()
                    if let last = Day(person.last) {
                        Text("last contact \(last.ago())").font(.subheadline).foregroundStyle(.secondary)
                    }
                }
                Spacer(minLength: 4)
                Menu {
                    if let guess {
                        Section { Button("Yes, \(guess.label)", systemImage: "checkmark") { answer(person, guess) } }
                    }
                    ForEach(RoleCode.allCases.filter { $0 != guess }) { role in
                        Button { answer(person, role) } label: { Text(verbatim: role.title) }
                    }
                    Section { Button("None of these roles") { answer(person, nil) } }
                } label: {
                    HStack(spacing: 4) {
                        if let guess { Text(verbatim: "\(guess.title)?") } else { Text("Choose") }
                        Image(systemName: "chevron.up.chevron.down").imageScale(.small)
                    }
                    .font(.subheadline.weight(.medium))
                }
                .buttonStyle(.bordered)
                .accessibilityLabel(Text("Role of \(person.name)"))
            }
        }
        .swipeActions(edge: .leading, allowsFullSwipe: true) {
            if let guess {
                Button("Yes, \(guess.label)", systemImage: "checkmark") { answer(person, guess) }.tint(.green)
            }
        }
    }

    private func answer(_ person: UncertainRoles.Item, _ role: RoleCode?) {
        Task {
            await notices.act(role.map { "\(person.name): \($0.label)" } ?? String(localized: "\(person.name): none of these roles")) {
                let result = try await api.act(role.map(API.Action.role) ?? .noRole, on: [person.uid])
                if let now = people.value { withAnimation { people.set(now.without(person.uid)) } }
                return result.undo
            } undo: { items in
                try await api.undo(items)
                await load()
            }
        }
    }

    private func load() async { await people.load { [api] in try await api.uncertainRoles() } }
}
