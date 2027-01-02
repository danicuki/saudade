import Foundation

/// The rules the owner set, each with its explanation, as the computer describes them.
public struct Preferences: Model {
    public let groups: [Group]
    public internal(set) var settings: [Setting]
    public let job: MapJob?

    public init(_ reader: Reader) {
        groups = reader["groups"]
        settings = reader["settings"]
        job = reader["running_job"]
    }

    public struct Group: Model, Identifiable, Hashable {
        public let key: String
        public let label: String
        public let help: String
        public var id: String { key }

        public init(_ reader: Reader) {
            key = reader["key"]
            label = reader["label"]
            help = reader["help"]
        }
    }

    public struct Setting: Model, Identifiable, Equatable {
        public let key: String
        public let kind: Kind
        public let group: String
        public let label: String
        public let help: String
        /// What has to be worked out again for it to show in the results.
        public let needs: ServerText?
        public let usual: JSONValue
        public internal(set) var value: JSONValue
        /// What was wrong in the file; the usual value is used.
        public let problem: ServerText?
        public let example: String
        public let choices: [Choice]
        public let low: Int?
        public let high: Int?
        public var id: String { key }

        public enum Kind: String, Sendable {
            case text, list, bool, int, choice, multi, order
        }

        public init(_ reader: Reader) {
            key = reader["key"]
            kind = Kind(rawValue: reader["kind"]) ?? .text
            group = reader["group"]
            label = reader["label"]
            help = reader["help"]
            needs = reader["apply_label"]
            usual = (reader["default"] as JSONValue?) ?? .null
            value = (reader["value"] as JSONValue?) ?? .null
            problem = reader["problem"]
            example = reader["example"]
            choices = reader["choices"]
            low = reader["low"]
            high = reader["high"]
        }

        public var isChanged: Bool { value != usual }
        public var isOn: Bool { value == .bool(true) }
        /// It lets the computer ask something of the internet, so turning it on is asked twice.
        public var goesOnline: Bool { group == "online" && kind == .bool }

        /// The chosen values, in order, with the names they have on the screen.
        public func names(_ value: JSONValue) -> [String] {
            let names = Dictionary(choices.map { ($0.value, $0.label) }) { first, _ in first }
            return value.texts.map { names[$0] ?? $0 }
        }
    }

    public struct Choice: Model, Identifiable, Hashable {
        public let value: String
        public let label: String
        public var id: String { value }

        public init(_ reader: Reader) {
            value = reader["value"]
            label = reader["label"]
        }
    }

    public func setting(_ key: String) -> Setting? { settings.first { $0.key == key } }
    public func changed(in group: Group) -> Int { settings.count { $0.group == group.key && $0.isChanged } }

    /// The groups with their preferences: the ones with these words, or only the ones the owner changed.
    public func found(_ words: String, onlyChanged: Bool) -> [(group: Group, settings: [Setting])] {
        let words = words.trimmingCharacters(in: .whitespacesAndNewlines)
        func has(_ text: String) -> Bool { words.isEmpty || !text.places(of: words).isEmpty }
        return groups.compactMap { group in
            let all = settings.filter { $0.group == group.key && (!onlyChanged || $0.isChanged) }
            let found = has(group.label) ? all : all.filter { has($0.label) || has($0.help) }
            return found.isEmpty ? nil : (group, found)
        }
    }
}

extension JSONValue {
    /// The texts of a list, or the only one.
    public var texts: [String] {
        switch self {
        case .text(let text): text.isEmpty ? [] : [text]
        case .list(let items): items.flatMap(\.texts)
        default: []
        }
    }
}

/// The preferences after one was saved, and what has to be worked out again.
public struct SavedPreferences: Model {
    public let preferences: Preferences
    public let steps: [Step]

    public init(_ reader: Reader) {
        preferences = Preferences(reader)
        steps = reader["apply_steps"]
    }

    public struct Step: Model, Identifiable, Equatable {
        public let key: String
        public let label: ServerText
        public let goesOnline: Bool
        public var id: String { key }

        public init(_ reader: Reader) {
            key = reader["step"]
            label = (reader["label"] as ServerText?) ?? .ready("")
            goesOnline = reader["online"]
        }
    }
}

/// The email addresses the computer takes as the owner's.
public struct OwnAddresses: Model {
    public let addresses: [Address]
    /// People and messages do not follow the list yet.
    public let needsApply: Bool

    public init(_ reader: Reader) {
        addresses = reader["addresses"]
        needsApply = reader["needs_apply"]
    }

    public func addresses(_ state: Address.State) -> [Address] { addresses.filter { $0.state == state } }

    public struct Address: Model, Identifiable {
        public let email: String
        public let state: State
        public let origin: String
        public let sent: Int
        public let counts: Bool
        public var id: String { email }

        public enum State: String, Sendable { case mine, review, notMine = "not_mine" }

        public init(_ reader: Reader) {
            email = reader["email"]
            state = State(rawValue: reader["state"]) ?? .review
            origin = reader["origin"]
            sent = reader["n_sent"]
            counts = reader["counts"]
        }
    }
}
