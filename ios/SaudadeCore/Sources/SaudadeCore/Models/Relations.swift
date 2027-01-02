import Foundation

/// A word for how two people relate, with its name in the person's language.
public struct RelationWord: Model, Identifiable, Hashable {
    public let code: String
    public let label: String
    public var id: String { code }

    public init(_ reader: Reader) {
        code = reader["relation"]
        label = reader["label"]
    }

    public init(code: String, label: String) { (self.code, self.label) = (code, label) }
}

/// A word of the whole list, some with what they mean ("sharing one parent").
public struct RelationChoice: Model, Identifiable, Hashable {
    public let word: RelationWord
    public let hint: String?
    public var id: String { word.code }

    public init(_ reader: Reader) {
        word = RelationWord(reader)
        hint = reader["hint"]
    }
}

/// A question to the owner: what is `b` to `a`?
public struct RelationQuestion: Model, Identifiable {
    public let a: Side
    public let b: Side
    /// What the computer thinks, or the owner's own word when it disagrees with the logic.
    public let relation: String?
    public let label: String?
    public let chance: Double?
    public let band: String?
    public let reason: String?
    public let conflict: String?
    private let source: String?
    /// Known to be family, but not which relative.
    public let asksWhichRelative: Bool
    public let suggestions: [RelationWord]

    public struct Side: Model, Hashable {
        public let uid: String
        public let name: String
        public let hasPhoto: Bool
        public let today: Double?
        public let isMe: Bool?

        public init(_ reader: Reader) {
            uid = reader["uid"]
            name = reader["name"]
            hasPhoto = reader["has_photo"] ?? false
            today = reader["today"]
            isMe = reader["me"]
        }
    }

    public var id: String { "\(a.uid) \(b.uid)" }
    public var isSaid: Bool { band == "dono" }
    /// It follows from what the owner said of others.
    public var isDeduced: Bool { source == "dedução" }

    public init(_ reader: Reader) {
        a = reader["a"]
        b = reader["b"]
        relation = reader["relation"]
        label = reader["label"]
        chance = reader["p"]
        band = reader["band"]
        reason = reader["reason"]
        conflict = reader["conflict"]
        source = reader["source"]
        asksWhichRelative = reader["ask_kin"] ?? false
        suggestions = reader["suggest"]
    }

    /// The answers to offer first: the guess on top, when it says enough.
    public var answers: [RelationWord] {
        var out = suggestions
        if let relation, let label, !asksWhichRelative, !isSaid {
            out.removeAll { $0.code == relation }
            out.insert(RelationWord(code: relation, label: label), at: 0)
        }
        return out
    }
}

public struct RelationQuestions: Model {
    public let total: Int
    public let choices: [Group]
    public let items: [RelationQuestion]

    /// The words to choose from: family, others, none.
    public struct Group: Model, Identifiable {
        public let code: String
        public let title: String
        public let items: [RelationChoice]
        public var id: String { code }

        public init(_ reader: Reader) {
            code = reader["code"]
            title = reader["group"]
            items = reader["items"]
        }
    }

    public init(_ reader: Reader) {
        total = reader["total"]
        choices = reader["choices"]
        items = reader["items"]
    }
}

/// What follows by logic from what the owner said, for the owner to confirm.
public struct Deductions: Model {
    public let total: Int
    public let choices: [RelationQuestions.Group]
    public let items: [RelationQuestion]
    /// The owner said something that does not fit the rest.
    public let conflicts: [RelationQuestion]

    public init(_ reader: Reader) {
        total = reader["total"]
        choices = reader["choices"]
        items = reader["items"]
        conflicts = reader["conflicts"]
    }
}
