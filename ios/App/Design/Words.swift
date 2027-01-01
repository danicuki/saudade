import Foundation
import SaudadeCore

/// The app's own words for the codes the computer sends. An unknown code shows as it came.
enum Words {
    /// The language of the interface, as the computer names it.
    static var language: String {
        Bundle.main.preferredLocalizations.first?.hasPrefix("pt") == true ? "pt" : "en"
    }

    static func channel(_ code: String) -> String {
        switch code {
        case "email": String(localized: "Email")
        case "phone": String(localized: "Phone")
        case "calls": String(localized: "Calls")
        default: brand(code)
        }
    }

    /// Names that are the same in every language.
    private static func brand(_ code: String) -> String {
        ["whatsapp": "WhatsApp", "signal": "Signal", "telegram": "Telegram", "linkedin": "LinkedIn", "facebook": "Facebook",
         "twitter": "Twitter/X", "instagram": "Instagram", "icq": "ICQ", "gmail": "Gmail", "github": "GitHub", "gravatar": "Gravatar"][code] ?? code
    }

    static func channelSymbol(_ code: String) -> String {
        switch code {
        case "email", "gmail": "envelope.fill"
        case "phone": "phone.fill"
        case "calls": "phone.arrow.up.right.fill"
        case "whatsapp": "message.fill"
        case "signal": "bubble.left.and.bubble.right.fill"
        case "telegram": "paperplane.fill"
        case "linkedin": "briefcase.fill"
        case "facebook": "person.2.fill"
        case "twitter": "at"
        case "instagram": "camera.fill"
        default: "text.bubble.fill"
        }
    }

    static func field(_ code: String) -> String {
        switch code {
        case "org": String(localized: "Organization")
        case "title": String(localized: "Job title")
        case "location": String(localized: "Place")
        case "birthday": String(localized: "Birthday")
        case "language": String(localized: "Language")
        case "gender": String(localized: "Gender")
        case "website": String(localized: "Website")
        case "education": String(localized: "Education")
        case "bio": String(localized: "About")
        case "name": String(localized: "Name")
        case "account": String(localized: "Account")
        default: code
        }
    }

    static func source(_ code: String) -> String {
        switch code {
        case "agenda": String(localized: "address book")
        case "signature": String(localized: "signature")
        case "phone": String(localized: "phone")
        case "model": String(localized: "model")
        case "owner": String(localized: "you")
        case "messages": String(localized: "messages")
        case "email": String(localized: "email")
        case "domain": String(localized: "domain")
        case "website": String(localized: "website")
        case "name": String(localized: "name")
        case "name_ending": String(localized: "name ending")
        case "greeting": String(localized: "greeting")
        case "kinship": String(localized: "kinship")
        default: brand(code)
        }
    }

    /// The value of a fact, when it is a code or a date.
    static func factValue(_ fact: Person.Fact) -> String {
        switch fact.field {
        case "language": language(fact.value)
        case "gender": gender(fact.value)
        case "birthday": birthday(fact.value)
        default: fact.value
        }
    }

    static func language(_ code: String) -> String {
        Locale.current.localizedString(forLanguageCode: code)?.localizedCapitalized ?? code
    }

    static func gender(_ code: String) -> String {
        switch code {
        case "f": String(localized: "Woman")
        case "m": String(localized: "Man")
        default: String(localized: "Not said")
        }
    }

    /// "1978-02-14", or "--02-14" when the year is not known.
    private static func birthday(_ text: String) -> String {
        if let day = Day(text) { return day.long }
        if text.hasPrefix("--"), let day = Day("2000" + text.dropFirst(1)) {
            return day.date.formatted(.dateTime.day().month(.wide))
        }
        return text
    }

    /// The health of an address. The colour never tells it alone.
    static func status(_ code: String) -> String {
        switch code {
        case "active": String(localized: "active")
        case "valid": String(localized: "valid")
        case "stale": String(localized: "stale")
        case "dead": String(localized: "dead")
        default: String(localized: "uncertain")
        }
    }

    static func social(_ code: String) -> String {
        switch code {
        case "friend": String(localized: "friendship")
        case "follow": String(localized: "you follow")
        case "follower": String(localized: "follows you")
        case "like": String(localized: "likes")
        case "comment": String(localized: "comments")
        case "mention": String(localized: "mentions")
        case "reply": String(localized: "replies")
        case "tag": String(localized: "photo tags")
        case "event": String(localized: "events")
        case "poke": String(localized: "pokes")
        case "endorsement": String(localized: "endorsements")
        case "block": String(localized: "you blocked them")
        case "mute": String(localized: "you muted them")
        case "not_registered": String(localized: "left Signal")
        default: code
        }
    }

    /// What put the addresses together as one person.
    static func evidence(_ code: String?) -> String {
        switch code {
        case "card": String(localized: "An address book or network card grouped them.")
        case "self": String(localized: "The person wrote their own contact.")
        case "name": String(localized: "They have the same full name.")
        case "approx": String(localized: "They have a similar name, a phone on one side and an email on the other.")
        case "calib": String(localized: "Your earlier answers point to the same person.")
        case "judge": String(localized: "The model on your computer compared them.")
        case "signature": String(localized: "The phone is written in the email signatures.")
        case "owner": String(localized: "You confirmed it.")
        default: String(localized: "They share an address or an account.")
        }
    }

    /// A claim a story may make only with proof.
    static func claim(_ code: String) -> String {
        switch code {
        case "familia": String(localized: "kinship")
        case "romance": String(localized: "a romantic relationship")
        case "socio": String(localized: "a business partnership")
        default: code
        }
    }

    static func lifeKind(_ code: String) -> String {
        switch code {
        case "work": "briefcase"
        case "study": "graduationcap"
        case "home": "house"
        case "trip": "airplane"
        case "family": "figure.2.and.child.holdinghands"
        default: "calendar"
        }
    }

    /// The name as the lists show it.
    static func name(_ name: String) -> String { name.isEmpty ? String(localized: "(unnamed)") : name }

    /// A role as a chip reads: "friend", "former colleague", "likely team".
    static func role(_ role: Role) -> String {
        let name = RoleCode(rawValue: role.tag)?.label ?? (role.label.isEmpty ? role.tag : role.label)
        let shown = role.isPast ? String(localized: "former \(name)") : name
        return role.source == "estimado" ? String(localized: "likely \(shown)") : shown
    }

    static func voice(_ seconds: Double?) -> String {
        guard let seconds else { return String(localized: "voice message") }
        return String(localized: "voice message · \(clock(seconds))")
    }

    /// "1:05", for how long a sound is.
    static func clock(_ seconds: Double) -> String {
        Duration.seconds(Int(seconds.rounded())).formatted(.time(pattern: seconds < 3600 ? .minuteSecond : .hourMinuteSecond))
    }

    /// A message that is not text.
    static func messageKind(_ code: String) -> String {
        switch code {
        case "voice", "audio": String(localized: "voice message")
        case "media": String(localized: "photo or file")
        case "sticker": String(localized: "sticker")
        case "call": String(localized: "call")
        case "contact": String(localized: "shared contact")
        case "deleted": String(localized: "deleted message")
        case "text": String(localized: "no text")
        default: String(localized: "another item")
        }
    }

    static func messageSymbol(_ code: String) -> String {
        switch code {
        case "media": "photo"
        case "sticker": "face.smiling"
        case "call": "phone"
        case "contact": "person.crop.rectangle"
        case "deleted": "trash"
        default: "paperclip"
        }
    }

    /// The name on top of a conversation.
    static func conversation(_ one: Conversation) -> String {
        if one.isGroup { return one.title.isEmpty ? String(localized: "Group without a name") : one.title }
        return name(one.title)
    }

    /// A subject without its "Re:" and "Fwd:", to tell when it changes.
    static func subject(_ text: String?) -> String {
        var text = (text ?? "").trimmingCharacters(in: .whitespaces).lowercased()
        while let mark = ["re:", "fwd:", "fw:", "enc:", "res:"].first(where: text.hasPrefix) {
            text = text.dropFirst(mark.count).trimmingCharacters(in: .whitespaces)
        }
        return text
    }

    /// "1 h 20 min", for how long an answer takes.
    static func duration(_ seconds: Int) -> String {
        let value = Duration.seconds(seconds)
        return seconds < 60
            ? value.formatted(.units(allowed: [.seconds], width: .abbreviated))
            : value.formatted(.units(allowed: [.days, .hours, .minutes], width: .abbreviated, maximumUnitCount: 2))
    }
}

extension Day {
    /// "9 March 2026", in the person's own way.
    var long: String { date.formatted(.dateTime.day().month(.wide).year()) }
    /// "9 March": the day without its year.
    var monthAndDay: String { date.formatted(.dateTime.day().month(.wide)) }

    /// "March 2026".
    var monthAndYear: String { date.formatted(.dateTime.month(.wide).year()) }

    /// As short as a line of a list needs: "today", "Tuesday", "9 Mar", "9 Mar 2019".
    func brief(_ today: Day = Day()) -> String {
        switch days(to: today) {
        case ...0: String(localized: "today")
        case 1..<7: date.formatted(.dateTime.weekday(.wide))
        default: date.formatted(year == today.year ? .dateTime.day().month(.abbreviated) : .dateTime.day().month(.abbreviated).year())
        }
    }

    /// "yesterday", "3 months ago".
    func ago(from today: Day = Day()) -> String {
        days(to: today) <= 0
            ? String(localized: "today")
            : date.formatted(.relative(presentation: .named, unitsStyle: .wide))
    }
}

extension Band {
    var title: String {
        switch self {
        case .close: String(localized: "Close")
        case .present: String(localized: "Present")
        case .past: String(localized: "Past")
        case .distant: String(localized: "Distant")
        case .none: String(localized: "No closeness")
        }
    }

    var hint: String {
        switch self {
        case .close: String(localized: "very present in your life")
        case .present: String(localized: "in regular contact")
        case .past: String(localized: "were close once, not now")
        case .distant: String(localized: "light contact over the years")
        case .none: String(localized: "no direct conversation")
        }
    }
}

extension RoleCode {
    var label: String {
        switch self {
        case .family: String(localized: "family")
        case .friend: String(localized: "friend")
        case .partner: String(localized: "partner")
        case .business: String(localized: "business partner")
        case .team: String(localized: "team")
        case .colleague: String(localized: "colleague")
        case .academic: String(localized: "academic")
        case .deals: String(localized: "business contact")
        case .service: String(localized: "service provider")
        case .acquaintance: String(localized: "acquaintance")
        }
    }

    var title: String { label.prefix(1).localizedUppercase + label.dropFirst() }
}
