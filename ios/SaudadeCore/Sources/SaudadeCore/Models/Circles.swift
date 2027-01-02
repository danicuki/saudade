import Foundation

/// A large group of the owner's life: a community, a company, the people of a class. Apart from
/// `Circle`, which is a shape of SwiftUI.
public struct SocialCircle: Model, Identifiable {
    public let key: String
    public let name: String
    public let autoName: String
    public let isRenamed: Bool
    public let isHidden: Bool
    public let size: Int
    public let close: Int
    public let present: Int
    public let firstYear: Int?
    public let lastYear: Int?
    public let sources: [CircleSource]
    public let faces: [Someone]
    public let subs: [CircleLink]

    public var id: String { key }

    public init(_ reader: Reader) {
        key = reader["key"]
        name = reader["name"]
        autoName = reader["auto_name"]
        isRenamed = reader["renamed"]
        isHidden = reader["hidden"]
        size = reader["size"]
        close = reader["n_close"]
        present = reader["n_present"]
        firstYear = reader["first_year"]
        lastYear = reader["last_year"]
        sources = reader["sources"]
        faces = reader["faces"]
        subs = reader["subs"]
    }
}

/// How many of something in a year.
public struct YearCount: Identifiable, Equatable, Sendable {
    public let year: Int
    public let count: Int
    public var id: Int { year }

    /// From "2019" -> how many, in order, with the empty years between.
    static func row(_ years: [String: Int]) -> [YearCount] {
        let found = Dictionary(years.compactMap { key, count in Int(key).map { ($0, count) } }) { first, _ in first }
        guard let first = found.keys.min(), let last = found.keys.max() else { return [] }
        return (first...last).map { YearCount(year: $0, count: found[$0] ?? 0) }
    }
}

/// A group, a list of emails, a domain or a company that holds people of a circle.
public struct CircleSource: Model {
    public let kind: String
    public let title: String?
    /// Its people in the circle, of all its people.
    public let inside: Int
    public let count: Int
    public let first: Int?
    public let last: Int?

    public init(_ reader: Reader) {
        kind = reader["kind"]
        title = reader["title"]
        inside = reader["n_in"]
        count = reader["n"]
        first = reader["first"]
        last = reader["last"]
    }
}

/// The circle this one is part of.
public struct CircleParent: Model, Hashable {
    public let key: String
    public let name: String

    public init(_ reader: Reader) {
        key = reader["key"]
        name = reader["name"]
    }
}

/// A part of a circle: one of its groups, one of its teams.
public struct CircleLink: Model, Identifiable, Hashable {
    public let key: String
    public let name: String
    public let size: Int
    public let close: Int
    public let isHidden: Bool
    public var id: String { key }

    public init(_ reader: Reader) {
        key = reader["key"]
        name = reader["name"]
        size = reader["size"]
        close = reader["n_close"]
        isHidden = reader["hidden"]
    }
}

public struct CirclesPage: Model {
    /// Whether the computer has worked them out yet.
    public let isBuilt: Bool
    public let circles: [SocialCircle]
    public let people: Int
    public let inOtherLanguage: Int

    public init(_ reader: Reader) {
        isBuilt = reader["built"]
        circles = reader["circles"]
        people = reader["n_people"]
        inOtherLanguage = reader["n_other_language"]
    }
}

public struct CircleMember: Model, Identifiable {
    public let person: Someone
    public let last: String?
    /// The years with a conversation.
    public let years: [Int]
    /// What the owner said of this person here, if anything.
    public let said: Bool?
    public var id: String { person.uid }

    public init(_ reader: Reader) {
        person = Someone(reader)
        last = reader["last"]
        years = reader["years"]
        said = reader["said"]
    }
}

/// Somebody the owner took out of a circle, or who is more of another one.
public struct CircleNeighbour: Model, Identifiable {
    public let person: Someone
    public var id: String { person.uid }
    public init(_ reader: Reader) { person = Someone(reader) }
}

public struct CirclePage: Model {
    public let key: String
    public let name: String
    public let autoName: String
    public let isRenamed: Bool
    public let isHidden: Bool
    public let size: Int
    public let close: Int
    public let present: Int
    /// Conversations of each year, "2019" -> how many.
    public let years: [String: Int]
    public let sources: [CircleSource]
    public let sourceCount: Int
    public let members: [CircleMember]
    public let nearby: [CircleNeighbour]
    public let takenOut: [CircleNeighbour]
    public let emails: [MemberEmail]
    public let parent: CircleParent?
    public let subs: [CircleLink]

    /// The best address of somebody in the circle. Who is not to be contacted has none here.
    public struct MemberEmail: Model, Identifiable, Hashable {
        public let uid: String
        public let name: String
        public let email: String
        public var id: String { uid }

        public init(_ reader: Reader) {
            uid = reader["uid"]
            name = reader["name"]
            email = reader["email"]
        }
    }

    public init(_ reader: Reader) {
        key = reader["key"]
        name = reader["name"]
        autoName = reader["auto_name"]
        isRenamed = reader["renamed"]
        isHidden = reader["hidden"]
        size = reader["size"]
        close = reader["n_close"]
        present = reader["n_present"]
        years = reader["years"]
        sources = reader["sources"]
        sourceCount = reader["n_sources"]
        members = reader["members"]
        nearby = reader["nearby"]
        takenOut = reader["taken_out"]
        emails = reader["emails"]
        parent = reader["parent"]
        subs = reader["subs"]
    }

    /// How many talked with the owner each year, in order, with the empty years between.
    public var rhythm: [YearCount] { YearCount.row(years) }
}

/// The circles as the screen orders and searches them. The computer already sends them by presence today.
public enum CircleOrder: String, Sendable, CaseIterable, Identifiable {
    case today, size, newest, oldest
    public var id: String { rawValue }

    public func sort(_ circles: [SocialCircle]) -> [SocialCircle] {
        func by(_ before: (SocialCircle, SocialCircle) -> Bool) -> [SocialCircle] {
            circles.enumerated().sorted { one, other in
                if before(one.element, other.element) { return true }
                return !before(other.element, one.element) && one.offset < other.offset
            }.map(\.element)
        }
        return switch self {
        case .today: circles
        case .size: by { $0.size > $1.size }
        case .newest: by { ($0.lastYear ?? 0, $0.size) > ($1.lastYear ?? 0, $1.size) }
        case .oldest: by { ($0.firstYear ?? 9999, -$0.size) < ($1.firstYear ?? 9999, -$1.size) }
        }
    }
}

extension [SocialCircle] {
    /// The ones with these words in their name, their groups or their parts.
    public func holding(_ words: String) -> [SocialCircle] {
        let parts = words.split(whereSeparator: \.isWhitespace).map(String.init)
        guard !parts.isEmpty else { return self }
        return filter { circle in
            let text = ([circle.name, circle.autoName] + circle.sources.compactMap(\.title) + circle.subs.map(\.name)).joined(separator: " ")
            return parts.allSatisfy { !text.places(of: $0).isEmpty }
        }
    }
}
