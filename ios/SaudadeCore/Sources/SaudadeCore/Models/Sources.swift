import Foundation

/// Where the data came from, and what the computer worked out from it.
public struct SourcesPage: Model {
    public let sources: [Source]
    public let identities: [Ways]
    public let steps: [Step]
    /// What "Update everything" runs, in order.
    public let chain: [Link]
    public let job: MapJob?

    /// The steps that take seconds or minutes, and the ones that wake up the local model.
    public var quick: [Step] { steps.filter { !$0.usesModel } }
    public var heavy: [Step] { steps.filter(\.usesModel) }
    public var late: Int { steps.count { !$0.isReady } }

    public init(_ reader: Reader) {
        sources = reader["sources"]
        identities = reader["identities"]
        steps = reader["steps"]
        chain = reader["fast_chain"]
        job = reader["running_job"]
    }

    /// An archive that was brought in.
    public struct Source: Model, Identifiable, Hashable {
        public let key: String
        public let messages: Int
        public let conversations: Int
        public let groups: Int
        public let people: Int
        /// Entries of an address book.
        public let cards: Int
        /// Likes, comments and friendships of a social network.
        public let signals: Int
        public let first: Day?
        public let last: Day?
        public let importedAt: Day?
        public let voice: Voice?
        public var id: String { key }

        /// The code of its messages in the list of messages, when it has any.
        public var channel: String? { messages > 0 ? (key == "gmail" ? "email" : key) : nil }

        public init(_ reader: Reader) {
            key = reader["key"]
            messages = reader["messages"]
            conversations = reader["threads"]
            groups = reader["groups"]
            people = reader["people"]
            cards = reader["cards"]
            signals = (reader["social_events"] as Int?) ?? 0
            first = Day(reader["first"])
            last = Day(reader["last"])
            importedAt = Day(reader["imported_at"])
            voice = reader["voice"]
        }
    }

    /// The voice messages of an archive.
    public struct Voice: Model, Hashable {
        public let messages: Int
        public let withSound: Int
        public let withoutSound: Int
        public let seconds: Int

        public init(_ reader: Reader) {
            messages = reader["messages"]
            withSound = reader["with_file"]
            withoutSound = reader["without_file"]
            seconds = reader["seconds"]
        }
    }

    /// How many ways of reaching people there are, by kind.
    public struct Ways: Model, Identifiable {
        public let kind: String
        public let count: Int
        public var id: String { kind }

        public init(_ reader: Reader) {
            kind = reader["kind"]
            count = reader["n"]
        }
    }

    /// Something the computer works out again from the archives.
    public struct Step: Model, Identifiable {
        public let key: String
        public let label: ServerText
        public let detail: ServerText?
        public let isReady: Bool
        public let usesModel: Bool
        /// It asks something of the internet, as the owner set in Preferences.
        public let goesOnline: Bool
        public let isAvailable: Bool
        /// About how long, in words.
        public let time: String?
        public let model: String?
        public var id: String { key }

        public init(_ reader: Reader) {
            key = reader["key"]
            label = (reader["label"] as ServerText?) ?? .ready("")
            detail = reader["detail"]
            isReady = reader["status"] == "ok"
            usesModel = reader["requires_confirm"]
            goesOnline = reader["online"]
            isAvailable = reader["available"]
            time = reader["estimate_label"]
            model = reader["model"]
        }
    }

    public struct Link: Model, Identifiable {
        public let key: String
        public let label: ServerText
        public let goesOnline: Bool
        public var id: String { key }

        public init(_ reader: Reader) {
            key = reader["key"]
            label = (reader["label"] as ServerText?) ?? .ready("")
            goesOnline = reader["online"]
        }
    }
}

/// How many voice messages have their words written out, and the work that writes them.
public struct VoiceStatus: Model {
    public let messages: Int
    public let written: Int
    public let pending: Int
    public let failed: Int
    public let pendingSeconds: Int
    public let engine: Engine
    public let job: Job?

    public init(_ reader: Reader) {
        messages = reader["messages"]
        written = reader["transcribed"]
        pending = reader["pending"]
        failed = reader["failed"]
        pendingSeconds = reader["pending_seconds"]
        engine = reader["engine"]
        job = reader["job"]
    }

    public struct Engine: Model {
        public let isReady: Bool
        public let model: String?
        public init(_ reader: Reader) {
            isReady = reader["ok"]
            model = reader["active_model"]
        }
    }

    public struct Job: Model {
        public let status: String
        public let isDownload: Bool
        public let done: Int
        public let total: Int?

        public var isRunning: Bool { status == "running" || status == "stopping" }
        public var isStopping: Bool { status == "stopping" }
        public var hasFailed: Bool { status == "error" }
        public var progress: Double? {
            guard let total, total > 0 else { return nil }
            return min(1, Double(done) / Double(total))
        }

        public init(_ reader: Reader) {
            status = reader["status"]
            isDownload = reader["kind"] == "voice_download"
            done = (reader["done"] as Int?) ?? 0
            total = reader["total"]
        }
    }
}
