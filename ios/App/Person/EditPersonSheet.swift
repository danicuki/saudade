import SaudadeCore
import SwiftUI

/// The owner's word about a person. It stays above any guess and survives every rebuild.
struct EditPersonSheet: View {
    let store: PersonStore
    let person: Person

    @State private var edit: PersonEdit
    @State private var isSaving = false
    @State private var failure: Failure?
    @Environment(Notices.self) private var notices
    @Environment(\.dismiss) private var dismiss

    init(store: PersonStore, person: Person) {
        self.store = store
        self.person = person
        _edit = State(initialValue: PersonEdit(person))
    }

    var body: some View {
        NavigationStack {
            Form {
                if let failure {
                    Section { Label(Trouble(failure).title, systemImage: Trouble(failure).symbol) } footer: { Text(verbatim: Trouble(failure).detail) }
                }
                Section {
                    TextField("Name", text: $edit.name).textContentType(.name).accessibilityIdentifier("name")
                } header: {
                    Text("Name")
                } footer: {
                    if person.said.name.byOwner != nil, let original = person.said.name.original {
                        Button("Go back to “\(original)”") { edit.name = "" }.font(.footnote)
                    }
                }
                if person.isPerson {
                    roles
                    Section {
                        TextField("City, country", text: $edit.place)
                        Picker("Gender", selection: $edit.gender) {
                            Text("Woman").tag("f")
                            Text("Man").tag("m")
                            Text("Not said").tag("none")
                        }
                    } header: {
                        Text("Lives in")
                    }
                }
                Section {
                    TextField("Note", text: $edit.note, axis: .vertical).lineLimit(3...8)
                } header: {
                    Text("Your note")
                } footer: {
                    Text("Only you see it. If you change it, the story is written again.")
                }
            }
            .onPaper()
            .disabled(isSaving)
            .navigationTitle("Edit")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) { Button("Cancel") { dismiss() } }
                ToolbarItem(placement: .confirmationAction) {
                    if isSaving { ProgressView() } else { Button("Save", action: save).disabled(!edit.hasChanges) }
                }
            }
        }
        .interactiveDismissDisabled(edit.hasChanges)
    }

    private var roles: some View {
        Section {
            if edit.rolesAreGuess { Toggle("The guess below is right", isOn: $edit.confirmsRoles) }
            ForEach(RoleCode.allCases) { role in
                Picker(selection: $edit.roles[role]) {
                    Text("No").tag(Bool?.none)
                    Text("Now").tag(Bool?.some(true))
                    Text("Before").tag(Bool?.some(false))
                } label: {
                    Text(verbatim: role.title)
                }
            }
        } header: {
            Text("Who they are to you")
        } footer: {
            if edit.rolesAreGuess { Text("This is the computer's guess. Your answer replaces it for good.") }
        }
    }

    private func save() {
        isSaving = true
        failure = nil
        Task {
            do {
                try await store.save(edit)
                notices.say(String(localized: "Saved"))
                dismiss()
            } catch {
                failure = Failure(error)
                isSaving = false
            }
        }
    }
}
