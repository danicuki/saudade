import Foundation

/// Somebody named in a line, to open their page.
public struct PersonLink: Model, Identifiable, Hashable {
    public let uid: String
    public let name: String
    public var id: String { uid }

    public init(uid: String, name: String) { (self.uid, self.name) = (uid, name) }

    public init(_ reader: Reader) {
        uid = reader["uid"]
        name = reader["name"]
    }
}

/// The counts of Home: who the people are and what waits for the owner.
public struct Home: Model {
    public let people: Counts
    public let pairs: Waiting
    public let uncertainRoles: Int
    public let withoutRole: WithoutRole
    public let sources: [Source]
    /// The ones that go on.
    public let campaigns: [CampaignsPage.Item]

    public struct Counts: Model {
        public let total: Int
        public let ranked: Int
        public let close: Int
        public let present: Int
        public let past: Int
        public let distant: Int

        public init(_ reader: Reader) {
            total = reader["total"]
            ranked = reader["ranked"]
            close = reader["proximos"]
            present = reader["presentes"]
            past = reader["passado"]
            distant = reader["distantes"]
        }

        public func count(_ circle: Band) -> Int {
            switch circle {
            case .close: close
            case .present: present
            case .past: past
            case .distant: distant
            case .none: 0
            }
        }
    }

    /// Pairs of people who may be the same one.
    public struct Waiting: Model {
        public let count: Int
        public init(_ reader: Reader) { count = reader["n"] }
    }

    /// The most present people nobody gave a role to.
    public struct WithoutRole: Model {
        public let count: Int
        public let people: [PersonLink]

        public init(_ reader: Reader) {
            count = reader["n"]
            people = reader["people"]
        }
    }

    private struct Campaigns: Model {
        let items: [CampaignsPage.Item]
        init(_ reader: Reader) { items = reader["items"] }
    }

    public struct Source: Model {
        public let key: String
        public init(_ reader: Reader) { key = reader["key"] }
    }

    public init(_ reader: Reader) {
        people = reader["people"]
        pairs = reader["matches"]
        uncertainRoles = reader["roles_uncertain"]
        withoutRole = reader["roles_missing"]
        sources = reader["sources"]
        campaigns = ((reader["campaigns"] as Campaigns?)?.items ?? []).filter { !$0.isOver }
    }

    /// Nothing was brought in yet: there is nobody to show.
    public var isEmpty: Bool { people.total == 0 && sources.isEmpty }
}

/// How to reach somebody: the channel, the address in it and the link that opens it.
public struct Reach: Model, Identifiable, Hashable {
    public let channel: String
    public let value: String?
    public let link: String?
    public let why: ServerText?

    public var id: String { "\(channel) \(value ?? "")" }
    public var url: URL? { link.flatMap(URL.init(string:)) }

    public init(_ reader: Reader) {
        channel = reader["channel"]
        value = reader["value"]
        link = reader["link"]
        why = reader["why"]
    }

    public func hash(into hasher: inout Hasher) { hasher.combine(id) }
}

/// Somebody who was close and went quiet.
public struct Reconnection: Model, Identifiable {
    public let uid: String
    public let name: String
    public let circleCode: String?
    public let roles: [Role]
    public let reasons: [ServerText]
    public let reach: Reach?
    public let hasPhoto: Bool
    public var id: String { uid }

    public init(_ reader: Reader) {
        uid = reader["uid"]
        name = reader["name"]
        circleCode = reader["circle"]
        roles = reader["roles"]
        reasons = reader["reasons"]
        reach = reader["reach"]
        hasPhoto = reader["has_photo"]
    }
}

public struct Reconnections: Model {
    public let items: [Reconnection]
    public init(_ reader: Reader) { items = reader["items"] }
}

/// This date in earlier years, and who usually writes around it.
public struct ThisDay: Model {
    public let day: String
    public let years: [Year]
    public let traditions: [Tradition]

    public struct Year: Model, Identifiable {
        public let year: Int
        public let yearsAgo: Int
        public let more: Int
        public let people: [Moment]
        public var id: Int { year }

        public init(_ reader: Reader) {
            year = reader["year"]
            yearsAgo = reader["years_ago"]
            more = reader["more"]
            people = reader["people"]
        }
    }

    /// A conversation of that day, with a line of what was said.
    public struct Moment: Model, Identifiable {
        public let uid: String
        public let name: String
        public let hint: String
        public let circleCode: String?
        public let hasPhoto: Bool
        public let channel: String
        public let messages: Int
        public let isFirst: Bool
        public let words: Words?
        public let thread: String?
        public let at: Int
        public var id: String { "\(uid) \(channel) \(at)" }

        public struct Words: Model {
            public let text: String
            public let mine: Bool

            public init(_ reader: Reader) {
                text = reader["text"]
                mine = reader["mine"]
            }
        }

        public init(_ reader: Reader) {
            uid = reader["uid"]
            name = reader["name"]
            hint = reader["hint"]
            circleCode = reader["circle"]
            hasPhoto = reader["has_photo"]
            channel = reader["channel"]
            messages = reader["messages"]
            isFirst = reader["first"]
            words = reader["words"]
            thread = reader["thread"]
            at = reader["at"]
        }
    }

    /// Somebody the owner usually talks with around this date.
    public struct Tradition: Model, Identifiable {
        public let uid: String
        public let name: String
        public let circleCode: String?
        public let hasPhoto: Bool
        public let seasons: Int
        public let firstYear: Int
        public let talkedThisYear: Bool
        public var id: String { uid }

        public init(_ reader: Reader) {
            uid = reader["uid"]
            name = reader["name"]
            circleCode = reader["circle"]
            hasPhoto = reader["has_photo"]
            seasons = reader["seasons"]
            firstYear = reader["first_year"]
            talkedThisYear = reader["this_year"]
        }
    }

    public init(_ reader: Reader) {
        day = reader["day"]
        years = reader["years"]
        traditions = reader["traditions"]
    }
}

/// People whose role the computer is in doubt about.
public struct UncertainRoles: Model {
    public let items: [Item]

    public struct Item: Model, Identifiable {
        public let uid: String
        public let name: String
        public let last: String?
        public let uncertain: [String]
        public let tags: [Role]
        public let hasPhoto: Bool
        public var id: String { uid }

        public init(_ reader: Reader) {
            uid = reader["uid"]
            name = reader["name"]
            last = reader["last"]
            uncertain = reader["uncertain"]
            tags = reader["tags"]
            hasPhoto = reader["has_photo"]
        }
    }

    public init(_ reader: Reader) { items = reader["items"] }
    private init(items: [Item]) { self.items = items }

    /// The same people once one was answered.
    public func without(_ uid: String) -> UncertainRoles { UncertainRoles(items: items.filter { $0.uid != uid }) }
}
