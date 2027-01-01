import Foundation

/// Somebody in few words, as the short lists of the computer have them.
public struct Someone: Model, Identifiable, Hashable {
    public let uid: String
    public let name: String
    public let today: Double?
    public let peak: Double?
    public let mainRole: String?
    public let keptOut: Bool
    public let hasPhoto: Bool

    public var id: String { uid }

    public init(_ reader: Reader) {
        uid = reader["uid"]
        name = reader["name"]
        today = reader["today"]
        peak = reader["peak"]
        mainRole = reader["main_role"]
        keptOut = reader["dnc"]
        hasPhoto = reader["has_photo"]
    }

    public init(_ row: PersonRow) {
        (uid, name, today, peak) = (row.uid, row.name, row.today, row.peak)
        (mainRole, keptOut, hasPhoto) = (row.mainRole, row.keptOut, row.hasPhoto)
    }
}

/// One of the owner's lists.
public struct OwnerList: Model, Identifiable, Hashable {
    public let id: Int
    public let name: String
    /// What the computer looks for to say who may belong; the name of the list when empty.
    public let words: [String]
    public let count: Int
    /// Email addresses brought in from a text: all of them, the ones nobody has, and the ones set aside.
    public let addresses: Int
    public let unmatched: Int
    public let aside: Int

    public init(_ reader: Reader) {
        id = reader["id"]
        name = reader["name"]
        words = reader["words"]
        count = reader["n"]
        addresses = reader["n_addresses"]
        unmatched = reader["n_unmatched"]
        aside = reader["n_aside"]
    }
}

public struct OwnerLists: Model {
    public let lists: [OwnerList]
    public init(_ reader: Reader) { lists = reader["lists"] }
}

/// A list and the people in it.
public struct ListPage: Model {
    public let list: OwnerList
    public let people: [PersonRow]

    public init(_ reader: Reader) {
        list = OwnerList(reader)
        people = reader["rows"]
    }
}

/// Who may belong to a list, the closest first.
public struct ListSuggestions: Model {
    public let total: Int
    public let words: [String]
    public let items: [Item]

    public struct Item: Model, Identifiable, Hashable {
        public let person: Someone
        /// How many messages have the words, which words, and the circles named by one of them.
        public let mentions: Int
        public let words: [String]
        public let circles: [String]
        public var id: String { person.uid }

        public init(_ reader: Reader) {
            person = Someone(reader)
            mentions = reader["mentions"]
            words = reader["words"]
            circles = reader["circles"]
        }
    }

    public init(_ reader: Reader) {
        total = reader["total"]
        words = reader["words"]
        items = reader["items"]
    }
}

/// The messages behind a suggestion, the newest first: only the words around the one of the list.
public struct ListEvidence: Model {
    public let total: Int
    public let items: [Item]

    public struct Item: Model {
        public let time: Double
        public let channel: String
        public let mine: Bool
        public let group: String?
        public let before: String
        public let word: String
        public let after: String

        public init(_ reader: Reader) {
            time = reader["ts"]
            channel = reader["channel"]
            mine = reader["mine"]
            group = reader["group"]
            let snippet: Snippet = reader["snippet"]
            (before, word, after) = (snippet.before, snippet.word, snippet.after)
        }
    }

    struct Snippet: Model {
        let before: String
        let word: String
        let after: String

        init(_ reader: Reader) {
            before = reader["before"]
            word = reader["word"]
            after = reader["after"]
        }
    }

    public init(_ reader: Reader) {
        total = reader["total"]
        items = reader["items"]
    }
}

/// The addresses brought into a list that nobody in the map has.
public struct LooseAddresses: Model {
    public let total: Int
    public let aside: Int
    public let items: [Item]

    public struct Item: Model, Identifiable, Hashable {
        public let address: String
        public let written: String
        /// The name written beside it in the text.
        public let hint: String
        /// An entry that has it and is not a person, or the owner.
        public let holder: Holder?
        public let candidates: [Candidate]
        /// Whether a person can have it: some are not addresses at all.
        public let canLink: Bool
        public var id: String { address }

        public init(_ reader: Reader) {
            address = reader["address"]
            written = reader["written"]
            hint = reader["hint"]
            holder = reader["holder"]
            candidates = reader["candidates"]
            canLink = reader["linkable"]
        }
    }

    public struct Holder: Model, Hashable {
        public let uid: String
        public let name: String
        public let isOwner: Bool

        public init(_ reader: Reader) {
            uid = reader["uid"]
            name = reader["name"]
            isOwner = reader["me"]
        }
    }

    public struct Candidate: Model, Identifiable, Hashable {
        public let person: Someone
        /// Why they may be the one: "file", "name" or "address".
        public let why: String
        public let email: String
        public var id: String { person.uid }

        public init(_ reader: Reader) {
            person = Someone(reader)
            why = reader["why"]
            email = reader["email"]
        }
    }

    public init(_ reader: Reader) {
        total = reader["total"]
        aside = reader["aside"]
        items = reader["items"]
    }
}

/// What the owner said of one person and a list, and what it was before.
public struct MemberChange: Model {
    public let uid: String
    public let before: Bool?

    public init(_ reader: Reader) {
        uid = reader["uid"]
        before = reader["before"]
    }
}

/// An address that became a person's.
public struct LinkedAddress: Model {
    public let email: String
    public let uid: String
    public let name: String
    public let isInList: Bool

    public init(_ reader: Reader) {
        email = reader["email"]
        uid = reader["uid"]
        name = reader["name"]
        isInList = reader["in_list"]
    }
}

/// What came of bringing addresses into a list.
public struct ImportedAddresses: Model {
    public let read: Int
    public let new: Int
    public let people: Int
    public let unmatched: Int

    public init(_ reader: Reader) {
        read = reader["read"]
        new = reader["new"]
        people = reader["people_matched"]
        unmatched = reader["unmatched"]
    }
}
