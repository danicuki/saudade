import SaudadeCore
import SwiftUI

/// Chooses one of the owner's lists, or makes a new one.
struct ListSheet: View {
    let api: API
    let title: String
    /// The lists the person is in, when known: shown with a mark, and tapping takes the person out.
    let members: Set<Int>
    let pick: @MainActor (OwnerList, _ wasMember: Bool) async -> Void

    @State private var lists = Loader<[OwnerList]>()
    @State private var newName = ""
    @State private var isWorking = false
    @State private var failure: Failure?
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        NavigationStack {
            Loaded(loader: lists, retry: load) { found in
                Form {
                    if let failure = failure ?? lists.failure {
                        Section { Label(Trouble(failure).title, systemImage: Trouble(failure).symbol) } footer: { Text(verbatim: Trouble(failure).detail) }
                    }
                    if !found.isEmpty {
                        Section("Your lists") {
                            ForEach(found) { list in
                                Button { choose(list) } label: { row(list) }.buttonStyle(.plain)
                            }
                        }
                    }
                    Section("New list") {
                        TextField("Name of the list", text: $newName).submitLabel(.done).onSubmit(create)
                        Button("Create and add", action: create).disabled(trimmed.isEmpty)
                    }
                }
                .onPaper()
                .disabled(isWorking)
            }
            .navigationTitle(Text(verbatim: title))
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) { Button("Cancel") { dismiss() } }
            }
        }
        .presentationDetents([.medium, .large])
        .task { await load() }
    }

    private func row(_ list: OwnerList) -> some View {
        HStack {
            Text(verbatim: list.name)
            Spacer()
            Text(list.count, format: .number).foregroundStyle(.secondary)
            if members.contains(list.id) { Image(systemName: "checkmark").foregroundStyle(.tint) }
        }
        .contentShape(.rect)
        .accessibilityElement(children: .combine)
        .accessibilityAddTraits(members.contains(list.id) ? .isSelected : [])
    }

    private var trimmed: String { newName.trimmingCharacters(in: .whitespacesAndNewlines) }

    private func choose(_ list: OwnerList) {
        isWorking = true
        Task {
            await pick(list, members.contains(list.id))
            dismiss()
        }
    }

    private func create() {
        guard !trimmed.isEmpty, !isWorking else { return }
        isWorking = true
        failure = nil
        Task {
            do {
                let list = try await api.createList(trimmed)
                await pick(list, false)
                dismiss()
            } catch {
                failure = Failure(error)
                isWorking = false
            }
        }
    }

    private func load() async { await lists.load { [api] in try await api.lists() } }
}
