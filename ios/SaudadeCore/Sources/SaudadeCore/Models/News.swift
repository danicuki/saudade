import Foundation

/// Since when the owner wants to know what is new.
public enum NewsPeriod: String, CaseIterable, Identifiable, Sendable {
    case lastVisit = "visita"
    case week = "7d"
    case month = "30d"
    case season = "90d"
    public var id: String { rawValue }
}

/// Who appeared and which conversations moved in a period.
public struct News: Model {
    /// The moment of this answer: what came until here is seen when the owner leaves.
    public let now: Int
    public let since: Day?
    public let isFirstVisit: Bool
    public internal(set) var people: Part<NewPerson>
    public internal(set) var conversations: Part<Moved>
    public internal(set) var groups: Part<MovedGroup>

    public var isEmpty: Bool { people.total + conversations.total + groups.total == 0 }

    public init(_ reader: Reader) {
        now = reader["now"]
        since = Day(reader["since_day"])
        isFirstVisit = reader["first_visit"]
        people = reader["new_people"]
        conversations = reader["conversations"]
        groups = reader["groups"]
    }

    /// The first ones of a long list, and how many there are.
    public struct Part<Item: Model & Identifiable>: Model {
        public internal(set) var items: [Item]
        public internal(set) var total: Int

        public var hasMore: Bool { items.count < total }

        public init(_ reader: Reader) {
            items = reader["items"]
            total = reader["total"]
        }

        mutating func add(_ more: Part<Item>) {
            let known = Set(items.map(\.id))
            items += more.items.filter { !known.contains($0.id) }
            // Nothing new came: there is no more, whatever the count says.
            total = more.items.isEmpty ? items.count : more.total
        }
    }
}

public struct NewPerson: Model, Identifiable {
    public let person: Someone
    public let circleCode: String?
    /// True: you two talked for the first time. False: they came with an archive.
    public let hasTalked: Bool
    public let sources: [String]
    public let channels: [String]
    public let messages: Int
    public let day: Day?
    public var id: String { person.uid }

    public init(_ reader: Reader) {
        person = Someone(reader)
        circleCode = reader["circle"]
        hasTalked = reader["proof"] == "conversa"
        sources = reader["sources"]
        channels = reader["channels"]
        messages = reader["messages"]
        day = Day(reader["day"])
    }
}

/// Somebody the owner talked with in the period.
public struct Moved: Model, Identifiable {
    public let person: Someone
    public let circleCode: String?
    public let messages: Int
    public let channels: [Channel]
    public let day: Day?
    /// Whole years without a word before this.
    public let yearsOfSilence: Int?
    public var id: String { person.uid }

    public struct Channel: Model {
        public let code: String
        public init(_ reader: Reader) { code = reader["channel"] }
    }

    public init(_ reader: Reader) {
        person = Someone(reader)
        circleCode = reader["circle"]
        messages = reader["messages"]
        channels = reader["channels"]
        day = Day(reader["last_day"])
        yearsOfSilence = reader["silence_years"]
    }
}

public struct MovedGroup: Model, Identifiable {
    public let id: String
    public let title: String
    public let channel: String
    public let messages: Int
    public let day: Day?

    public init(_ reader: Reader) {
        id = reader["thread_id"]
        title = reader["title"]
        channel = reader["channel"]
        messages = reader["messages"]
        day = Day(reader["last_day"])
    }
}

/// What was seen until before the owner said so now.
public struct SeenChange: Model {
    public let before: Int?
    public init(_ reader: Reader) { before = reader["previous_seen"] }
}
