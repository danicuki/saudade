import SaudadeCore
import SwiftUI

/// Finds somebody by name, email or phone. It stays open, so that several can be picked.
struct PeoplePicker: View {
    let title: LocalizedStringKey
    /// The ones already picked, shown with a mark.
    let picked: Set<String>
    let closesAfterOne: Bool
    let pick: @MainActor (PersonRow) async -> Void

    @State private var store: PeopleStore
    @State private var saving: String?
    @Environment(\.dismiss) private var dismiss

    init(_ title: LocalizedStringKey, api: API, words: String = "", picked: Set<String> = [], closesAfterOne: Bool = false,
         pick: @escaping @MainActor (PersonRow) async -> Void) {
        (self.title, self.picked, self.closesAfterOne, self.pick) = (title, picked, closesAfterOne, pick)
        var query = PeopleQuery()
        query.words = words
        _store = State(initialValue: PeopleStore(api: api, query: query))
    }

    var body: some View {
        @Bindable var store = store
        NavigationStack {
            content
                .background(Color.paper)
                .navigationTitle(title)
                .navigationBarTitleDisplayMode(.inline)
                .searchable(text: $store.query.words, placement: .navigationBarDrawer(displayMode: .always), prompt: Text("Name, email, or phone"))
                .autocorrectionDisabled()
                .textInputAutocapitalization(.never)
                .toolbar { ToolbarItem(placement: .confirmationAction) { DoneButton() } }
        }
        .task { await store.loadIfNeeded() }
        .accessibilityIdentifier("people-picker")
    }

    @ViewBuilder private var content: some View {
        if store.total == nil, let failure = store.failure {
            TroubleView(failure: failure) { await store.reload() }
        } else if store.rows.isEmpty, store.total != nil, !store.isLoading {
            ContentUnavailableView.search(text: store.query.words)
        } else {
            List {
                ForEach(store.rows) { person in
                    Button { choose(person) } label: {
                        SomeoneRow(person: Someone(person), details: [person.place?.label, person.hint].compactMap { $0 }.first { !$0.isEmpty }) {
                            if saving == person.uid {
                                ProgressView()
                            } else {
                                Image(systemName: picked.contains(person.uid) ? "checkmark.circle.fill" : "plus.circle").imageScale(.large).foregroundStyle(.tint)
                            }
                        }
                    }
                    .buttonStyle(.plain)
                    .disabled(picked.contains(person.uid) || saving != nil)
                    .accessibilityAddTraits(picked.contains(person.uid) ? .isSelected : [])
                    .accessibilityIdentifier("pick")
                    .onAppear { if person.uid == store.rows.last?.uid { store.loadMore() } }
                }
            }
            .listStyle(.plain)
            .scrollDismissesKeyboard(.immediately)
            .onPaper()
        }
    }

    private func choose(_ person: PersonRow) {
        saving = person.uid
        Task {
            await pick(person)
            saving = nil
            if closesAfterOne { dismiss() }
        }
    }
}

/// Somebody in a short list: the face, the name, a few words, and something at the end.
struct SomeoneRow<End: View>: View {
    let person: Someone
    var details: String?
    @ViewBuilder let end: End
    @Environment(\.bands) private var bands

    var body: some View {
        HStack(spacing: 8) {
            FaceRow {
                Avatar(uid: person.uid, name: person.name, band: bands.band(person), hasPhoto: person.hasPhoto)
            } content: {
                VStack(alignment: .leading, spacing: 2) {
                    HStack(alignment: .firstTextBaseline, spacing: 6) {
                        Text(verbatim: Words.name(person.name)).font(.headline).bookish()
                        if person.keptOut {
                            Image(systemName: "nosign").font(.footnote).foregroundStyle(.red).accessibilityLabel("do not contact")
                        }
                    }
                    if let details, !details.isEmpty { Text(verbatim: details).font(.subheadline).foregroundStyle(.secondary) }
                }
            }
            Spacer(minLength: 0)
            end
        }
        .contentShape(.rect)
        .accessibilityElement(children: .combine)
    }
}

extension SomeoneRow where End == EmptyView {
    init(person: Someone, details: String? = nil) { self.init(person: person, details: details) { EmptyView() } }
}

extension Words {
    /// "friend", from the code of the role that counts most.
    static func role(code: String?) -> String? { code.flatMap(RoleCode.init(rawValue:))?.label }

    /// "close to you: 42 of 100 today, 68 at its peak".
    static func closeness(today: Double?, peak: Double?) -> String? {
        let (now, top) = (Int((today ?? 0).rounded()), Int((peak ?? 0).rounded()))
        guard max(now, top) > 0 else { return nil }
        return top > now + 1 ? String(localized: "closeness \(now), \(top) at its peak") : String(localized: "closeness \(now)")
    }
}
