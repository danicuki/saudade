import Foundation

/// The start of a work on the computer: its number, to ask how it goes.
public struct Started: Model {
    public let job: String
    public init(_ reader: Reader) { job = reader["job"] }
}

/// A work the computer does in the background.
public protocol Work: Model {
    var id: String { get }
    var status: String { get }
}

extension Work {
    public var isRunning: Bool { status == "running" }
}

/// A question being answered, and its answer when it is ready.
public struct AskJob: Work {
    public let id: String
    public let status: String
    public let done: Int
    public let total: Int?
    public let detail: String?
    public let error: String?
    public let answer: Answer?

    public init(_ reader: Reader) {
        id = reader["id"]
        status = reader["status"]
        done = reader["done"]
        total = reader["total"]
        detail = reader["detail"]
        error = reader["error"]
        answer = reader["result"]
    }
}

/// An answer, with the messages it rests on.
public struct Answer: Model {
    public let question: String
    /// "estrutural": counted in the archive; "busca": a search the model read; "pesquisa": many of them.
    public let route: String
    public let found: Bool
    public let text: String
    public let person: About?
    public let period: Period?
    public let citations: [Citation]
    public let consulted: [Consulted]
    public let people: [Found]
    public let mentioned: [Party]
    public let data: Details
    public let table: Table?
    public let notes: [Note]
    public let model: String?
    public let plannedBy: String?
    public let seconds: Double
    public let steps: [String]
    public let needsIndex: Bool
    public internal(set) var verdict: Verdict?
    public let verdictId: String?

    /// Who the question was read as being about.
    public struct About: Model {
        public let uid: String
        public let name: String
        /// Why this one, when the question said only a first name.
        public let note: String?
        public init(_ reader: Reader) {
            uid = reader["uid"]
            name = reader["name"]
            note = reader["note"]
        }
    }

    public struct Period: Model {
        public let label: String
        public init(_ reader: Reader) { label = reader["label"] }
    }

    public struct Note: Model {
        public let kindCode: String
        public let text: String
        public init(_ reader: Reader) {
            kindCode = reader["kind"]
            text = reader["text"]
        }
    }

    /// Somebody in the answer, with what was counted or the words that show why.
    public struct Found: Model, Identifiable {
        public let uid: String
        public let name: String
        public let detail: String?
        public let isFirst: Bool?
        public let citation: Int?
        public let quote: String?
        public var id: String { uid }
        public init(_ reader: Reader) {
            uid = reader["uid"]
            name = reader["name"]
            detail = reader["detail"]
            isFirst = reader["lead"]
            citation = reader["cite"]
            quote = reader["quote"]
        }
    }

    /// A passage the model read and did not need.
    public struct Consulted: Model, Identifiable {
        public let key: String
        public let channel: String
        public let date: String
        public let title: String?
        public var id: String { key }
        public init(_ reader: Reader) {
            key = reader["key"]
            channel = reader["channel"]
            date = reader["date"]
            title = reader["title"]
        }
    }

    public struct Details: Model {
        public let intent: String?
        /// How many people only wrote about the subject.
        public let mentioned: Int?
        public let path: [Step]?
        public let read: Int?
        public init(_ reader: Reader) {
            intent = reader["intent"]
            mentioned = reader["mentioned"]
            path = reader["path"]
            read = reader["read"]
        }
    }

    /// One search of a research in depth.
    public struct Step: Model {
        public let text: String
        public let asked: Bool
        public let found: Int
        public let years: String?
        public init(_ reader: Reader) {
            text = reader["text"]
            asked = reader["asked"]
            found = reader["found"]
            years = reader["years"]
        }
    }

    public struct Table: Model {
        public let total: Int
        public let rows: [Row]

        public struct Row: Model, Identifiable {
            public let uid: String
            public let name: String
            public let email: String?
            public let emailStatus: String
            public let sent: Int
            public let received: Int
            public let last: String?
            public let circleCode: String?
            /// Why they must not be contacted.
            public let keptOut: ServerText?
            public var id: String { uid }
            public init(_ reader: Reader) {
                uid = reader["uid"]
                name = reader["name"]
                email = reader["email"]
                emailStatus = reader["email_status"]
                sent = reader["sent"]
                received = reader["received"]
                last = reader["last"]
                circleCode = reader["circle"]
                keptOut = reader["dnc_msg"]
            }
        }

        public init(_ reader: Reader) {
            total = reader["total"]
            rows = reader["rows"]
        }

        /// The addresses to copy: nobody who must not be contacted.
        public var addresses: [String] { rows.filter { $0.keptOut == nil }.compactMap(\.email) }
    }

    public struct Verdict: Model {
        public let id: String
        public let code: String?
        public let expected: String?
        public init(_ reader: Reader) {
            id = reader["id"]
            code = reader["verdict"]
            expected = reader["expected"]
        }
        public var isRight: Bool? { code == "ok" ? true : code == "errado" ? false : nil }
    }

    public init(_ reader: Reader) {
        question = reader["question"]
        route = reader["route"]
        found = reader["found"]
        text = reader["answer"]
        person = reader["person"]
        period = reader["period"]
        citations = reader["citations"]
        consulted = reader["consulted"]
        people = reader["people"]
        mentioned = reader["mentioned"] ?? []
        data = reader["data"]
        table = reader["table"]
        notes = reader["notes"]
        model = reader["model"]
        plannedBy = reader["planned_by"]
        seconds = reader["seconds"]
        steps = reader["steps"]
        needsIndex = reader["needs_index"] ?? false
        verdict = reader["verdict"]
        verdictId = reader["verdict_id"]
    }

    /// The answer without its notes, which the screen shows apart.
    public var body: String {
        notes.reduce(text) { $0.replacingOccurrences(of: $1.text, with: "") }.trimmingCharacters(in: .whitespacesAndNewlines)
    }

    public var isResearch: Bool { route == "pesquisa" }
    /// One search answered it: many searches may find more.
    public var canGoDeeper: Bool { route == "busca" && !needsIndex && data.intent != "subject_people" && !steps.contains("model_failed") }
}

/// A piece of a conversation an answer rests on.
public struct Citation: Model, Identifiable {
    public let key: String
    public let number: Int
    public let kindCode: String
    public let channel: String
    public let date: String
    public let end: String?
    public let time: Int
    public let title: String?
    public let people: [Party]
    public let text: String

    public var id: String { key }
    public var isGroup: Bool { kindCode == "group" }

    public init(_ reader: Reader) {
        key = reader["key"]
        number = reader["n"]
        kindCode = reader["kind"]
        channel = reader["channel"]
        date = reader["date"]
        end = reader["end"]
        time = reader["ts"]
        title = reader["title"]
        people = reader["people"]
        text = reader["text"]
    }
}

/// Whether the computer can search what was written, and how far its index is.
public struct MemoryStatus: Model {
    public let isIndexed: Bool
    public let passages: Int
    public let indexedOn: String?
    /// Passages the search by meaning covers.
    public let withMeaning: Int
    public let meaningModel: String
    public let hasModel: Bool?
    public let modelRuns: Bool?
    public let secondsLeft: Double?
    public let job: IndexJob?

    public init(_ reader: Reader) {
        isIndexed = reader["indexed"]
        passages = reader["passages"]
        indexedOn = reader["indexed_at"]
        withMeaning = reader["vectors_ready"]
        meaningModel = reader["vector_model"]
        hasModel = reader["vector_model_installed"]
        modelRuns = reader["ollama_running"]
        secondsLeft = reader["eta_seconds"]
        job = reader["job"]
    }

    public var hasAllMeaning: Bool { passages > 0 && withMeaning >= passages }
}

/// The building of the search index.
public struct IndexJob: Work {
    public let id: String
    public let status: String
    public let detail: String?
    public let error: String?
    public let meta: Meta

    public struct Meta: Model {
        public let kindCode: String?
        public let vectors: Bool?
        public let total: Int?
        public let ready: Int?
        public let secondsLeft: Double?
        public let isStopping: Bool?
        public init(_ reader: Reader) {
            kindCode = reader["kind"]
            vectors = reader["vectors"]
            total = reader["passages_total"]
            ready = reader["vectors_ready"]
            secondsLeft = reader["eta_seconds"]
            isStopping = reader["stopping"]
        }
    }

    public init(_ reader: Reader) {
        id = reader["id"]
        status = reader["status"]
        detail = reader["detail"]
        error = reader["error"]
        meta = reader["meta"]
    }

    /// From 0 to 1, while the meaning of the passages is being read.
    public var progress: Double? {
        guard let total = meta.total, total > 0, let ready = meta.ready else { return nil }
        return min(1, Double(ready) / Double(total))
    }
}

/// A question whose answer the owner called right or wrong.
public struct MarkedQuestion: Model, Identifiable, Hashable {
    public let id: String
    public let question: String
    public let uid: String?
    public let personName: String?
    public let groups: Bool
    public let route: String
    public let verdict: String
    public let expected: String?

    public var isRight: Bool { verdict == "ok" }

    public init(_ reader: Reader) {
        id = reader["id"]
        question = reader["question"]
        uid = reader["uid"]
        personName = reader["person_name"]
        groups = reader["groups"]
        route = reader["route"]
        verdict = reader["verdict"]
        expected = reader["expected"]
    }
}

public struct MarkedQuestions: Model {
    public let marked: [MarkedQuestion]
    public let counts: Counts

    public struct Counts: Model {
        public let right: Int
        public let wrong: Int
        public init(_ reader: Reader) {
            right = reader["ok"]
            wrong = reader["errado"]
        }
    }

    public init(_ reader: Reader) {
        marked = reader["verdicts"]
        counts = reader["counts"]
    }
}
