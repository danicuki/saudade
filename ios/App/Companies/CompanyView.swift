import SaudadeCore
import SwiftUI

/// One company: the messages each way, its addresses, and who of the owner's people is there.
struct CompanyView: View {
    let uid: String
    let name: String
    let api: API
    @State private var page = Loader<CompanyPage>()
    @State private var isNaming = false
    @State private var newName = ""
    @Environment(Notices.self) private var notices

    var body: some View {
        Loaded(loader: page, retry: load) { found in
            List {
                if let failure = page.failure { StaleRow(failure: failure, retry: load) }
                about(found)
                people(found)
                Section("Addresses") {
                    ForEach(found.accounts) { account in
                        Label {
                            Text(verbatim: account.value).textSelection(.enabled)
                        } icon: {
                            Image(systemName: Words.channelSymbol(account.kindCode)).accessibilityLabel(Text(verbatim: Words.channel(account.kindCode)))
                        }
                    }
                    if found.accounts.isEmpty { Text("No address is known.").foregroundStyle(.secondary) }
                }
            }
            .onPaper()
            .pullToRefresh { await load() }
        }
        .navigationTitle(Text(verbatim: Words.name(page.value?.company.name ?? name)))
        .navigationBarTitleDisplayMode(.inline)
        .toolbar { ToolbarItem(placement: .topBarTrailing) { if let found = page.value { menu(found) } } }
        .alert("Name", isPresented: $isNaming) {
            TextField("Name", text: $newName)
            Button("Save") { rename() }
            Button("Cancel", role: .cancel) {}
        } message: {
            Text("Empty goes back to the name of your sources.")
        }
        .task { await load() }
        .accessibilityIdentifier("company")
    }

    private func about(_ found: CompanyPage) -> some View {
        Section {
            LabeledContent("They wrote") { Text(found.company.received, format: .number) }
            LabeledContent("You wrote") { Text(found.company.sent, format: .number) }
            if let first = Day(found.company.first) { LabeledContent("First message") { Text(first.date, format: .dateTime.day().month().year()) } }
            if let last = Day(found.company.last) { LabeledContent("Last contact") { Text(last.date, format: .dateTime.day().month().year()) } }
            if found.company.keptOut {
                Label { Text(verbatim: found.shutReason?.capitalizedFirst ?? String(localized: "Do not contact")) } icon: { Image(systemName: "nosign") }
                    .foregroundStyle(.red)
            }
        } header: {
            Text(found.isPerson ? "Now with the people" : found.isOther ? "Neither a person nor a company" : "Company or service")
        } footer: {
            Text(verbatim: found.company.why.capitalizedFirst)
        }
    }

    private func people(_ found: CompanyPage) -> some View {
        Section {
            ForEach(found.staff) { member in
                NavigationLink(value: Route.person(uid: member.uid, name: member.name)) { Text(verbatim: Words.name(member.name)).bookish() }
            }
            if found.company.people > found.staff.count { Text("and \(found.company.people - found.staff.count) more").foregroundStyle(.secondary) }
            if found.staff.isEmpty { Text("Nobody that your computer knows of.").foregroundStyle(.secondary) }
        } header: {
            Text("Your people there")
        } footer: {
            Text("By the same email domain, or the company on the person's card.")
        }
    }

    private func menu(_ found: CompanyPage) -> some View {
        Menu("More actions", systemImage: "ellipsis.circle") {
            Button("Rename", systemImage: "pencil") {
                newName = found.company.name
                isNaming = true
            }
            if found.company.keptOut == found.saidKeepOut {
                Button(found.saidKeepOut ? "May be contacted" : "Do not contact", systemImage: "nosign") {
                    act(.keepOut(!found.saidKeepOut), String(localized: "Saved"))
                }
            }
            Section("What is this?") {
                if !found.isPerson { Button("It is a person", systemImage: "person") { act(.person, String(localized: "Back with the people")) } }
                if found.isPerson || found.isOther { Button("It is a company", systemImage: "building.2") { act(.company, String(localized: "Kept with the companies")) } }
                if !found.isOther { Button("Neither: a robot or a service", systemImage: "gearshape") { act(.notPerson, String(localized: "Kept apart from the people")) } }
            }
        }
        .accessibilityIdentifier("company-menu")
    }

    private func act(_ action: API.Action, _ done: String) {
        Task {
            await notices.act(done) {
                let undo = try await api.act(action, on: [uid]).undo
                await load()
                return undo
            } undo: {
                try await api.undo($0)
                await load()
            }
        }
    }

    private func rename() {
        Task {
            do {
                try await api.rename(uid, to: newName.trimmingCharacters(in: .whitespacesAndNewlines))
                await load()
            } catch {
                notices.complain(error)
            }
        }
    }

    private func load() async { await page.load { [api, uid] in try await api.company(uid) } }
}
