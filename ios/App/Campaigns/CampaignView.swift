import SaudadeCore
import SwiftUI

/// One campaign: who should get it and why, in the order to go through them.
struct CampaignView: View {
    @State private var store: CampaignStore
    @State private var isAdding = false
    @State private var makesFile = false
    @State private var asksToChoose = false
    @Environment(Notices.self) private var notices
    @Environment(Session.self) private var session

    init(id: Int, api: API) { _store = State(initialValue: CampaignStore(api: api, id: id)) }

    var body: some View {
        Loaded(loader: store.page, retry: store.load) { page in
            List {
                if let failure = store.page.failure { StaleRow(failure: failure, retry: store.load) }
                about(page)
                work(page)
                if page.people.isEmpty, page.groups.isEmpty {
                    if !store.work.isRunning { nobody }
                } else {
                    groups(page)
                    parts
                    ForEach(page.tiers, id: \.self) { tier($0, page) }
                }
                leftOut(page)
            }
            .onPaper()
            .pullToRefresh(store.load)
        }
        .navigationTitle("Campaign")
        .navigationBarTitleDisplayMode(.inline)
        .toolbar { toolbar }
        .sheet(isPresented: $isAdding) {
            PeoplePicker("Add somebody", api: store.api, picked: Set(store.page.value?.people.map(\.uid) ?? [])) { person in
                do {
                    try await store.include(person.uid)
                    notices.say(String(localized: "\(person.name) is in the campaign"))
                } catch {
                    notices.complain(error)
                }
            }
        }
        .sheet(isPresented: $makesFile) { NewsletterSheet(api: store.api, campaign: store.id) }
        .confirmationDialog("Choose people again?", isPresented: $asksToChoose, titleVisibility: .visible) {
            Button("Choose again", role: .destructive, action: choose)
        } message: {
            Text("\(store.draftsAtRisk) messages of the model wait for you. The ones of people who leave the list are thrown away.")
        }
        .task { await store.load() }
        .accessibilityIdentifier("campaign")
    }

    // MARK: What it is

    private func about(_ page: CampaignPage) -> some View {
        Section {
            VStack(alignment: .leading, spacing: 6) {
                Text(verbatim: "\(Words.campaign(page.campaign.kind)) · \(Words.day(page.campaign.created))").font(.footnote).foregroundStyle(.secondary)
                Text(verbatim: page.campaign.title).font(.title2.weight(.semibold)).bookish().accessibilityAddTraits(.isHeader)
            }
            if page.campaign.versions.count > 1 {
                ForEach(page.campaign.versions.keys.sorted(), id: \.self) { code in
                    link(Words.language(code), page.campaign.versions[code]?.url)
                }
            } else {
                link(nil, page.campaign.url)
            }
        } footer: {
            if let pace = page.pace { PaceNote(pace: pace) }
        }
    }

    @ViewBuilder private func link(_ language: String?, _ address: String?) -> some View {
        if let address, let url = URL(string: address), url.scheme == "https" || url.scheme == "http" {
            Link(destination: url) {
                Label { Text(verbatim: language ?? address).lineLimit(2) } icon: { Image(systemName: "link") }
            }
        }
    }

    private var nobody: some View {
        Section {
            Text("Nobody was chosen.").foregroundStyle(.secondary)
            Button("Choose people", systemImage: "person.2.badge.gearshape", action: choose)
        }
    }

    // MARK: The works

    @ViewBuilder private func work(_ page: CampaignPage) -> some View {
        if store.work.isRunning {
            WorkSection(work: store.work)
        } else if let outcome = store.outcome {
            Section {
                switch outcome.kind {
                case .chosen(let people, let groups, let hasTopics, let isPartial):
                    Label("\(people) people chosen", systemImage: "checkmark.circle")
                    if groups > 0 { Label("\(groups) groups suggested", systemImage: "person.3") }
                    if outcome.overCap > 0 { Text("\(outcome.overCap) more were left out because the lists were full.").font(.subheadline).foregroundStyle(.secondary) }
                    if outcome.skippedNow > 0 { Text("\(outcome.skippedNow) people you had decided about can no longer be written to.").font(.subheadline).foregroundStyle(.secondary) }
                    if !hasTopics {
                        Text("The subject could not be compared with your messages, so only the ones close to you were chosen.").font(.subheadline)
                    } else if isPartial {
                        Text("Your computer is still reading the subjects of your messages. Choose again when it ends.").font(.subheadline)
                    }
                case .written(let count, let failed):
                    Label("\(count) messages written", systemImage: "checkmark.circle")
                    if failed > 0 { Label("\(failed) failed. Is the model of your computer running?", systemImage: "exclamationmark.triangle") }
                case .one:
                    Label("Message written", systemImage: "checkmark.circle")
                }
                Button("Close") { store.putAway() }
            }
        } else if case .failed = store.work.outcome {
            WorkSection(work: store.work)
        }
    }

    // MARK: Who gets it

    private var parts: some View {
        Section {
            Picker("Show", selection: $store.part) {
                ForEach(CampaignStore.Part.allCases, id: \.self) { part in
                    Text(verbatim: part == .all ? Words.part(part) : "\(Words.part(part)) \(store.count(part).formatted())").tag(part)
                }
            }
            .pickerStyle(.segmented)
            .listRowBackground(Color.clear)
            .listRowInsets(EdgeInsets())
        }
    }

    @ViewBuilder private func tier(_ code: String, _ page: CampaignPage) -> some View {
        let all = page.people.count { $0.tier == code }
        let shown = store.people(code)
        if all > 0 {
            Section {
                ForEach(shown) { person in
                    NavigationLink(value: Route.recipient(store, person.uid)) { RecipientRow(person: person) }
                        .accessibilityIdentifier("recipient-row")
                        .swipeActions { if person.status.isWaiting { Button("Skip", systemImage: "minus.circle") { skip(person) }.tint(.gray) } }
                }
                if shown.isEmpty { Text("Nobody here now.").foregroundStyle(.secondary) }
            } header: {
                HStack {
                    Text(verbatim: (page.tierNames[code] ?? code).capitalizedFirst)
                    Spacer()
                    Text(all, format: .number).monospacedDigit()
                }
            } footer: {
                VStack(alignment: .leading, spacing: 4) {
                    if let hint = Words.tierHint(code) { Text(verbatim: hint) }
                    if let more = page.overCap[code], more > 0 { Text("\(more) more were left out because this list is full.") }
                }
            }
        }
    }

    @ViewBuilder private func groups(_ page: CampaignPage) -> some View {
        if !page.groups.isEmpty {
            Section {
                ForEach(page.groups) { group in
                    NavigationLink(value: Route.groupDraft(store, group.key)) { GroupRow(group: group) }.accessibilityIdentifier("group-row")
                }
            } header: {
                Text("Groups")
            } footer: {
                Text("Small groups where you write often and the subject fits. One message there, instead of one to each person.")
            }
        }
    }

    @ViewBuilder private func leftOut(_ page: CampaignPage) -> some View {
        let count = page.leftOut.reduce(0) { $0 + $1.people.count } + (page.groups.isEmpty ? 0 : page.groupsLeftOut.count)
        if count > 0 {
            Section {
                NavigationLink(value: Route.campaignLeftOut(store)) {
                    LabeledContent { Text(count, format: .number).monospacedDigit() } label: { Label("Left out, and why", systemImage: "person.crop.circle.badge.minus") }
                }
                .accessibilityIdentifier("left-out")
            }
        }
    }

    // MARK: What can be done

    private var toolbar: some ToolbarContent {
        ToolbarItemGroup(placement: .topBarTrailing) {
            Button("Add somebody", systemImage: "person.badge.plus") { isAdding = true }
            Menu("More actions", systemImage: "ellipsis.circle") {
                Button("Write the messages", systemImage: "sparkles") { start { try await store.write(.all) } }
                Button("Choose people again", systemImage: "arrow.triangle.2.circlepath") { if store.draftsAtRisk > 0 { asksToChoose = true } else { choose() } }
                if store.page.value?.people.contains(where: \.accepted) == true {
                    Button("File for the newsletter", systemImage: "doc.badge.arrow.up") { makesFile = true }
                }
            }
            .disabled(store.page.value == nil || store.work.isRunning)
            .accessibilityIdentifier("campaign-actions")
        }
    }

    private func choose() { start { try await store.chooseAgain() } }

    private func start(_ work: @escaping @MainActor () async throws -> Void) {
        Task {
            do { try await work() } catch { notices.complain(error) }
        }
    }

    private func skip(_ person: Recipient) {
        Task {
            do {
                try await store.change(person.uid, .status(.skipped))
                notices.say(String(localized: "\(Words.name(person.name)) skipped")) { [store, notices] in
                    do { try await store.change(person.uid, .status(person.status)) } catch { notices.complain(error) }
                }
            } catch {
                notices.complain(error)
            }
        }
    }
}

/// Somebody in the list of a campaign: why them, by which app, and where the message stands.
private struct RecipientRow: View {
    let person: Recipient
    @Environment(Session.self) private var session

    var body: some View {
        FaceRow(alignment: .top) {
            Avatar(uid: person.uid, name: person.name, band: .none, hasPhoto: person.hasPhoto)
        } content: {
            VStack(alignment: .leading, spacing: 4) {
                Text(verbatim: Words.name(person.name)).font(.headline).bookish()
                if !person.reasons.isEmpty {
                    Text(verbatim: person.reasons.map(session.text).joined(separator: " · ")).font(.subheadline).foregroundStyle(.secondary).lineLimit(3)
                }
                Flow(spacing: 10) {
                    SmallNote("\(Words.sender(person.channel))", systemImage: Words.channelSymbol(person.channel ?? ""))
                    if !person.status.isWaiting { SmallNote("\(Words.sending(person.status))", systemImage: person.status.symbol) }
                    if person.status.isWaiting, person.draft?.isEmpty == false { SmallNote("message ready", systemImage: "text.bubble") }
                    if person.needsRest { SmallNote("wrote to them lately", systemImage: "clock") }
                }
                .foregroundStyle(.secondary)
                if person.isShut { SmallNote("do not contact", systemImage: "nosign").foregroundStyle(.red) }
            }
        }
        .accessibilityElement(children: .combine)
    }
}

private struct GroupRow: View {
    let group: GroupDraft

    var body: some View {
        FaceRow(alignment: .top) {
            Image(systemName: "person.3.fill").frame(width: 44, height: 44).background(Color.secondary.opacity(0.15), in: .circle).accessibilityHidden(true)
        } content: {
            VStack(alignment: .leading, spacing: 4) {
                Text(verbatim: group.title.isEmpty ? String(localized: "Group without a name") : group.title).font(.headline).bookish()
                Text("\(group.members) people").font(.subheadline).foregroundStyle(.secondary)
                Flow(spacing: 10) {
                    SmallNote("\(group.app)", systemImage: Words.channelSymbol(group.source))
                    if !group.status.isWaiting { SmallNote("\(Words.sending(group.status))", systemImage: group.status.symbol) }
                }
                .foregroundStyle(.secondary)
                if group.excluded != nil { SmallNote("do not contact", systemImage: "nosign").foregroundStyle(.red) }
            }
        }
        .accessibilityElement(children: .combine)
    }
}

/// Who was not chosen, by reason.
struct CampaignLeftOutView: View {
    let store: CampaignStore
    @Environment(Session.self) private var session

    var body: some View {
        List {
            ForEach(Array((store.page.value?.leftOut ?? []).enumerated()), id: \.offset) { _, part in
                Section {
                    DisclosureGroup {
                        ForEach(part.people) { person in
                            NavigationLink(value: Route.person(uid: person.uid, name: person.name)) { Text(verbatim: Words.name(person.name)) }
                        }
                    } label: {
                        LabeledContent { Text(part.people.count, format: .number).monospacedDigit() } label: {
                            Text(verbatim: part.reason.map(session.text)?.capitalizedFirst ?? "")
                        }
                    }
                }
            }
            if let groups = store.page.value?.groupsLeftOut, !groups.isEmpty {
                Section("Groups") {
                    ForEach(Array(groups.enumerated()), id: \.offset) { _, group in
                        VStack(alignment: .leading, spacing: 2) {
                            Text(verbatim: group.title.isEmpty ? String(localized: "Group without a name") : group.title).font(.headline).bookish()
                            Text(verbatim: [group.app, group.reason.map(session.text)].compactMap { $0 }.joined(separator: " · ")).font(.subheadline).foregroundStyle(.secondary)
                        }
                        .accessibilityElement(children: .combine)
                    }
                }
            }
        }
        .onPaper()
        .navigationTitle("Left out")
        .accessibilityIdentifier("campaign-left-out")
    }
}
