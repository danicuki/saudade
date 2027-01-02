import Foundation

/// How often the answers were right, counted from what the owner marked and decided.
public struct Quality: Model {
    public let marks: Marks
    public let decisions: Decisions

    public init(_ reader: Reader) {
        marks = reader["items"]
        decisions = reader["decisions"]
    }

    public struct Marks: Model {
        public let facts: Mark
        public let topics: Mark
        public let stories: Mark
        public let suggestions: Mark

        public init(_ reader: Reader) {
            facts = reader["fact"]
            topics = reader["topic"]
            stories = reader["story"]
            suggestions = reader["suggestion"]
        }

        public var total: Int { [facts, topics, stories, suggestions].map(\.total).reduce(0, +) }
    }

    public struct Mark: Model {
        public let right: Int
        public let wrong: Int

        public init(_ reader: Reader) {
            right = reader["ok"]
            wrong = reader["errado"]
        }

        public var total: Int { right + wrong }
        /// From 0 to 1, or nil when nothing was marked.
        public var share: Double? { total == 0 ? nil : Double(right) / Double(total) }
    }

    /// Pairs of addresses the owner joined or kept apart, and people whose roles they said.
    public struct Decisions: Model {
        public let same: Int
        public let different: Int
        public let rolesConfirmed: Int
        public let rolesChanged: Int

        public init(_ reader: Reader) {
            same = reader["merges_confirmed"]
            different = reader["merges_rejected"]
            rolesConfirmed = reader["roles_confirmed"]
            rolesChanged = reader["roles_changed"]
        }
    }
}

/// Something the owner wrote about a screen. It stays on their computer, and nobody receives it.
public struct Comment: Model, Identifiable {
    public let id: Int
    public let time: Int
    public let screen: String?
    /// The person it is about.
    public let uid: String?
    public let kindCode: String
    public let text: String
    public let status: String

    public init(_ reader: Reader) {
        id = reader["id"]
        time = reader["ts"]
        screen = reader["screen"]
        uid = reader["uid"]
        kindCode = reader["kind"]
        text = reader["text"]
        status = reader["status"]
    }

    public var moment: Date { Date(timeIntervalSince1970: TimeInterval(time)) }
    public var isSettled: Bool { status == "resolvido" }

    public enum Kind: String, CaseIterable, Sendable {
        case failed = "erro", wrong = "dado errado", idea = "ideia", other = "outro"
    }

    /// The codes of the screens, the same as on the web page.
    public enum Screen: String, CaseIterable, Sendable {
        case home, people, person, ask, messages, news, rewind, review, circles, map, places, orgs, ties, list, share, sources, settings
    }
}

public struct CommentsPage: Model {
    public let items: [Comment]
    public init(_ reader: Reader) { items = reader["items"] }
}

/// A comment as it was before it was erased, to put it back.
public struct ErasedComment: Model {
    public let removed: JSONValue
    public init(_ reader: Reader) { removed = (reader["removed"] as JSONValue?) ?? .null }
}

/// A comment being written.
public struct NewComment: Sendable, Equatable {
    public static let longest = 4000

    public var text = ""
    public var kind = Comment.Kind.failed
    public var screen: Comment.Screen?
    public let person: PersonLink?
    /// Keeps whose page it is about.
    public var isAboutPerson = true

    public init(screen: Comment.Screen? = nil, person: PersonLink? = nil) { (self.screen, self.person) = (screen, person) }

    public var words: String { text.trimmingCharacters(in: .whitespacesAndNewlines) }
    /// The computer counts characters as Unicode scalars.
    public var isTooLong: Bool { words.unicodeScalars.count > Self.longest }
    public var isReady: Bool { !words.isEmpty && !isTooLong }

    var body: JSONValue {
        .object([
            "kind": .text(kind.rawValue), "text": .text(words), "screen": screen.map { .text($0.rawValue) } ?? .null,
            "uid": isAboutPerson ? person.map { .text($0.uid) } ?? .null : .null,
        ])
    }
}
