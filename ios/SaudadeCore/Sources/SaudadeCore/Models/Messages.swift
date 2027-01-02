import Foundation

/// The person a conversation is with.
public struct Partner: Model, Hashable {
    public let uid: String
    public let name: String
    public let circleCode: String?
    public let hasPhoto: Bool

    public var band: Band { Band(code: circleCode) }

    public init(_ reader: Reader) {
        uid = reader["uid"]
        name = reader["name"]
        circleCode = reader["circle"]
        hasPhoto = reader["has_photo"]
    }
}

/// Somebody who writes or receives; without a page of their own when nobody known has the address.
public struct Party: Model {
    public let uid: String?
    public let name: String

    public init(_ reader: Reader) {
        uid = reader["uid"]
        name = reader["name"] ?? ""
    }
}

/// One conversation of the list.
public struct ConversationRow: Model, Identifiable, Hashable {
    public let id: String
    public let source: String
    public let isGroup: Bool
    public let title: String
    public let subject: String
    public let person: Partner?
    public let others: Int
    public let count: Int
    public let lastDay: String?
    public let snippet: String
    public let snippetKind: String
    public let snippetSeconds: Double?
    public let snippetFromMe: Bool

    private struct Nobody: Model { init(_ reader: Reader) {} }

    public init(_ reader: Reader) {
        id = reader["id"]
        source = reader["source"]
        isGroup = reader["is_group"]
        title = reader["title"]
        subject = reader["subject"]
        person = reader["person"]
        let participants: [Nobody] = reader["participants"]
        others = max(0, participants.count - 1)
        count = reader["count"]
        lastDay = reader["last_day"]
        snippet = reader["snippet"]
        snippetKind = reader["snippet_kind"]
        snippetSeconds = reader["snippet_seconds"]
        snippetFromMe = reader["snippet_from_me"]
    }

    public func hash(into hasher: inout Hasher) { hasher.combine(id) }
}

/// One page of the list of conversations.
public struct ConversationsPage: Model, PageOfRows {
    public let total: Int
    public let messages: Int
    public let page: Int
    public let rows: [ConversationRow]
    /// How many messages each channel has with the other filters as they are.
    public let channels: [String: Int]
    public let voice: Voice

    public struct Voice: Model {
        public let any: Bool
        public let audio: Bool
        public init(_ reader: Reader) {
            any = reader["messages"]
            audio = reader["audio"]
        }
    }

    public init(_ reader: Reader) {
        total = reader["total"]
        messages = reader["total_messages"]
        page = reader["page"]
        rows = reader["threads"]
        channels = reader["facets"]
        voice = reader["voice"]
    }
}

/// What the list of conversations is asked for. The codes are the server's.
public struct MessagesQuery: Search {
    public var words = ""
    /// Empty: every channel.
    public var channels: Set<String> = []
    public var person: String?
    public var way = Way.both
    public var groups = Groups.with
    public var voice = Voice.all
    /// The first and last year, both included.
    public var from: Int?
    public var to: Int?
    /// One month instead of the years: "2026-03".
    public var month: String?

    public enum Way: String, Sendable, CaseIterable, Identifiable {
        case both = "", sent = "enviadas", received = "recebidas"
        public var id: String { rawValue }
    }

    public enum Groups: String, Sendable, CaseIterable, Identifiable {
        case with = "", without = "excluir", only = "so"
        public var id: String { rawValue }
    }

    public enum Voice: String, Sendable, CaseIterable, Identifiable {
        case all = "", voice = "1", audio
        public var id: String { rawValue }
    }

    public init(person: String? = nil) { self.person = person }

    /// The filters in use, apart from the words and the person.
    public var filterCount: Int {
        [!channels.isEmpty, way != .both, groups != .with, voice != .all, from != nil || to != nil].filter { $0 }.count
    }

    public func ask(_ api: API, page: Int) async throws -> ConversationsPage { try await api.conversations(self, page: page) }

    func items(page: Int, size: Int) -> [(String, String)] {
        let (words, sources) = (words.trimmingCharacters(in: .whitespacesAndNewlines).prefix(200), channels.sorted().joined(separator: ","))
        let (first, last) = (month ?? from.map { String($0) } ?? "", month ?? to.map { String($0) } ?? "")
        let all: [(String, String)] = [
            ("q", String(words)), ("source", sources), ("person", person ?? ""), ("dir", way.rawValue), ("groups", groups.rawValue),
            ("voice", voice.rawValue), ("from", first), ("to", last), ("page", String(page)), ("size", String(size))]
        return all.filter { !$0.1.isEmpty }
    }
}

/// One message of a conversation.
public struct Message: Model, Identifiable {
    public let id: Int
    /// Seconds since 1970.
    public let time: Int
    public let fromMe: Bool
    public let kindCode: String
    public let text: String
    public let attachments: Int
    /// Who wrote it, in a group.
    public let sender: Party?
    // An email
    public let subject: String?
    public let from: Address?
    public let to: [Address]?
    /// Its address in the owner's Gmail.
    public let gmail: String?
    // A voice message
    public let seconds: Double?
    public let hasFile: Bool?
    public let sound: String?
    public let transcript: String?

    public struct Address: Model {
        public let uid: String?
        public let name: String
        public let email: String
        public let isMe: Bool

        public init(_ reader: Reader) {
            uid = reader["uid"]
            name = reader["name"]
            email = reader["email"]
            isMe = reader["is_me"]
        }
    }

    public init(_ reader: Reader) {
        id = reader["id"]
        time = reader["ts"]
        fromMe = reader["from_me"]
        kindCode = reader["kind"]
        text = reader["text"]
        attachments = reader["n_att"]
        sender = reader["sender"]
        subject = reader["subject"]
        from = reader["from"]
        to = reader["to"]
        gmail = reader["gmail"]
        seconds = reader["seconds"]
        hasFile = reader["has_file"]
        sound = reader["sha256"]
        transcript = reader["transcript"]
    }

    public var moment: Date { Date(timeIntervalSince1970: TimeInterval(time)) }
    public var isVoice: Bool { kindCode == "voice" }
    /// The address of its sound, when the file came with the archive.
    public var playable: String? { hasFile == true ? sound : nil }
    var cursor: String { "\(time):\(id)" }
}

/// A part of one conversation: who it is with and the messages around a point.
public struct Conversation: Model {
    public let id: String
    public let source: String
    public let isGroup: Bool
    public let title: String
    public let subject: String
    public let person: Partner?
    public let participants: [Party]
    public let members: Int
    public let total: Int
    /// Messages of an email conversation that are with other people only.
    public let hidden: Int
    /// The months that have messages: "2026-03".
    public let months: [String]
    public let earlier: String?
    public let later: String?
    public let focus: Int?
    public let hits: [Hit]
    public let hitCount: Int
    public let messages: [Message]

    public struct Hit: Model, Identifiable {
        public let id: Int
        public let time: Int
        public init(_ reader: Reader) {
            id = reader["id"]
            time = reader["ts"]
        }
    }

    public init(_ reader: Reader) {
        id = reader["id"]
        source = reader["source"]
        isGroup = reader["is_group"]
        title = reader["title"]
        subject = reader["subject"]
        person = reader["person"]
        participants = reader["participants"]
        members = reader["n_members"]
        total = reader["total"]
        hidden = reader["hidden_other_people"]
        months = reader["months"]
        earlier = reader["prev_cursor"]
        later = reader["next_cursor"]
        focus = reader["focus_id"]
        hits = reader["matches"]
        hitCount = reader["total_matches"]
        messages = reader["messages"]
    }
}
