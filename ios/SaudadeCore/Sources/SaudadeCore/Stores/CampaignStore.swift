import Foundation
import Observation

/// One campaign on a screen: who gets it, the words for each, and what was sent.
@MainActor @Observable
public final class CampaignStore {
    public enum Part: String, CaseIterable, Sendable { case waiting, sent, skipped, all }

    public let id: Int
    public let api: API
    public let page = Loader<CampaignPage>()
    public let work: MapWork
    public var part = Part.waiting
    private var isShow: Bool?
    /// How the last work ended, until the next one begins or the owner puts it away.
    public private(set) var outcome: CampaignOutcome?

    public init(api: API, id: Int, pause: Duration = .seconds(1)) {
        (self.api, self.id) = (api, id)
        work = MapWork(api: api, pause: pause)
        work.atEnd = { [weak self] in await self?.workEnded() }
    }

    public func load() async {
        await page.load { [api, id] in try await api.campaign(id) }
        if let job = page.value?.job, job != work.ended { work.watch(job) }
    }

    // MARK: Who is shown

    public func people(_ tier: String) -> [Recipient] { shown.filter { $0.tier == tier } }

    private var shown: [Recipient] { (page.value?.people ?? []).filter { fits($0.status) } }

    private func fits(_ status: SendStatus) -> Bool {
        switch part {
        case .waiting: status.isWaiting
        case .sent: status.isDone
        case .skipped: status == .skipped
        case .all: true
        }
    }

    public func count(_ part: Part) -> Int {
        (page.value?.people ?? []).count {
            switch part {
            case .waiting: $0.status.isWaiting
            case .sent: $0.status.isDone
            case .skipped: $0.status == .skipped
            case .all: true
            }
        }
    }

    public func person(_ uid: String) -> Recipient? { page.value?.people.first { $0.uid == uid } }
    public func group(_ key: String) -> GroupDraft? { page.value?.groups.first { $0.key == key } }

    /// Who waits after this one, in the order of the screen; from the top again at the end.
    public func next(after uid: String) -> Recipient? {
        guard let page = page.value else { return nil }
        let order = page.tiers.flatMap { tier in page.people.filter { $0.tier == tier } }
        let place = order.firstIndex { $0.uid == uid } ?? -1
        return (order[(place + 1)...] + order[..<max(0, place)]).first { $0.status.isWaiting && !$0.isShut }
    }

    // MARK: What the owner does

    @discardableResult
    public func change(_ uid: String, _ change: RecipientChange) async throws -> Recipient {
        var fresh = try await api.change(uid, in: id, change)
        fresh.groups = person(uid)?.groups ?? []
        if var value = page.value, let place = value.people.firstIndex(where: { $0.uid == uid }) {
            value.people[place] = fresh
            page.set(value)
        }
        return fresh
    }

    /// The cards of its members change with a group, so everything is asked for again.
    @discardableResult
    public func changeGroup(_ key: String, _ change: GroupMove) async throws -> GroupChange {
        let fresh = try await api.changeGroup(key, in: id, change)
        if var value = page.value, let place = value.groups.firstIndex(where: { $0.key == key }) {
            value.groups[place] = fresh.group
            page.set(value)
        }
        if case .status = change { await load() }
        return fresh
    }

    public func include(_ uid: String) async throws {
        try await api.include(uid, in: id)
        await load()
    }

    /// Nobody writes to them any more, in any campaign. Gives what takes it back.
    public func keepOut(_ uid: String) async throws -> [JSONValue] {
        let undo = try await api.act(.keepOut(true), on: [uid]).undo
        await load()
        return undo
    }

    // MARK: Works on the computer

    /// The model's messages that a new choice may throw away.
    public var draftsAtRisk: Int { (page.value?.people ?? []).count { $0.status == .suggested && $0.draft?.isEmpty == false && !$0.isEdited } }

    public func chooseAgain() async throws { try await start { try await $0.choosePeople(for: $1) } }
    public func write(_ what: Drafts) async throws { try await start { try await $0.writeDrafts(what, for: $1) } }

    private func start(_ begin: @escaping @Sendable (API, Int) async throws -> Started) async throws {
        outcome = nil
        try await work.start { [id] api in try await begin(api, id) }
    }

    /// What the work did, and the page after it.
    private func workEnded() async {
        if let job = work.ended { outcome = try? await api.campaignOutcome(job) }
        await load()
    }

    public func putAway() { outcome = nil }

    /// Whether the people are real. Nothing may be sent to invented or disguised ones, so when it
    /// cannot be known this fails and nothing opens.
    public func isReal() async throws -> Bool {
        if isShow == nil { isShow = try await api.meta().isShow }
        return isShow == false
    }
}

/// A screen opened from the campaign works on the same one.
extension CampaignStore: Hashable {
    public nonisolated static func == (one: CampaignStore, other: CampaignStore) -> Bool { one === other }
    public nonisolated func hash(into hasher: inout Hasher) { hasher.combine(ObjectIdentifier(self)) }
}

/// A message being written. What was typed is saved in the order it was typed.
@MainActor @Observable
public final class MessageText {
    public var text: String
    /// Only of an email.
    public var subject: String
    public private(set) var isSaving = false
    private var saved: Words
    @ObservationIgnored private var last: Task<Void, any Error>?
    private let send: @MainActor (Words) async throws -> Void

    public struct Words: Equatable, Sendable {
        public let text: String
        public let subject: String
    }

    public init(text: String?, subject: String? = nil, send: @escaping @MainActor (Words) async throws -> Void) {
        let start = Words(text: text ?? "", subject: subject ?? "")
        (self.text, self.subject, saved, self.send) = (start.text, start.subject, start, send)
    }

    public var words: Words { Words(text: text, subject: subject) }
    public var isChanged: Bool { words != saved }

    /// Saves what is on the screen now, after what was being saved before.
    public func save() async throws {
        let before = last
        let mine = Task {
            _ = try? await before?.value
            let words = words
            guard words != saved else { return }
            isSaving = true
            defer { isSaving = false }
            try await send(words)
            saved = words
        }
        last = mine
        try await mine.value
    }

    /// Shows what the computer has now, like the words its model just wrote, unless the owner is writing.
    public func take(text: String?, subject: String?) {
        guard !isChanged else { return }
        saved = Words(text: text ?? "", subject: subject ?? "")
        (self.text, self.subject) = (saved.text, saved.subject)
    }
}

/// What can change about one message.
public enum RecipientChange: Sendable, Equatable {
    /// The owner's own words: the model leaves them alone from then on.
    case draft(String, subject: String?)
    case status(SendStatus, note: String? = nil)
    case accepted(email: String)
    case newsletterEmail(String)
    case noConsent

    var body: [String: JSONValue] {
        switch self {
        case .draft(let text, let subject):
            return ["draft": .text(text), "subject": subject.map(JSONValue.text) ?? .null]
        case .status(let status, let note):
            var body: [String: JSONValue] = ["status": .text(status.rawValue)]
            if let note, !note.isBlank { body["note"] = .text(String(note.trimmingCharacters(in: .whitespacesAndNewlines).prefix(300))) }
            return body
        case .accepted(let email): return ["status": .text(SendStatus.accepted.rawValue), "subscribe_email": .text(email)]
        case .newsletterEmail(let email): return ["subscribe_email": .text(email)]
        case .noConsent: return ["consent": .bool(false)]
        }
    }
}

public enum GroupMove: Sendable, Equatable {
    case draft(String)
    case status(SendStatus, note: String? = nil)

    var body: [String: JSONValue] {
        switch self {
        case .draft(let text): ["draft": .text(text)]
        case .status(let status, let note): RecipientChange.status(status, note: note).body
        }
    }
}

/// Which messages the model writes.
public enum Drafts: Sendable, Equatable {
    case all, tier(String), person(String), group(String)

    var body: [String: JSONValue] {
        switch self {
        case .all: [:]
        case .tier(let tier): ["tier": .text(tier)]
        case .person(let uid): ["uid": .text(uid)]
        case .group(let key): ["group": .text(key)]
        }
    }
}
