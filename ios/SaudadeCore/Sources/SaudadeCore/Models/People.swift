import Foundation

/// The five steps of closeness (docs/DESIGN.md), the same everywhere in Saudade.
public enum Band: String, Sendable, CaseIterable, Identifiable {
    case close = "proximos"
    case present = "presentes"
    case past = "passado"
    case distant = "distantes"
    case none = "fora"

    public var id: String { rawValue }

    /// The name apart from SwiftUI's own `Circle`. An unknown or missing code is "no closeness".
    public init(code: String?) { self = code.flatMap(Band.init(rawValue:)) ?? .none }
}

/// A role of a person for the owner.
public struct Role: Model, Identifiable {
    public let tag: String
    public let label: String
    public let chance: Double?
    public let when: String?
    public let source: String?
    public let reason: ServerText?

    public var id: String { tag }
    public var isPast: Bool { when == "passado" }
    /// The owner said so; anything else is a guess of the computer.
    public var isSaid: Bool { source == "owner" }

    public init(_ reader: Reader) {
        tag = reader["tag"]
        label = reader["label"]
        chance = reader["p"]
        when = reader["when"]
        source = reader["source"]
        reason = reader["reason"]
    }
}

/// The codes the page and the server use for the owner's roles, in their order.
public enum RoleCode: String, Sendable, CaseIterable, Identifiable {
    case family = "familia"
    case friend = "amigo"
    case partner = "romance"
    case business = "socio"
    case team = "equipe"
    case colleague = "colega"
    case academic = "academico"
    case deals = "negocios"
    case service = "prestador"
    case acquaintance = "conhecido"

    public var id: String { rawValue }
}

/// Where somebody lives, as a list shows it.
public struct PlaceLabel: Model {
    public let label: String?
    public let sure: Bool

    public init(_ reader: Reader) {
        label = reader["label"]
        sure = reader["sure"]
    }
}

/// Another person who may be the same one.
public struct Duplicate: Model {
    public let id: Int
    public let count: Int
    public let other: String

    public init(_ reader: Reader) {
        id = reader["id"]
        count = reader["n"]
        other = reader["other"]
    }
}

/// One person of a list.
public struct PersonRow: Model, Identifiable, Hashable {
    public let uid: String
    public let name: String
    public let hint: String
    public let today: Double?
    public let peak: Double?
    public let peakYear: String?
    public let last: String?
    public let circleCode: String?
    public internal(set) var roles: [Role]
    public internal(set) var mainRole: String?
    public let channels: [String]
    public let emailStatus: String?
    public internal(set) var notPerson: Bool
    public internal(set) var keptOut: Bool
    public internal(set) var keptOutByOwner: Bool
    public internal(set) var shutReason: ServerText?
    public let hasPhoto: Bool
    public let place: PlaceLabel?
    public let duplicate: Duplicate?

    public var id: String { uid }
    public var band: Band { Band(code: circleCode) }
    /// Kept out by a block or mute in an app, which only a newer file of that app undoes.
    public var keptOutByRule: Bool { keptOut && !keptOutByOwner }

    public init(_ reader: Reader) {
        uid = reader["uid"]
        name = reader["name"]
        hint = reader["hint"]
        today = reader["today"]
        peak = reader["peak"]
        peakYear = reader["peak_year"]
        last = reader["last"]
        circleCode = reader["circle"]
        roles = reader["roles"]
        mainRole = reader["main_role"]
        channels = reader["channels"]
        emailStatus = reader["email_status"]
        notPerson = reader["not_person"]
        keptOut = reader["dnc"]
        keptOutByOwner = reader["dnc_owner"]
        shutReason = reader["shut_reason"]
        hasPhoto = reader["has_photo"]
        place = reader["place"]
        duplicate = reader["duplicate"]
    }

    public func hash(into hasher: inout Hasher) { hasher.combine(uid) }

    /// The row after an action, with what the computer answered about this person.
    mutating func apply(_ change: PersonChange) {
        roles = change.roles ?? roles
        if change.roles != nil { mainRole = change.mainRole }
        notPerson = change.notPerson ?? notPerson
        keptOut = change.keptOut ?? keptOut
        keptOutByOwner = change.keptOutByOwner ?? keptOutByOwner
        if change.keptOut != nil { shutReason = change.shutReason }
    }
}

/// How many women, men and people of unknown gender the list has.
public struct GenderCounts: Model {
    public let women: Int
    public let men: Int
    public let unknown: Int

    public init(_ reader: Reader) {
        women = reader["f"]
        men = reader["m"]
        unknown = reader["none"]
    }
}

/// One page of the list of people.
public struct PeoplePage: Model {
    public let total: Int
    public let page: Int
    public let rows: [PersonRow]
    public let scope: String?
    public let storedOut: Int
    public let genders: GenderCounts?

    public init(_ reader: Reader) {
        total = reader["total"]
        page = reader["page"]
        rows = reader["rows"]
        scope = reader["scope"]
        storedOut = reader["stored_out"]
        genders = reader["genders"]
    }
}

/// What the list of people is asked for: the words and the filters. The codes are the server's.
public struct PeopleQuery: Hashable, Sendable {
    public var words = ""
    public var circle = ""
    public var role = ""
    public var channel = ""
    public var email = ""
    public var gender = ""
    public var layer = ""
    public var language = ""
    public var country = ""
    public var city = ""
    /// "likely": only the ones whose place is a guess.
    public var placeIs = ""
    public var list: Int?
    public var view = ""
    public var sort = Sort.closeness
    public var everyone = false

    public enum Sort: String, Sendable, CaseIterable, Identifiable {
        case closeness = "rank"
        case today
        case peak
        case last
        case name
        public var id: String { rawValue }
        var direction: String { self == .name ? "asc" : "desc" }
    }

    public init() {}

    /// The filters in use, apart from the words and the order.
    public var filterCount: Int {
        [circle, role, channel, email, gender, layer, language, country.isEmpty ? city : country, placeIs, view]
            .filter { !$0.isEmpty }.count + (list == nil ? 0 : 1) + (everyone ? 1 : 0)
    }

    /// The same search with no filters.
    public var unfiltered: PeopleQuery {
        var out = PeopleQuery()
        out.words = words
        out.sort = sort
        return out
    }

    func items(page: Int, size: Int) -> [(String, String)] {
        [("q", words.trimmingCharacters(in: .whitespacesAndNewlines)), ("circle", circle), ("role", role),
         ("channel", channel), ("email", email), ("gender", gender), ("layer", layer), ("lang", language),
         ("country", country), ("city", city), ("place_sure", placeIs), ("list", list.map(String.init) ?? ""), ("view", view),
         ("scope", everyone ? "all" : ""), ("sort", sort.rawValue), ("dir", sort.direction),
         ("page", String(page)), ("size", String(size))].filter { !$0.1.isEmpty }
    }
}

/// What changed in one person after an action.
public struct PersonChange: Model {
    public let uid: String
    public let roles: [Role]?
    public let mainRole: String?
    public let notPerson: Bool?
    public let keptOut: Bool?
    public let keptOutByOwner: Bool?
    public let shutReason: ServerText?
    public let kindCode: String?

    public init(_ reader: Reader) {
        uid = reader["uid"]
        roles = reader["roles"]
        mainRole = reader["main_role"]
        notPerson = reader["not_person"]
        keptOut = reader["dnc"]
        keptOutByOwner = reader["dnc_owner"]
        shutReason = reader["shut_reason"]
        kindCode = reader["kind"]
    }
}

/// The answer to an action on one or more people, with what takes it back.
public struct ActionResult: Model {
    public let count: Int
    public let skipped: Int
    public let updated: [PersonChange]
    public let undo: [JSONValue]

    public init(_ reader: Reader) {
        count = reader["count"]
        skipped = reader["skipped"]
        updated = reader["updated"]
        undo = reader["undo"]
    }
}

/// The countries and cities people live in, for the filter.
public struct PlaceFilters: Model {
    public let countries: [Country]

    public struct Country: Model, Identifiable, Hashable {
        public let code: String
        public let name: String
        public let count: Int
        public var id: String { code }

        public init(_ reader: Reader) {
            code = reader["country"]
            name = reader["name"]
            count = reader["count"]
        }
    }

    public init(_ reader: Reader) { countries = reader["countries"] }
}

/// What the computer offers: its channels, the languages people write in.
public struct Meta: Model {
    public let channels: [String]
    public let languages: [String]
    public let asksGender: Bool
    public let bands: Bands
    /// The computer shows invented or disguised people: nothing may be sent to them.
    public let isShow: Bool

    private struct Show: Model {
        let kind: String
        init(_ reader: Reader) { kind = reader["kind"] }
    }

    public init(_ reader: Reader) {
        isShow = (reader["demo"] as Show?) != nil
        channels = reader["channels"]
        languages = reader["person_langs"]
        asksGender = reader["gender_enabled"]
        bands = reader["circles"]
    }
}
