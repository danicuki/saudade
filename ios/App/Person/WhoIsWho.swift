import SaudadeCore
import SwiftUI

/// What the owner can say about who a page is: one more address, the same person as another page,
/// addresses that are somebody else's, or "this is me".
struct WhoIsWhoSection: View {
    let store: PersonStore
    let person: Person
    @State private var isAdding = false
    @State private var isJoining = false
    @State private var isSeparating = false
    @State private var asksIfMe = false
    @Environment(Notices.self) private var notices

    var body: some View {
        Section {
            Button("Add an email address", systemImage: "plus") { isAdding = true }.accessibilityIdentifier("add-email")
            Button("Join with another page", systemImage: "person.2") { isJoining = true }.accessibilityIdentifier("join")
            if person.said.canSplit, person.identities.count > 1 {
                Button("Separate addresses", systemImage: "person.line.dotted.person") { isSeparating = true }.accessibilityIdentifier("separate")
            }
            Button("This is me", systemImage: "person.crop.circle") { asksIfMe = true }.accessibilityIdentifier("this-is-me")
        } header: {
            Text("Who is who")
        } footer: {
            Text("Your word stays, whatever the next updates find.")
        }
        .sheet(isPresented: $isAdding) { AddEmailSheet(store: store, name: person.name) }
        .sheet(isPresented: $isJoining) { JoinPicker(store: store, person: person) }
        .sheet(isPresented: $isSeparating) { SeparateSheet(store: store, person: person) }
        .alert("Are these addresses yours?", isPresented: $asksIfMe) {
            Button("They are mine", role: .destructive) { becomeMe() }
            Button("Cancel", role: .cancel) {}
        } message: {
            Text("The email addresses, phone numbers and accounts of this page become yours, and the page goes away. You cannot undo it here.")
        }
    }

    private func becomeMe() {
        Task {
            do { try await store.becomeMe() } catch { notices.complain(error) }
        }
    }
}

/// What was joined or separated and does not show yet, with the way back and the way on.
struct PendingSection: View {
    let store: PersonStore
    let said: Said
    @State private var isBusy = false
    @Environment(Notices.self) private var notices

    var body: some View {
        if said.isPending, !store.work.isRunning {
            Section {
                ForEach(said.pendingJoins) { other in
                    NavigationLink(value: Route.person(uid: other.uid, name: other.name)) {
                        Label("The same person as \(Words.name(other.name))", systemImage: "person.2")
                    }
                }
                if said.pendingSplits > 0 { Label("Some addresses are somebody else's", systemImage: "person.line.dotted.person") }
                Button("Apply now", systemImage: "arrow.triangle.2.circlepath") { run { try await store.applyPending() } }
                    .accessibilityIdentifier("apply-now")
                if store.canTakeBack {
                    Button("Undo", systemImage: "arrow.uturn.backward") { run { try await store.takeBack() } }.accessibilityIdentifier("take-back")
                }
            } header: {
                Text("Saved, not applied yet")
            } footer: {
                Text("Your computer puts the people together again. It takes about a minute. Or leave it for the next update.")
            }
            .disabled(isBusy)
        }
    }

    private func run(_ work: @escaping @MainActor () async throws -> Void) {
        isBusy = true
        Task {
            do { try await work() } catch { notices.complain(error) }
            isBusy = false
        }
    }
}

/// Finds the other page of the same person.
private struct JoinPicker: View {
    let store: PersonStore
    let person: Person
    @State private var other: PersonLink?
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        PeoplePicker("Who is the same person?", api: store.api, picked: [person.uid]) { other = PersonLink(uid: $0.uid, name: $0.name) }
            .sheet(item: $other) { JoinSheet(store: store, other: $0) { dismiss() } }
    }
}

/// The two pages, one under the other, and the question if they are one person.
struct JoinSheet: View {
    let store: PersonStore
    let other: PersonLink
    /// What closes when they were joined.
    let joined: @MainActor () -> Void
    @State private var page = Loader<Person>()
    @State private var isSaving = false
    @Environment(Notices.self) private var notices
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        NavigationStack {
            Loaded(loader: page, retry: load) { other in
                List {
                    if let one = store.person.value { side(one) }
                    side(other)
                    Section {
                        Button("They are the same person") { join() }.disabled(isSaving).accessibilityIdentifier("join-them")
                    } footer: {
                        Text("The two pages become one, with the messages and the addresses of both. Your word stays, whatever the next updates find.")
                    }
                }
                .onPaper()
            }
            .navigationTitle("One person?")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar { ToolbarItem(placement: .cancellationAction) { Button("Cancel") { dismiss() } } }
        }
        .task { await load() }
        .accessibilityIdentifier("join-sheet")
    }

    private func load() async { await page.load { [api = store.api, uid = other.uid] in try await api.person(uid) } }

    private func side(_ person: Person) -> some View {
        Section {
            ForEach(person.identities.prefix(6)) { IdentityLabel(identity: $0) }
            if person.identities.count > 6 { Text("and \(person.identities.count - 6) more").foregroundStyle(.secondary) }
        } header: {
            Text(verbatim: Words.name(person.name)).font(.headline).bookish().textCase(nil)
        }
    }

    private func join() {
        isSaving = true
        Task {
            do {
                try await store.join(with: other.uid)
                notices.say(String(localized: "Saved"))
                dismiss()
                joined()
            } catch {
                notices.complain(error)
            }
            isSaving = false
        }
    }
}

/// Picks the addresses that are somebody else's.
private struct SeparateSheet: View {
    let store: PersonStore
    let person: Person
    @State private var separation: Separation
    @State private var asks = false
    @State private var isSaving = false
    @Environment(Notices.self) private var notices
    @Environment(\.dismiss) private var dismiss

    init(store: PersonStore, person: Person) {
        (self.store, self.person) = (store, person)
        _separation = State(initialValue: Separation(person.identities))
    }

    var body: some View {
        NavigationStack {
            List {
                Section {
                    ForEach(separation.identities) { row($0) }
                } header: {
                    Text("Which are not of \(Words.name(person.name))?").textCase(nil)
                } footer: {
                    Text("At least one stays on this page.")
                }
            }
            .onPaper()
            .navigationTitle("Separate addresses")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) { Button("Cancel") { dismiss() } }
                ToolbarItem(placement: .confirmationAction) {
                    Button("Separate") { asks = true }.disabled(!separation.isReady || isSaving).accessibilityIdentifier("separate-them")
                }
            }
            .alert("Separate these addresses?", isPresented: $asks) {
                Button("Separate", role: .destructive) { separate() }
                Button("Cancel", role: .cancel) {}
            } message: {
                Text("\(leaving) will be somebody else, with a page of their own. Your word stays, whatever the next updates find.")
            }
        }
        .accessibilityIdentifier("separate-sheet")
    }

    private var leaving: String {
        separation.leaving.map { Words.account($0.kindCode, $0.value, handle: $0.handle) }.formatted()
    }

    private func row(_ identity: Person.Identity) -> some View {
        let isPicked = separation.picked.contains(identity.id)
        return Button { separation.toggle(identity) } label: {
            HStack {
                IdentityLabel(identity: identity)
                Spacer()
                Image(systemName: isPicked ? "checkmark.circle.fill" : "circle").imageScale(.large).foregroundStyle(.tint)
            }
            .contentShape(.rect)
        }
        .buttonStyle(.plain)
        .accessibilityAddTraits(isPicked ? .isSelected : [])
        .accessibilityIdentifier("separate-address")
    }

    private func separate() {
        isSaving = true
        Task {
            do {
                try await store.separate(separation.leaving)
                notices.say(String(localized: "Saved"))
                dismiss()
            } catch {
                notices.complain(error)
            }
            isSaving = false
        }
    }
}

/// An address typed by hand. When it is on another page, the two can be joined from here.
private struct AddEmailSheet: View {
    let store: PersonStore
    let name: String
    @State private var email = ""
    @State private var failure: Failure?
    @State private var other: PersonLink?
    @State private var isSaving = false
    @FocusState private var isTyping: Bool
    @Environment(Notices.self) private var notices
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        NavigationStack {
            Form {
                Section {
                    TextField("Email address", text: $email)
                        .keyboardType(.emailAddress)
                        .textContentType(.emailAddress)
                        .textInputAutocapitalization(.never)
                        .autocorrectionDisabled()
                        .focused($isTyping)
                        .submitLabel(.done)
                        .onSubmit(save)
                        .accessibilityIdentifier("new-email")
                } footer: {
                    if let failure { Text(verbatim: words(failure)).foregroundStyle(.red) }
                }
                if case .onAnotherPage(_, let link) = failure {
                    Section { Button("Join with \(Words.name(link.name))", systemImage: "person.2") { other = link } }
                }
            }
            .onPaper()
            .navigationTitle(Text(verbatim: Words.name(name)))
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) { Button("Cancel") { dismiss() } }
                ToolbarItem(placement: .confirmationAction) { Button("Save", action: save).disabled(typed.isEmpty || isSaving) }
            }
            .sheet(item: $other) { JoinSheet(store: store, other: $0) { dismiss() } }
            .onAppear { isTyping = true }
            .onChange(of: email) { failure = nil }
        }
        .presentationDetents([.medium, .large])
        .accessibilityIdentifier("add-email-sheet")
    }

    private var typed: String { email.trimmingCharacters(in: .whitespacesAndNewlines) }

    private func words(_ failure: Failure) -> String { Trouble(failure).detail }

    private func save() {
        guard !typed.isEmpty, !isSaving else { return }
        isSaving = true
        Task { [typed] in
            do {
                try await store.change { try await $0.addEmail(typed, to: $1) }
                notices.say(String(localized: "Saved")) {
                    do { try await store.change { try await $0.removeEmail(typed, from: $1) } } catch { notices.complain(error) }
                }
                dismiss()
            } catch {
                failure = Failure(error)
            }
            isSaving = false
        }
    }
}

/// An address or an account, with the sign of where it is from.
struct IdentityLabel: View {
    let identity: Person.Identity

    var body: some View {
        Label { Text(verbatim: Words.account(identity.kindCode, identity.value, handle: identity.handle)) } icon: {
            Image(systemName: Words.channelSymbol(identity.kindCode)).accessibilityLabel(Text(verbatim: Words.channel(identity.kindCode)))
        }
    }
}
