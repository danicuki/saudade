import SaudadeCore
import SwiftUI

/// One message of a conversation.
struct MessageRow: View {
    let item: Recent.Item
    let name: String

    var body: some View {
        VStack(alignment: .leading, spacing: 4) {
            HStack(spacing: 6) {
                Image(systemName: Words.channelSymbol(item.channel)).accessibilityLabel(Text(verbatim: Words.channel(item.channel)))
                if item.fromMe { Text("You") } else { Text(verbatim: name) }
                Spacer()
                Text(verbatim: Day(item.day)?.ago() ?? item.day)
            }
            .font(.footnote)
            .foregroundStyle(.secondary)
            if let subject = item.subject, !subject.isEmpty { Text(verbatim: subject).font(.subheadline.weight(.semibold)) }
            if item.kindCode == "audio" { Label(Words.voice(item.seconds), systemImage: "waveform").font(.footnote).foregroundStyle(.secondary) }
            if let text = item.text, !text.isEmpty { Text(verbatim: text).font(.subheadline).lineLimit(6).textSelection(.enabled) }
        }
        .accessibilityElement(children: .combine)
    }
}

/// The messages that tell a dated fact.
struct ProofSheet: View {
    let uid: String
    let fact: LifeFact
    let api: API
    @State private var proof = Loader<Proof>()
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        NavigationStack {
            Loaded(loader: proof, retry: load) { proof in
                if proof.messages.isEmpty {
                    ContentUnavailableView("No message to show", systemImage: "text.bubble",
                                           description: Text("You added this fact, or its messages are no longer in the archive."))
                } else {
                    List {
                        Section {
                            ForEach(proof.messages) { passage in
                                VStack(alignment: .leading, spacing: 6) {
                                    HStack(spacing: 6) {
                                        Image(systemName: Words.channelSymbol(passage.channel)).accessibilityLabel(Text(verbatim: Words.channel(passage.channel)))
                                        if let title = passage.title, !title.isEmpty { Text(verbatim: title) }
                                        Spacer()
                                        if let day = Day(passage.date) { Text(verbatim: day.long) }
                                    }
                                    .font(.footnote)
                                    .foregroundStyle(.secondary)
                                    Text(verbatim: passage.text).font(.subheadline).textSelection(.enabled)
                                }
                            }
                        } header: {
                            Text(verbatim: "\(fact.text) · \(fact.when)").textCase(nil)
                        }
                    }
                    .onPaper()
                }
            }
            .navigationTitle("Where this comes from")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar { ToolbarItem(placement: .confirmationAction) { Button("Done") { dismiss() } } }
        }
        .presentationDetents([.medium, .large])
        .task { await load() }
    }

    private func load() async { await proof.load { [api, uid, fact] in try await api.proof(uid, key: fact.key) } }
}

/// What the person is made of: addresses and accounts, groups, circles and signs of the networks.
struct PersonDetailsView: View {
    let store: PersonStore
    @Environment(Session.self) private var session
    @Environment(Notices.self) private var notices

    var body: some View {
        Loaded(loader: store.person, retry: { await store.load() }) { person in
            List {
                PendingSection(store: store, said: person.said)
                WorkSection(work: store.work)
                joined(person)
                addresses(person)
                if !person.isMe { WhoIsWhoSection(store: store, person: person) }
                if !person.said.circles.isEmpty {
                    Section("Circles") {
                        ForEach(person.said.circles) { circle in
                            LabeledContent { Text("\(circle.size) people") } label: { Text(verbatim: circle.name ?? String(localized: "(no name yet)")) }
                        }
                    }
                }
                if !person.groups.isEmpty {
                    Section("Groups in common") {
                        ForEach(person.groups) { group in
                            VStack(alignment: .leading, spacing: 2) {
                                Text(verbatim: group.title ?? String(localized: "(untitled)"))
                                Text(verbatim: "\(Words.channel(group.source)) · \(String(localized: "\(group.members) people"))").font(.footnote).foregroundStyle(.secondary)
                            }
                        }
                    }
                }
                if !person.social.isEmpty {
                    Section("Social signals") {
                        ForEach(person.social) { sign in
                            LabeledContent { Text(sign.count, format: .number) } label: {
                                Text(verbatim: "\(Words.channel(sign.source)): \(Words.social(sign.kindCode))")
                            }
                        }
                    }
                }
            }
            .onPaper()
            .pullToRefresh { await store.load() }
        }
        .navigationTitle("Addresses, groups and networks")
        .navigationBarTitleDisplayMode(.inline)
        .accessibilityIdentifier("details")
    }

    @ViewBuilder private func joined(_ person: Person) -> some View {
        if let merge = person.merge, merge.identities > 1 {
            Section("How this person was put together") {
                Text(verbatim: Words.evidence(merge.evidence))
                if merge.isWeak {
                    Button("It is right, one person only", systemImage: "checkmark") {
                        Task {
                            do {
                                try await store.change { try await $0.confirmJoins($1) }
                                notices.say(String(localized: "Saved"))
                            } catch {
                                notices.complain(error)
                            }
                        }
                    }
                }
            }
        }
    }

    private func addresses(_ person: Person) -> some View {
        Section("Addresses and accounts") {
            ForEach(person.identities) { identity in
                VStack(alignment: .leading, spacing: 3) {
                    IdentityLabel(identity: identity)
                    let words = line(identity)
                    if !words.isEmpty { Text(verbatim: words).font(.footnote).foregroundStyle(.secondary) }
                }
                .accessibilityElement(children: .combine)
                .swipeActions(edge: .leading) { if canJudge(identity, person) { works(identity) } }
                .swipeActions(edge: .trailing) { if canJudge(identity, person) { fails(identity) } }
                .contextMenu {
                    Button("Copy", systemImage: "doc.on.doc") { Clipboard.copy(identity.handle ?? identity.value) }
                    if canJudge(identity, person) {
                        works(identity)
                        fails(identity)
                    }
                }
            }
        }
    }

    private func canJudge(_ identity: Person.Identity, _ person: Person) -> Bool { identity.kindCode == "email" && !person.isMe }

    /// "It works", or the word already given taken back.
    @ViewBuilder private func works(_ identity: Person.Identity) -> some View {
        if identity.saidByOwner {
            Button("Take back my word", systemImage: "arrow.uturn.backward") { say(identity, works: nil, String(localized: "The messages decide again")) }.tint(.gray)
        } else {
            Button("It works", systemImage: "checkmark") { say(identity, works: true, String(localized: "Saved: the address works")) }.tint(.green)
        }
    }

    @ViewBuilder private func fails(_ identity: Person.Identity) -> some View {
        if !identity.saidByOwner {
            Button("It does not work", systemImage: "xmark") { say(identity, works: false, String(localized: "Saved: the address does not work")) }.tint(.orange)
        }
        if identity.addedByOwner {
            Button("Remove", systemImage: "trash", role: .destructive) {
                change(String(localized: "Address removed"), undo: { try await $0.addEmail(identity.value, to: $1) }) {
                    try await $0.removeEmail(identity.value, from: $1)
                }
            }
        }
    }

    private func say(_ identity: Person.Identity, works: Bool?, _ done: String) {
        let back: Change = { try await $0.say(email: identity.value, of: $1, works: nil) }
        change(done, undo: works == nil ? nil : back) { try await $0.say(email: identity.value, of: $1, works: works) }
    }

    private typealias Change = @Sendable (API, String) async throws -> Void

    private func change(_ done: String, undo: Change?, _ work: @escaping Change) {
        Task {
            do {
                try await store.change(work)
                guard let undo else { return notices.say(done) }
                notices.say(done) {
                    do { try await store.change(undo) } catch { notices.complain(error) }
                }
            } catch {
                notices.complain(error)
            }
        }
    }

    private func line(_ identity: Person.Identity) -> String {
        var parts = identity.kindCode == "email" ? [Words.status(identity.status ?? "")] : []
        if identity.addedByOwner { parts.append(String(localized: "added by you")) } else if identity.saidByOwner { parts.append(String(localized: "you said so")) }
        if let first = identity.first?.prefix(4), let last = identity.last?.prefix(4) { parts.append(first == last ? String(first) : "\(first)–\(last)") }
        if identity.received + identity.sent > 0 { parts.append(String(localized: "received: \(identity.received), sent: \(identity.sent)")) }
        return parts.joined(separator: " · ")
    }
}
