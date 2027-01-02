import SaudadeCore
import SwiftUI

/// Every email address the computer takes as the owner's, and the ones that wait for their word.
struct OwnAddressesView: View {
    let store: PreferencesStore
    @State private var new = ""
    @State private var isSaving = false
    @Environment(Notices.self) private var notices

    var body: some View {
        Loaded(loader: store.own, retry: store.load) { own in
            List {
                WorkSection(work: store.work)
                if store.ownNeedsApply, !store.work.isRunning {
                    Section {
                        Button("Update the people", systemImage: "arrow.clockwise") { act { try await store.applyOwn() } }
                    } footer: {
                        Text("Messages and people follow this list after an update.")
                    }
                }
                section(Text("For you to say"), own.addresses(.review))
                section(Text("Yours"), own.addresses(.mine))
                adding
                section(Text("Not yours"), own.addresses(.notMine))
            }
            .onPaper()
            .pullToRefresh(store.load)
        }
        .navigationTitle("Your email addresses")
        .disabled(isSaving)
        .accessibilityIdentifier("own-addresses")
    }

    @ViewBuilder private func section(_ title: Text, _ addresses: [OwnAddresses.Address]) -> some View {
        if !addresses.isEmpty {
            Section {
                ForEach(addresses) { address in
                    AddressRow(address: address) { isMine in
                        act {
                            try await store.say(address, isMine: isMine)
                            notices.say(isMine ? String(localized: "Saved: this address is yours") : String(localized: "Saved: this address is not yours"))
                        }
                    }
                }
            } header: {
                title
            }
        }
    }

    private var adding: some View {
        Section {
            HStack {
                TextField("Another address of yours", text: $new, axis: .vertical).asWritten().keyboardType(.emailAddress)
                Button("Add", action: add).disabled(new.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
            }
        } footer: {
            Text("You can paste several, separated by commas or spaces.")
        }
    }

    private func add() {
        act {
            let count = try await store.addOwn(new)
            new = ""
            notices.say(count > 0 ? String(localized: "\(count) addresses added") : String(localized: "They were in your list already"))
        }
    }

    private func act(_ work: @escaping () async throws -> Void) {
        isSaving = true
        Task {
            defer { isSaving = false }
            do { try await work() } catch { notices.complain(error) }
        }
    }
}

private struct AddressRow: View {
    let address: OwnAddresses.Address
    let say: (Bool) -> Void

    var body: some View {
        VStack(alignment: .leading, spacing: 6) {
            Text(verbatim: address.email)
            Text(verbatim: details).font(.footnote).foregroundStyle(.secondary)
            if address.state == .review {
                HStack {
                    Button("It is mine") { say(true) }
                    Button("It is not mine") { say(false) }
                }
                .buttonStyle(.bordered)
                .controlSize(.small)
            }
        }
        .swipeActions { if address.state != .review { change } }
        .contextMenu { if address.state != .review { change } }
    }

    @ViewBuilder private var change: some View {
        if address.state == .mine {
            Button("It is not mine", systemImage: "xmark.circle") { say(false) }.tint(.red)
        } else {
            Button("It is mine", systemImage: "checkmark.circle") { say(true) }.tint(.green)
        }
    }

    private var details: String {
        var parts = [origin]
        if address.sent > 0 { parts.append(String(localized: "\(address.sent) messages sent")) }
        if address.state == .review, !address.counts { parts.append(String(localized: "does not count as yours yet")) }
        return parts.joined(separator: " · ")
    }

    private var origin: String {
        switch address.origin {
        case "sent": String(localized: "found in your sent messages")
        case "name": String(localized: "has your name")
        case "owner": String(localized: "you said so on a person's page")
        default: String(localized: "written by you")
        }
    }
}
