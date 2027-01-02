import Foundation

/// A company, a shop, a service: kept apart from the people.
public struct Company: Model, Identifiable, Hashable {
    public let uid: String
    public let name: String
    public let domains: [String]
    /// Messages they wrote, and the owner wrote.
    public let received: Int
    public let sent: Int
    public let first: String?
    public let last: String?
    /// Why it is not with the people, in the person's language.
    public let why: String
    /// How many of the owner's people are there.
    public let people: Int
    public let keptOut: Bool
    public var id: String { uid }

    public init(_ reader: Reader) {
        uid = reader["uid"]
        name = reader["name"]
        domains = reader["domains"]
        received = reader["n_in"]
        sent = reader["n_out"]
        first = reader["first"]
        last = reader["last"]
        why = reader["why"]
        people = reader["n_people"]
        keptOut = reader["dnc"]
    }
}

public struct CompaniesPage: Model, PageOfRows {
    public let total: Int
    public let page: Int
    public let withMessages: Int
    public let rows: [Company]

    public init(_ reader: Reader) {
        total = reader["total"]
        page = reader["page"]
        withMessages = reader["with_messages"]
        rows = reader["rows"]
    }
}

public struct CompaniesQuery: Search {
    public var words = ""
    public var sort = Sort.volume

    public enum Sort: String, CaseIterable, Sendable {
        case volume, last, name
        /// Names from A to Z, everything else from the most.
        var direction: String { self == .name ? "asc" : "desc" }
    }

    public init() {}

    public func ask(_ api: API, page: Int) async throws -> CompaniesPage { try await api.companies(self, page: page) }
}

/// One company, with its addresses and the owner's people who work there.
public struct CompanyPage: Model {
    public let company: Company
    /// "pessoa", "organizacao" or "outro" (a robot, an automatic service).
    public let kindCode: String
    public let accounts: [Account]
    public let staff: [Member]
    /// The owner said not to contact it; otherwise it may be shut for another reason.
    public let saidKeepOut: Bool
    public let shutReason: String?

    public struct Account: Model, Identifiable, Hashable {
        public let kindCode: String
        public let value: String
        public var id: String { "\(kindCode) \(value)" }

        public init(_ reader: Reader) {
            kindCode = reader["kind"]
            value = reader["value"]
        }
    }

    public struct Member: Model, Identifiable, Hashable {
        public let uid: String
        public let name: String
        public let today: Double?
        public var id: String { uid }

        public init(_ reader: Reader) {
            uid = reader["uid"]
            name = reader["name"]
            today = reader["today"]
        }
    }

    public var isPerson: Bool { kindCode == "pessoa" }
    public var isOther: Bool { kindCode == "outro" }

    public init(_ reader: Reader) {
        company = Company(reader)
        kindCode = reader["kind"]
        accounts = reader["identities"]
        staff = reader["people"]
        saidKeepOut = reader["dnc_explicit"]
        shutReason = reader["shut_reason"]
    }
}
