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
            if item.kindCode == "audio" { Label(voice, systemImage: "waveform").font(.footnote).foregroundStyle(.secondary) }
            if let text = item.text, !text.isEmpty { Text(verbatim: text).font(.subheadline).lineLimit(6).textSelection(.enabled) }
        }
        .accessibilityElement(children: .combine)
    }

    private var voice: String {
        guard let seconds = item.seconds else { return String(localized: "voice message") }
        return String(localized: "voice message · \(Words.duration(Int(seconds.rounded())))")
    }
}

/// The latest messages with the person.
struct RecentView: View {
    let recent: Recent
    let name: String

    var body: some View {
        List {
            Section {
                ForEach(Array(recent.items.enumerated()), id: \.offset) { _, item in MessageRow(item: item, name: name) }
            } footer: {
                Text("The last \(recent.items.count) of \(recent.total) messages.")
            }
        }
        .onPaper()
        .navigationTitle("Recent conversations")
        .navigationBarTitleDisplayMode(.inline)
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
                joined(person)
                addresses(person)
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
                    Label { Text(verbatim: identity.handle ?? identity.value).textSelection(.enabled) } icon: {
                        Image(systemName: Words.channelSymbol(identity.kindCode)).accessibilityLabel(Text(verbatim: Words.channel(identity.kindCode)))
                    }
                    Text(verbatim: line(identity)).font(.footnote).foregroundStyle(.secondary)
                }
                .accessibilityElement(children: .combine)
                .contextMenu {
                    Button("Copy", systemImage: "doc.on.doc") { Clipboard.copy(identity.handle ?? identity.value) }
                }
            }
        }
    }

    private func line(_ identity: Person.Identity) -> String {
        var parts = [Words.status(identity.status ?? "")]
        if let first = identity.first?.prefix(4), let last = identity.last?.prefix(4) { parts.append(first == last ? String(first) : "\(first)–\(last)") }
        if identity.received + identity.sent > 0 { parts.append(String(localized: "received: \(identity.received), sent: \(identity.sent)")) }
        return parts.joined(separator: " · ")
    }
}
