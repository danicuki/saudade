import Foundation

/// Something the owner wants to show to people, one personal message at a time.
public enum CampaignKind: String, CaseIterable, Identifiable, Sendable {
    case article = "artigo"
    case video
    case book = "livro"
    case event = "evento"
    case newsletter = "substack"
    case reconnect = "reconectar"

    public var id: String { rawValue }
}

/// Where a message stands, in the computer's codes.
public enum SendStatus: String, Sendable {
    case suggested = "sugerido"
    /// Put in by the owner.
    case approved = "aprovado"
    case sent = "enviado"
    case answered = "respondeu"
    /// Said yes to the newsletter.
    case accepted = "aceitou"
    case skipped = "pulado"

    public var isWaiting: Bool { self == .suggested || self == .approved }
    /// A message went out.
    public var isDone: Bool { self == .sent || self == .answered || self == .accepted }
}

/// How many emails went out today, against what is wise for one day.
public struct SendPace: Model {
    public let today: Int
    public let goal: [Int]
    /// From here on, better to go on tomorrow.
    public let hint: Int

    public init(_ reader: Reader) {
        today = reader["today"]
        goal = reader["goal"]
        hint = reader["hint"]
    }
}

public struct CampaignsPage: Model {
    public let items: [Item]
    public let pace: SendPace?
    /// People who said yes to the newsletter, in any campaign.
    public let accepted: Int

    public struct Item: Model, Identifiable, Hashable {
        public let id: Int
        public let created: Double
        public let title: String
        public let kind: String
        public let count: Int
        public let byStatus: [String: Int]
        public let drafts: Int
        public let isOver: Bool

        public init(_ reader: Reader) {
            id = reader["id"]
            created = reader["created_at"]
            title = reader["title"]
            kind = reader["kind"]
            count = reader["n"]
            byStatus = reader["by_status"]
            drafts = reader["n_drafts"]
            isOver = reader["status"] == "encerrada"
        }

        public func count(where fits: (SendStatus) -> Bool) -> Int {
            byStatus.reduce(0) { $0 + (SendStatus(rawValue: $1.key).map(fits) == true ? $1.value : 0) }
        }
    }

    public init(_ reader: Reader) {
        items = reader["items"]
        pace = reader["pace"]
        accepted = reader["accepted"]
    }
}

/// One campaign: what it is about, and who gets it.
public struct CampaignPage: Model {
    public let campaign: Campaign
    public internal(set) var people: [Recipient]
    public internal(set) var groups: [GroupDraft]
    public let tiers: [String]
    public let tierNames: [String: String]
    /// A work of this campaign that runs now.
    public let job: String?
    public let leftOut: [LeftOut]
    public let groupsLeftOut: [GroupLeftOut]
    /// How many were left out only because the tier was full.
    public let overCap: [String: Int]
    public let skipReasons: [String]
    public let pace: SendPace?

    public struct Campaign: Model {
        public let id: Int
        public let created: Double
        public let title: String
        public let kind: String
        public let url: String?
        /// The same piece by language.
        public let versions: [String: Version]

        public struct Version: Model {
            public let title: String
            public let url: String?
            public init(_ reader: Reader) {
                title = reader["title"]
                url = reader["url"]
            }
        }

        public init(_ reader: Reader) {
            id = reader["id"]
            created = reader["created_at"]
            title = reader["title"]
            kind = reader["kind"]
            url = reader["url"]
            versions = reader["versions"]
        }
    }

    /// People the choice left out, for one reason.
    public struct LeftOut: Model {
        public let reason: ServerText?
        public let people: [Name]

        public struct Name: Model, Identifiable, Hashable {
            public let uid: String
            public let name: String
            public var id: String { uid }
            public init(_ reader: Reader) {
                uid = reader["uid"]
                name = reader["name"]
            }
        }

        public init(_ reader: Reader) {
            reason = reader["reason"]
            people = reader["people"]
        }
    }

    public struct GroupLeftOut: Model {
        public let key: String
        public let app: String
        public let title: String
        public let reason: ServerText?

        public init(_ reader: Reader) {
            key = reader["key"]
            app = reader["app"]
            title = reader["title"]
            reason = reader["reason"]
        }
    }

    public init(_ reader: Reader) {
        campaign = reader["campaign"]
        people = reader["people"]
        groups = reader["groups"]
        tiers = reader["tiers"]
        tierNames = reader["tier_labels"]
        job = reader["job"]
        leftOut = reader["left_out"]
        groupsLeftOut = reader["groups_left_out"]
        overCap = reader["over_cap"]
        skipReasons = reader["skip_reasons"]
        pace = reader["pace"]
    }
}

/// Somebody who may get the message: why, by which way, and the words.
public struct Recipient: Model, Identifiable {
    public let uid: String
    public let name: String
    public let hasPhoto: Bool
    public let tier: String
    public let reasons: [ServerText]
    public let channel: String?
    public let address: String?
    /// Nil: the title of the piece, in `subjectFallback`.
    public let subject: String?
    public let subjectFallback: String
    public let draft: String?
    public let statusCode: String
    public let isEdited: Bool
    public let note: ServerText?
    /// Said yes to the newsletter, at this address when they gave one.
    public let accepted: Bool
    public let newsletterEmail: String?
    /// An address that is surely theirs, to offer for the newsletter.
    public let emailHint: String?
    /// Why nothing may be sent to them any more.
    public let excluded: ServerText?
    public let excludedCode: String?
    /// Put together only because the names match.
    public let isWeakJoin: Bool
    /// The language of the piece they get, when it has more than one.
    public let version: String?
    public let versionURL: String?
    /// Opens the message in its app, with the words where the app lets them in.
    public let link: String?
    public let gmail: String?
    public let emailStatus: String?
    /// Another campaign wrote to them this month.
    public let recent: Recent?
    /// Close enough to hear from the owner again so soon.
    public let isExempt: Bool
    /// Not in the answer to a change.
    public internal(set) var groups: [Shared]

    public var id: String { uid }
    public var status: SendStatus { SendStatus(rawValue: statusCode) ?? .suggested }
    public var isShut: Bool { excluded != nil }
    /// Worth asking before writing to them.
    public var needsRest: Bool { recent != nil && !isExempt && !status.isDone }
    /// What opens the message in another app: only an address of a kind the computer makes.
    public var way: URL? { Self.open(link) }
    public var gmailWay: URL? { Self.open(gmail) }

    private static func open(_ link: String?) -> URL? {
        guard let url = link.flatMap({ URL(string: $0) }), ["mailto", "sms", "https", "tg"].contains(url.scheme?.lowercased() ?? "") else { return nil }
        return url
    }

    /// Whether the app opens with the words already in it. The others get them by copy and paste.
    public var takesWords: Bool { ["email", "whatsapp", "sms"].contains(channel ?? "") }

    /// The newsletter is for who got a personal message before.
    public func canAccept(_ kind: String) -> Bool {
        !isShut && !accepted && kind != CampaignKind.reconnect.rawValue && (status == .sent || status == .answered)
    }

    public struct Recent: Model, Hashable {
        public let time: Double
        public let campaign: String?
        public init(_ reader: Reader) {
            time = reader["ts"]
            campaign = reader["campaign"]
        }
    }

    /// A group of the same campaign they are in.
    public struct Shared: Model, Hashable {
        public let title: String
        public let app: String
        public let statusCode: String
        public init(_ reader: Reader) {
            title = reader["title"]
            app = reader["app"]
            statusCode = reader["status"]
        }
    }

    public init(_ reader: Reader) {
        uid = reader["uid"]
        name = reader["name"]
        hasPhoto = reader["has_photo"]
        tier = reader["tier"]
        reasons = reader["reasons"]
        channel = reader["channel"]
        address = reader["address"]
        subject = reader["subject"]
        subjectFallback = reader["subject_fallback"]
        draft = reader["draft"]
        statusCode = reader["status"]
        isEdited = (reader["edited"] as Int) != 0
        note = reader["note"]
        accepted = (reader["accepted"] as Int) != 0
        newsletterEmail = reader["subscribe_email"]
        emailHint = reader["subscribe_hint"]
        excluded = reader["excluded"]
        excludedCode = reader["excluded_code"]
        isWeakJoin = reader["weak_join"]
        version = reader["version"]
        versionURL = reader["version_url"]
        link = reader["link"]
        gmail = reader["gmail"]
        emailStatus = reader["email_status"]
        recent = reader["recent"]
        isExempt = reader["exempt"]
        groups = (reader["groups"] as [Shared]?) ?? []
    }
}

/// A group chat where the piece can go once, instead of to each person in it.
public struct GroupDraft: Model, Identifiable {
    public let key: String
    public let source: String
    public let app: String
    public let title: String
    public let members: Int
    /// How many of them the piece is for.
    public let relevant: Int
    public let reasons: [ServerText]
    public let statusCode: String
    public let draft: String?
    public let isEdited: Bool
    public let note: ServerText?
    public let excluded: ServerText?

    public var id: String { key }
    public var status: SendStatus { SendStatus(rawValue: statusCode) ?? .suggested }

    public init(_ reader: Reader) {
        key = reader["key"]
        source = reader["source"]
        app = reader["app"]
        title = reader["title"]
        members = reader["n_members"]
        relevant = reader["n_relevant"]
        reasons = reader["reasons"]
        statusCode = reader["status"]
        draft = reader["draft"]
        isEdited = reader["edited"]
        note = reader["note"]
        excluded = reader["excluded"]
    }
}

/// A group after a change, and how many people's own messages it settled or brought back.
public struct GroupChange: Model {
    public let group: GroupDraft
    public let covered: Int
    public let restored: Int

    public init(_ reader: Reader) {
        group = GroupDraft(reader)
        covered = (reader["covered"] as Int?) ?? 0
        restored = (reader["restored"] as Int?) ?? 0
    }
}

/// What the owner writes to begin a campaign.
public struct NewCampaign: Equatable, Sendable {
    public var title = ""
    public var kind: CampaignKind
    public var url = ""
    public var text = ""
    /// Nil: the computer finds out.
    public var language: String?
    /// The same piece in another language.
    public var otherLanguage: String?
    public var otherTitle = ""
    public var otherURL = ""

    public init(kind: CampaignKind = .article) { self.kind = kind }

    public enum Problem: Equatable, Sendable { case noTitle, badLink, noOtherLanguage, sameLanguage }

    /// What is wrong with it, before the computer is asked.
    public var problem: Problem? {
        if title.isBlank { return .noTitle }
        if !Self.isLink(url) || !Self.isLink(otherURL) { return .badLink }
        if !otherTitle.isBlank || !otherURL.isBlank {
            guard let otherLanguage else { return .noOtherLanguage }
            if otherLanguage == language { return .sameLanguage }
        }
        return nil
    }

    /// Puts in what was read from the link, where nothing was written yet.
    public mutating func fill(_ page: LinkContent) {
        if title.isBlank { title = page.title }
        if text.isBlank { text = page.text }
        if language == nil { language = page.language }
    }

    public mutating func fillOther(_ page: LinkContent) {
        if otherTitle.isBlank { otherTitle = page.title }
        if otherLanguage == nil { otherLanguage = page.language }
    }

    /// Empty is fine: a campaign may have no link.
    private static func isLink(_ text: String) -> Bool {
        let text = text.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        return text.isEmpty || ["https://", "http://"].contains { text.hasPrefix($0) && text.count > $0.count }
    }

    var body: JSONValue {
        func clean(_ text: String) -> JSONValue { .text(text.trimmingCharacters(in: .whitespacesAndNewlines)) }
        return .object(["title": clean(title), "kind": .text(kind.rawValue), "url": clean(url), "body": clean(text),
                        "language": .text(language ?? ""), "other_language": .text(otherLanguage ?? ""),
                        "other_title": clean(otherTitle), "other_url": clean(otherURL)])
    }
}

extension String {
    var isBlank: Bool { allSatisfy(\.isWhitespace) }
}

/// A piece of the owner, read by the computer from its link.
public struct LinkContent: Model {
    public let title: String
    public let text: String
    public let language: String?
    public let site: String

    public init(_ reader: Reader) {
        title = reader["title"]
        text = reader["text"]
        language = reader["language"]
        site = reader["site"]
    }
}

public struct CreatedCampaign: Model, Hashable {
    public let id: Int
    public let job: String
    public init(_ reader: Reader) {
        id = reader["id"]
        job = reader["job"]
    }
}

/// The emails of who said yes to the newsletter, as the file it takes.
public struct NewsletterFile: Model {
    public let count: Int
    public let text: String
    public let name: String
    public let skipped: [Skipped]

    /// Said yes, but has no address to put in.
    public struct Skipped: Model {
        public let uid: String
        public let name: String
        public let reason: ServerText?
        public init(_ reader: Reader) {
            uid = reader["uid"]
            name = reader["name"]
            reason = reader["reason"]
        }
    }

    public init(_ reader: Reader) {
        count = reader["n"]
        text = reader["csv"]
        name = reader["filename"]
        skipped = reader["skipped"]
    }
}

/// How a work of a campaign ended: who was chosen, or which messages were written.
public struct CampaignOutcome: Model {
    /// Chosen, by tier; nil when it was not a choice.
    public let tiers: [String: Int]?
    public let methodCode: String?
    /// Left out only because a tier was full.
    public let overCap: Int
    /// Decided before, and not to be written to any more.
    public let skippedNow: Int
    public let topicsStale: Bool
    public let coverage: Double?
    public let groups: Groups?
    /// Written; nil when it was one message only.
    public let done: Int?
    public let skipped: Int
    public let failed: Int

    public struct Groups: Model {
        public let picked: Int
        public init(_ reader: Reader) { picked = reader["picked"] }
    }

    public init(_ reader: Reader) {
        tiers = reader["tiers"]
        methodCode = reader["method_code"]
        overCap = (reader["over_cap"] as [String: Int]?)?.values.reduce(0, +) ?? 0
        skippedNow = (reader["skipped_now"] as Int?) ?? 0
        topicsStale = (reader["topics_stale"] as Bool?) ?? false
        coverage = reader["coverage"]
        groups = reader["groups"]
        done = reader["done"]
        skipped = (reader["skipped"] as Int?) ?? 0
        failed = (reader["failed"] as Int?) ?? 0
    }

    public enum Kind: Equatable, Sendable {
        /// `hasTopics`: false when there was nothing to compare the piece with. `isPartial`: only with some messages.
        case chosen(people: Int, groups: Int, hasTopics: Bool, isPartial: Bool)
        case written(Int, failed: Int)
        case one
    }

    public var kind: Kind {
        if let tiers {
            return .chosen(people: tiers.values.reduce(0, +), groups: groups?.picked ?? 0, hasTopics: methodCode != "none",
                           isPartial: topicsStale || (coverage ?? 1) < 0.98)
        }
        if let done { return .written(done, failed: failed) }
        return .one
    }
}

public struct CampaignJob: Model {
    public let result: CampaignOutcome?
    public init(_ reader: Reader) { result = reader["result"] }
}
