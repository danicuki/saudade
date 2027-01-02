import Foundation

/// A person's page.
public struct Person: Model, Identifiable {
    public let uid: String
    public let name: String
    public let aliases: [String]
    public let isMe: Bool
    public let kindCode: String
    public let identities: [Identity]
    public let facts: [Fact]
    public let closeness: Closeness?
    public let timeline: [[String: Int]]
    public let rhythm: Rhythm?
    public let roles: [Role]
    public let groups: [Group]
    public let mutual: [Mutual]
    public let topics: [Topic]
    public let story: Story?
    public let social: [SocialSign]
    public let reach: [Reach]
    public let merge: Merge?
    public let hasPhoto: Bool
    public let said: Said

    public var id: String { uid }
    public var isPerson: Bool { kindCode.isEmpty || kindCode == "pessoa" }
    public var band: Band { Band(code: said.circleCode) }

    public init(_ reader: Reader) {
        uid = reader["uid"]
        name = reader["name"]
        aliases = reader["aliases"]
        isMe = reader["is_me"]
        kindCode = reader["kind"]
        identities = reader["identities"]
        facts = reader["facts"]
        closeness = reader["closeness"]
        timeline = reader["timeline"]
        rhythm = reader["rhythm"]
        roles = reader["roles"]
        groups = reader["groups"]
        mutual = reader["mutual"]
        topics = reader["topics"]
        story = reader["story"]
        social = reader["social"]
        reach = reader["reach"]
        merge = reader["merge"]
        hasPhoto = reader["has_photo"]
        said = reader["web"]
    }

    /// An address, a phone or an account that is this person.
    public struct Identity: Model, Identifiable {
        public let kindCode: String
        public let value: String
        public let handle: String?
        public let first: String?
        public let last: String?
        public let received: Int
        public let sent: Int
        public let status: String?
        public let statusReason: ServerText?
        /// The state is the owner's word, not a guess.
        public let saidByOwner: Bool
        public let addedByOwner: Bool
        public var id: String { "\(kindCode) \(value)" }

        public init(_ reader: Reader) {
            kindCode = reader["kind"]
            value = reader["value"]
            handle = reader["handle"]
            first = reader["first"]
            last = reader["last"]
            received = reader["n_in"]
            sent = reader["n_out"]
            status = reader["status"]
            statusReason = reader["status_reason"]
            saidByOwner = reader["status_by_owner"]
            addedByOwner = reader["added_by_owner"]
        }
    }

    /// Something known about the person, with where it came from.
    public struct Fact: Model, Identifiable {
        public let field: String
        public let value: String
        public let source: String
        public let when: String?
        public let url: String?
        public let ref: String?
        public let verdict: String?
        public var id: String { ref ?? "\(field) \(value) \(source)" }

        public init(_ reader: Reader) {
            field = reader["field"]
            value = reader["value"]
            source = reader["source"]
            when = reader["when"]
            url = reader["url"]
            ref = reader["ref"]
            verdict = reader["verdict"]
        }
    }

    public struct Closeness: Model {
        public let today: Double?
        public let peak: Double?
        public let peakFrom: String?
        public let peakTo: String?
        public let firstDay: String?
        public let lastDay: String?
        public let days: Int

        public init(_ reader: Reader) {
            today = reader["today"]
            peak = reader["peak"]
            peakFrom = reader["peak_from"]
            peakTo = reader["peak_to"]
            firstDay = reader["first_day"]
            lastDay = reader["last_day"]
            days = reader["days"] ?? 0
        }
    }

    public struct Rhythm: Model {
        public let curve: [Point]
        public let starts: Starts?
        public let replies: Replies?

        public struct Point: Model, Identifiable {
            public let year: Int
            public let score: Double
            public var id: Int { year }

            public init(_ reader: Reader) {
                year = reader["year"]
                score = reader["score"]
            }
        }

        /// Who starts the conversations.
        public struct Starts: Model {
            public let total: Int
            public let mine: Double
            public let theirs: Double
            public let years: Int

            public init(_ reader: Reader) {
                total = reader["total"]
                mine = reader["pct_me"]
                theirs = reader["pct_them"]
                years = reader["window_years"]
            }
        }

        /// How long each one usually takes to answer, in seconds.
        public struct Replies: Model {
            public let mine: Int?
            public let theirs: Int?

            public init(_ reader: Reader) {
                mine = reader["me_sec"]
                theirs = reader["them_sec"]
            }
        }

        public init(_ reader: Reader) {
            curve = reader["curve"]
            starts = reader["initiations"]
            replies = reader["reply_time"]
        }
    }

    public struct Group: Model, Identifiable {
        public let source: String
        public let title: String?
        public let members: Int
        public let last: String?
        public var id: String { "\(source) \(title ?? "") \(members) \(last ?? "")" }

        public init(_ reader: Reader) {
            source = reader["source"]
            title = reader["title"]
            members = reader["n_members"]
            last = reader["last"]
        }
    }

    /// Somebody in the same small groups and e-mails.
    public struct Mutual: Model, Identifiable {
        public let uid: String
        public let name: String
        public let shared: Int
        public let relation: Relation?
        public var id: String { uid }

        public struct Relation: Model {
            public let label: String
            public let band: String
            public init(_ reader: Reader) {
                label = reader["label"]
                band = reader["band"]
            }
        }

        public init(_ reader: Reader) {
            uid = reader["uid"]
            name = reader["name"]
            shared = reader["n_shared"]
            relation = reader["relation"]
        }
    }

    public struct Topic: Model, Identifiable {
        public let label: String
        public let share: Double
        public let ref: String?
        public let verdict: String?
        public var id: String { ref ?? label }

        public init(_ reader: Reader) {
            label = reader["label"]
            share = reader["share"]
            ref = reader["ref"]
            verdict = reader["verdict"]
        }
    }

    /// The story of the relationship, written by the model on the computer.
    public struct Story: Model {
        public let text: String
        public let model: String?
        public let updated: String?
        /// Claims the check found no proof of: the text is not shown as fact.
        public let unproven: [String]
        /// Many sentences were taken out for lack of proof: what is left deserves care.
        public let isThin: Bool
        public let notice: ServerText?
        public let isInOtherLanguage: Bool
        public let ref: String?
        public let verdict: String?

        public init(_ reader: Reader) {
            text = reader["text"]
            model = reader["model"]
            updated = reader["updated"]
            unproven = reader["unsupported"]
            isThin = reader["low_support"] ?? false
            notice = reader["notice"]
            isInOtherLanguage = reader["other_language"] ?? false
            ref = reader["ref"]
            verdict = reader["verdict"]
        }

        public var paragraphs: [String] {
            text.components(separatedBy: "\n").map { $0.trimmingCharacters(in: .whitespaces) }.filter { !$0.isEmpty }
        }
    }

    /// Likes, comments and the like in the social networks.
    public struct SocialSign: Model, Identifiable {
        public let source: String
        public let kindCode: String
        public let count: Int
        public var id: String { "\(source) \(kindCode)" }

        public init(_ reader: Reader) {
            source = reader["source"]
            kindCode = reader["kind"]
            count = reader["n"]
        }
    }

    /// Why the addresses and accounts were put together as one person.
    public struct Merge: Model {
        public let evidence: String?
        public let identities: Int

        public init(_ reader: Reader) {
            evidence = reader["evidence"]
            identities = reader["n_identities"]
        }

        /// Joined only by a name or a guess: worth a look.
        public var isWeak: Bool { ["name", "approx", "calib", "judge"].contains(evidence ?? "") && identities > 1 }
    }
}

/// What the owner said about the person, and what the page adds for the screen.
public struct Said: Model {
    public let circleCode: String?
    public let owner: Word?
    public let keptOutByOwner: Bool
    public let keptOutByRule: Bool
    public let shutReason: ServerText?
    public let circles: [CircleTag]
    public let lists: [ListTag]
    public let life: [LifeFact]
    public let relations: Relations
    public let name: GivenName
    public let gender: Gender?
    public let place: Place?
    public let context: Context
    public let topicsInOtherLanguage: Int
    /// What the owner marked as wrong and is not among the facts any more.
    public let wrongFacts: [Person.Fact]
    public let canSplit: Bool
    /// Addresses the owner separated, and people they joined, that show after the next update of the people.
    public let pendingSplits: Int
    public let pendingJoins: [Joining]

    public var isPending: Bool { pendingSplits > 0 || !pendingJoins.isEmpty }
    public var keptOut: Bool { keptOutByOwner || keptOutByRule }

    public init(_ reader: Reader) {
        circleCode = reader["circle"]
        owner = reader["owner_said"]
        keptOutByOwner = reader["dnc"]
        keptOutByRule = reader["shut"]
        shutReason = reader["shut_reason"]
        circles = reader["circles"]
        lists = reader["lists"]
        life = reader["life"] ?? []
        relations = reader["relations"]
        name = reader["name"]
        gender = reader["gender"]
        place = reader["place"]
        context = reader["context"]
        topicsInOtherLanguage = reader["topics_other_language"]
        wrongFacts = reader["wrong_facts"]
        canSplit = reader["can_split"]
        pendingSplits = reader["pending_apart"]
        pendingJoins = reader["pending_join"]
    }

    public struct Joining: Model, Identifiable {
        public let uid: String
        public let name: String
        public var id: String { uid }

        public init(_ reader: Reader) {
            uid = reader["uid"]
            name = reader["name"]
        }
    }

    /// The owner's own roles ("atual" now, "passado" before) and note.
    public struct Word: Model {
        public let roles: [String: String]
        public let note: String
        /// "None of these roles": an answer too.
        public let none: Bool

        public init(_ reader: Reader) {
            roles = reader["roles"]
            note = reader["note"]
            none = reader["none"]
        }
    }

    /// One of the circles (groups of people who know each other) the person is in.
    public struct CircleTag: Model, Identifiable {
        public let key: String
        public let name: String?
        public let size: Int
        public var id: String { key }

        public init(_ reader: Reader) {
            key = reader["key"]
            name = reader["name"]
            size = reader["size"]
        }
    }

    public struct ListTag: Model, Identifiable {
        public let id: Int
        public let name: String
        /// In the list, out of it by the owner's word, or nothing said.
        public let member: Bool?

        public init(_ reader: Reader) {
            id = reader["id"]
            name = reader["name"]
            member = reader["member"]
        }
    }

    public struct Relations: Model {
        public let people: [Tie]

        public struct Tie: Model, Identifiable {
            public let uid: String
            public let name: String
            /// How it reads before the other's name: "spouse of".
            public let phrase: String
            /// "dono": the owner said so; "provável" and "talvez": a guess.
            public let band: String
            public var id: String { uid }
            public var isSaid: Bool { band == "dono" }

            public init(_ reader: Reader) {
                uid = reader["uid"]
                name = reader["name"]
                phrase = reader["phrase"]
                band = reader["band"]
            }
        }

        public init(_ reader: Reader) { people = reader["of"] }
    }

    public struct GivenName: Model {
        /// The name the sources give.
        public let original: String?
        public let byOwner: String?

        public init(_ reader: Reader) {
            original = reader["name_auto"]
            byOwner = reader["owner_said"]
        }
    }

    public struct Gender: Model {
        public let code: String?
        public let sure: Bool
        public let byOwner: String?
        public let hasGuess: Bool

        public init(_ reader: Reader) {
            code = reader["gender"]
            sure = reader["sure"] ?? false
            byOwner = reader["owner_said"]
            hasGuess = reader["has_auto"]
        }
    }

    public struct Place: Model {
        public let label: String?
        public let sure: Bool
        public let source: String?
        public let hasGuess: Bool

        public init(_ reader: Reader) {
            label = reader["label"]
            sure = reader["sure"] ?? false
            source = reader["source"]
            hasGuess = reader["has_auto"]
        }
    }

    public struct Context: Model {
        public let work: [Work]

        public struct Work: Model, Identifiable {
            public let origin: String
            public let title: String?
            public let org: String?
            public let when: String?
            public var id: String { "\(origin) \(title ?? "") \(org ?? "") \(when ?? "")" }

            public init(_ reader: Reader) {
                origin = reader["origin"]
                title = reader["title"]
                org = reader["org"]
                when = reader["when"]
            }
        }

        public init(_ reader: Reader) { work = reader["work"] }
    }
}

/// A dated fact the messages tell: a job, a home, a trip.
public struct LifeFact: Model, Identifiable {
    public let key: String
    public let text: String
    public let when: String
    public let kindCode: String
    public let source: String
    public let right: Bool
    public let wrong: Bool
    public let messages: Int
    public var id: String { key }

    public init(_ reader: Reader) {
        key = reader["key"]
        text = reader["text"]
        when = reader["when"]
        kindCode = reader["kind"]
        source = reader["source"]
        right = reader["right"]
        wrong = reader["wrong"]
        messages = reader["messages"]
    }
}

public struct LifeAnswer: Model {
    public let life: [LifeFact]
    public init(_ reader: Reader) { life = reader["life"] }
}

/// The latest messages with somebody.
public struct Recent: Model {
    public let total: Int
    public let items: [Item]

    public struct Item: Model {
        public let day: String
        public let channel: String
        public let fromMe: Bool
        public let subject: String?
        public let text: String?
        public let kindCode: String?
        public let seconds: Double?

        public init(_ reader: Reader) {
            day = reader["day"]
            channel = reader["channel"]
            fromMe = reader["from_me"]
            subject = reader["subject"]
            text = reader["text"]
            kindCode = reader["kind"]
            seconds = reader["seconds"]
        }
    }

    public init(_ reader: Reader) {
        total = reader["total"]
        items = reader["items"]
    }
}

/// The messages behind a dated fact.
public struct Proof: Model {
    public let messages: [Passage]

    public struct Passage: Model, Identifiable {
        public let key: String
        public let channel: String
        public let title: String?
        public let date: String?
        public let text: String
        public var id: String { key }

        public init(_ reader: Reader) {
            key = reader["key"]
            channel = reader["channel"]
            title = reader["title"]
            date = reader["date"]
            text = reader["text"]
        }
    }

    public init(_ reader: Reader) { messages = reader["messages"] }
}

extension Person {
    /// The computer leaves a fact marked as wrong among the others when the owner typed it.
    public var wrongFacts: [Fact] { said.wrongFacts + facts.filter { $0.verdict == "errado" } }
    public var wrongTopics: [Topic] { topics.filter { $0.verdict == "errado" } }
    public var wrongLife: [LifeFact] { said.life.filter(\.wrong) }
    /// How many things of the page the owner marked as wrong.
    public var markedWrong: Int { wrongFacts.count + wrongTopics.count + wrongLife.count }
}

/// How to take back a join or a separation: what the pairs of addresses were before.
public struct WayBack: Model {
    public let undo: [JSONValue]
    public init(_ reader: Reader) { undo = reader["undo"] }
}

/// The addresses of a person became the owner's.
public struct BecameMe: Model {
    public let emails: Int
    public init(_ reader: Reader) { emails = reader["emails"] }
}
