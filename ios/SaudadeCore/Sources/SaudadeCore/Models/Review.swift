import Foundation

/// One of the two people of a pair, with what tells people apart.
public struct Side: Model, Identifiable {
    public let uid: String
    public let name: String
    public let identity: Int
    public let identities: [Account]
    public let cards: [Card]
    public let work: [Said.Context.Work]
    public let first: String?
    public let last: String?
    public let emails: Int
    public let messages: Int
    public let groups: Int
    public let hasPhoto: Bool
    public var id: String { uid }

    public struct Account: Model, Identifiable {
        public let kindCode: String
        public let value: String
        public let handle: String?
        public var id: String { "\(kindCode) \(value)" }
        public init(_ reader: Reader) {
            kindCode = reader["kind"]
            value = reader["value"]
            handle = reader["handle"]
        }
    }

    /// An entry of an address book or of a network.
    public struct Card: Model {
        public let origin: String
        public let org: String
        public let title: String
        public let city: String?
        public init(_ reader: Reader) {
            origin = reader["origin"]
            org = reader["org"]
            title = reader["title"]
            city = reader["city"]
        }
    }

    public init(_ reader: Reader) {
        uid = reader["uid"]
        name = reader["name"]
        identity = reader["identity_id"]
        identities = reader["identities"]
        cards = reader["cards"]
        work = reader["work"]
        first = reader["first"]
        last = reader["last"]
        emails = reader["n_mail"]
        messages = reader["n_chat"]
        groups = reader["n_groups"]
        hasPhoto = reader["has_photo"]
    }

    public var cities: [String] { cards.compactMap(\.city).filter { !$0.isEmpty }.withoutRepeats }
    public var origins: [String] { cards.map(\.origin).withoutRepeats }
}

extension Sequence where Element: Hashable {
    public var withoutRepeats: [Element] {
        var seen = Set<Element>()
        return filter { seen.insert($0).inserted }
    }
}

/// Two people who may be one.
public struct Pair: Model, Identifiable {
    public let id: Int
    /// The chance, from 0 to 1.
    public let chance: Double
    public let a: Side
    public let b: Side
    public let facts: [ServerText]?
    /// What the computer would answer, when it is almost certain: "same" or "diff".
    public let start: String?

    public init(_ reader: Reader) {
        id = reader["id"]
        chance = reader["p"]
        a = reader["a"]
        b = reader["b"]
        facts = reader["facts"]
        start = reader["start"]
    }

    /// The two addresses compared, as an answer names them.
    var identities: JSONValue { .list([.whole(a.identity), .whole(b.identity)]) }
}

/// The pairs that wait, and how many of the other kinds of question there are.
public struct PairsPage: Model {
    public let items: [Pair]
    public let pending: Int
    /// Decisions the map does not follow yet.
    public let toApply: Int
    public let decidedToday: Int
    public let likely: Int
    public let whoIs: Groups
    public let sameName: Groups

    public struct Groups: Model {
        public let groups: Int
        public init(_ reader: Reader) { groups = reader["groups"] }
    }

    public init(_ reader: Reader) {
        items = reader["items"]
        pending = reader["pending"]
        toApply = reader["waiting"]
        decidedToday = reader["decided_today"]
        likely = reader["likely"]
        whoIs = reader["stars"]
        sameName = reader["homonyms"]
    }
}

public struct LikelyPage: Model {
    public let items: [Pair]
    public let total: Int
    public init(_ reader: Reader) {
        items = reader["items"]
        total = reader["total"]
    }
}

/// Somebody known by one name only, and the people it may be.
public struct WhoIs: Model, Identifiable {
    public let key: String
    public let person: Side
    public let candidates: [Candidate]
    public var id: String { key }

    public struct Candidate: Model, Identifiable {
        public let side: Side
        public let chance: Double
        /// The address of the first one this candidate was compared with.
        public let against: Int
        public let facts: [ServerText]
        public var id: Int { side.identity }
        public init(_ reader: Reader) {
            side = Side(reader)
            chance = reader["p"]
            against = reader["hub_identity_id"]
            facts = reader["facts"]
        }
    }

    public init(_ reader: Reader) {
        key = reader["key"]
        person = reader["hub"]
        candidates = reader["candidates"]
    }
}

public struct WhoIsPage: Model {
    public let items: [WhoIs]
    public init(_ reader: Reader) { items = reader["items"] }
}

/// Three or more entries with the same full name.
public struct SameName: Model, Identifiable {
    public let key: String
    public let name: String
    public let entries: [Side]
    public var id: String { key }
    public init(_ reader: Reader) {
        key = reader["key"]
        name = reader["name"]
        entries = reader["profiles"]
    }
}

public struct SameNamePage: Model {
    public let items: [SameName]
    public init(_ reader: Reader) { items = reader["items"] }
}

/// A person the computer put together from two parts, on little evidence.
public struct Joined: Model, Identifiable {
    public let key: String
    public let uid: String
    public let name: String
    public let evidence: String
    public let hasPhoto: Bool
    /// The owner's other answers say they are different people.
    public let isDoubtful: Bool
    public let sharedGroups: [String]
    public let first: Int
    public let second: Int
    public let a: Part
    public let b: Part
    public let candidate: Compared?
    public var id: String { key }

    public struct Part: Model {
        public let identities: [Side.Account]
        public let cards: [Side.Card]
        public let names: [String]
        public let period: Period?
        public init(_ reader: Reader) {
            identities = reader["identities"]
            cards = reader["cards"]
            names = reader["names"]
            period = reader["period"]
        }
    }

    public struct Period: Model {
        public let first: String?
        public let last: String?
        public let messages: Int
        public init(_ reader: Reader) {
            first = reader["first"]
            last = reader["last"]
            messages = reader["n"]
        }
    }

    public struct Compared: Model {
        public let chance: Double?
        public let facts: [ServerText]
        public init(_ reader: Reader) {
            chance = reader["p"]
            facts = reader["facts"]
        }
    }

    public init(_ reader: Reader) {
        key = reader["key"]
        uid = reader["uid"]
        name = reader["name"]
        evidence = reader["evidence"]
        hasPhoto = reader["has_photo"]
        isDoubtful = reader["calib_doubt"]
        sharedGroups = reader["shared_groups"]
        first = reader["ident_a"]
        second = reader["ident_b"]
        a = reader["a"]
        b = reader["b"]
        candidate = reader["candidate"]
    }
}

public struct JoinedPage: Model {
    public let items: [Joined]
    /// How many wait for each kind of evidence.
    public let bands: [String: Int]
    /// Joins of a person and a company, which the list leaves out.
    public let withCompanies: Int
    public init(_ reader: Reader) {
        items = reader["items"]
        bands = reader["bands"]
        withCompanies = reader["orgs_left_out"]
    }
}

public struct ReviewCounts: Model {
    public let pairs: Int?
    public let roles: Int
    public let joined: Int?
    public init(_ reader: Reader) {
        pairs = reader["matches"]
        roles = reader["roles"]
        joined = reader["merged"]
    }
}

/// What a decision left: how to take it back, and how many wait to be applied.
public struct Decided: Model {
    public let undo: [JSONValue]
    public let toApply: Int
    public init(_ reader: Reader) {
        undo = reader["undo"]
        toApply = reader["waiting"]
    }
}

/// A work of the computer that changes the map, such as an update.
public struct MapJob: Work {
    public let id: String
    public let status: String
    public let label: String
    public let detail: String?
    public let done: Int
    public let total: Int?
    public let error: String?
    public let result: Result?
    public let about: About?

    public struct Result: Model {
        public let message: ServerText?
        /// How many of the people asked for have a story now.
        public let stories: Int?

        public init(_ reader: Reader) {
            message = reader["message"]
            stories = reader["stories"]
        }
    }

    /// What the work is: "story", with its person, "rebuild" and others.
    public struct About: Model {
        public let kind: String?
        public let uid: String?

        public init(_ reader: Reader) {
            kind = reader["kind"]
            uid = reader["uid"]
        }
    }

    public init(_ reader: Reader) {
        id = reader["id"]
        status = reader["status"]
        label = reader["label"]
        detail = reader["detail"]
        done = reader["done"]
        total = reader["total"]
        error = reader["error"]
        result = reader["result"]
        about = reader["meta"]
    }

    public var progress: Double? {
        guard let total, total > 0 else { return nil }
        return min(1, Double(done) / Double(total))
    }
}

public struct CurrentJob: Model {
    public let job: MapJob?
    public init(_ reader: Reader) { job = reader["job"] }
}
