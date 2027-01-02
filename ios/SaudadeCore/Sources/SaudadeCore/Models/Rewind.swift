import Foundation

/// The owner's life told in people: each year, and who marked each time.
public struct Life: Model {
    public let first: Int
    public let last: Int
    public let years: [Year]
    public let eras: Eras
    /// People kept out of the suggestions are still named here.
    public let namesKeptOut: Bool

    public init(_ reader: Reader) {
        let span: Span = reader["span"]
        (first, last) = (span.first, span.last)
        years = reader["years"]
        eras = reader["eras"]
        namesKeptOut = reader["shows_kept_out"]
    }

    private struct Span: Model {
        let first: Int
        let last: Int
        init(_ reader: Reader) {
            first = reader["first"]
            last = reader["last"]
        }
    }

    public struct Year: Model, Identifiable {
        public let year: Int
        public let people: Int
        public let new: Int
        public let back: Int
        public var id: Int { year }
        public var known: Int { max(0, people - new) }

        public init(_ reader: Reader) {
            year = reader["year"]
            people = reader["people"]
            new = reader["new"]
            back = reader["back"]
        }
    }

    public struct Eras: Model {
        /// The most days with contact any of them had in a year: the top of every drawing.
        public let most: Int
        public let lanes: [Lane]

        public init(_ reader: Reader) {
            most = reader["max_days"]
            lanes = reader["lanes"]
        }
    }

    /// Somebody who was among the closest of some years.
    public struct Lane: Model, Identifiable {
        public let person: Someone
        public let circleCode: String?
        public let from: Int
        public let to: Int
        /// In how many years nobody was there more than they were.
        public let firstPlaces: Int
        public let years: [Presence]
        public var id: String { person.uid }

        public init(_ reader: Reader) {
            person = Someone(reader)
            circleCode = reader["circle"]
            from = reader["from"]
            to = reader["to"]
            firstPlaces = reader["first_years"]
            years = reader["years"]
        }
    }

    public struct Presence: Model {
        public let year: Int
        public let days: Int
        /// 1 to 3, or nothing in a year when others were there more.
        public let rank: Int?

        public init(_ reader: Reader) {
            year = reader["year"]
            days = reader["days"]
            rank = reader["rank"]
        }
    }
}

/// One year: its numbers, its people, who came, who came back, who was missed, and each day.
public struct LifeYear: Model {
    public let year: Int
    public let isEmpty: Bool
    /// It is not over yet.
    public let isPartial: Bool
    public let previous: Int?
    public let next: Int?
    public let totals: Totals?
    public let channels: [Channel]
    public let days: [DayCount]
    public let busiest: Busiest?
    public let streak: Streak?
    public let people: [Ranked]
    public let new: [New]
    public let newTotal: Int
    public let back: [Back]
    public let backTotal: Int
    public let missed: [Missed]
    public let missedTotal: Int

    public init(_ reader: Reader) {
        year = reader["year"]
        isEmpty = reader["empty"]
        isPartial = reader["partial"]
        previous = reader["prev"]
        next = reader["next"]
        totals = reader["totals"]
        channels = reader["channels"]
        days = (reader["days"] as [JSONValue]).compactMap(DayCount.init)
        let records: Records? = reader["records"]
        // A day with one person is like every other.
        busiest = (records?.busiest).flatMap { $0.people >= 2 ? $0 : nil }
        streak = records?.streak
        people = reader["people"]
        new = reader["new"]
        newTotal = reader["new_total"]
        back = reader["back"]
        backTotal = reader["back_total"]
        missed = reader["missed"]
        missedTotal = reader["missed_total"]
    }

    /// The last day there is something to say about: the end of the year, or today.
    public var lastDay: Int { totals?.daysInAll ?? 366 }

    public struct Totals: Model {
        public let people: Int
        public let peopleBefore: Int
        public let days: Int
        public let daysInAll: Int
        public let received: Int
        public let sent: Int
        public let calls: Int

        public init(_ reader: Reader) {
            people = reader["people"]
            peopleBefore = reader["people_prev"]
            days = reader["days"]
            daysInAll = reader["days_total"]
            received = reader["n_in"]
            sent = reader["n_out"]
            calls = reader["calls"]
        }
    }

    public struct Channel: Model, Identifiable {
        public let code: String
        public let messages: Int
        public var id: String { code }

        public init(_ reader: Reader) {
            code = reader["channel"]
            messages = reader["n"]
        }
    }

    /// How many people and messages a day had. The computer sends them as ["03-09", 4, 12].
    public struct DayCount: Sendable, Equatable {
        public let month: Int
        public let day: Int
        public let people: Int
        public let messages: Int

        /// A day without anybody.
        public init(month: Int, day: Int) { (self.month, self.day, people, messages) = (month, day, 0, 0) }

        init?(_ value: JSONValue) {
            guard case .list(let parts) = value, parts.count >= 3, case .text(let date) = parts[0], case .whole(let people) = parts[1],
                  case .whole(let messages) = parts[2] else { return nil }
            let numbers = date.split(separator: "-").compactMap { Int($0) }
            guard numbers.count == 2, (1...12).contains(numbers[0]), (1...31).contains(numbers[1]) else { return nil }
            (month, day, self.people, self.messages) = (numbers[0], numbers[1], people, messages)
        }
    }

    struct Records: Model {
        let busiest: Busiest?
        let streak: Streak?
        init(_ reader: Reader) {
            busiest = reader["busiest"]
            streak = reader["streak"]
        }
    }

    public struct Busiest: Model {
        public let day: Day?
        public let people: Int
        public init(_ reader: Reader) {
            day = Day(reader["day"])
            people = reader["people"]
        }
    }

    /// The most days in a row with the same person.
    public struct Streak: Model {
        public let person: Someone
        public let days: Int
        public let from: Day?
        public let to: Day?
        public init(_ reader: Reader) {
            person = Someone(reader)
            days = reader["days"]
            from = Day(reader["from"])
            to = Day(reader["to"])
        }
    }

    /// One of the people the owner talked with the most.
    public struct Ranked: Model, Identifiable {
        public let person: Someone
        public let circleCode: String?
        public let rank: Int
        public let move: Move
        public let days: Int
        public let messages: Int
        public let calls: Int
        public var id: String { person.uid }

        /// Where they stood the year before.
        public enum Move: Equatable, Sendable { case first, back, up(Int), down(Int), same }

        public init(_ reader: Reader) {
            person = Someone(reader)
            circleCode = reader["circle"]
            rank = reader["rank"]
            days = reader["days"]
            messages = reader["n"]
            calls = reader["calls"]
            let places = abs((reader["delta"] as Int?) ?? 0)
            move = switch reader["move"] as String {
            case "first": .first
            case "back": .back
            case "up": .up(places)
            case "down": .down(places)
            default: .same
            }
        }
    }

    public struct New: Model, Identifiable {
        public let person: Someone
        public let circleCode: String?
        public let day: Day?
        public let days: Int
        public var id: String { person.uid }

        public init(_ reader: Reader) {
            person = Someone(reader)
            circleCode = reader["circle"]
            day = Day(reader["first_day"])
            days = reader["days"]
        }
    }

    public struct Back: Model, Identifiable {
        public let person: Someone
        public let circleCode: String?
        public let day: Day?
        public let yearsOfSilence: Int
        public var id: String { person.uid }

        public init(_ reader: Reader) {
            person = Someone(reader)
            circleCode = reader["circle"]
            day = Day(reader["back_day"])
            yearsOfSilence = reader["silent_years"]
        }
    }

    /// Somebody of the three years before, and not of this one.
    public struct Missed: Model, Identifiable {
        public let person: Someone
        public let circleCode: String?
        public let last: Day?
        public let yearBack: Int?
        public var id: String { person.uid }

        public init(_ reader: Reader) {
            person = Someone(reader)
            circleCode = reader["circle"]
            last = Day(reader["last_day"])
            yearBack = reader["back_year"]
        }
    }
}

/// The days of a year on a board of twelve lines, one a month, and which one a finger touches.
public struct YearBoard: Sendable {
    public let year: Int
    private let counts: [Int: LifeYear.DayCount]
    private let most: Int
    private let lastDay: Int

    public init(_ page: LifeYear) {
        year = page.year
        counts = Dictionary(page.days.map { (Self.key($0.month, $0.day), $0) }, uniquingKeysWith: { first, _ in first })
        most = page.days.map(\.people).max() ?? 0
        lastDay = page.lastDay
    }

    private static func key(_ month: Int, _ day: Int) -> Int { month * 100 + day }

    public func length(of month: Int) -> Int {
        switch month {
        case 2: (year % 4 == 0 && year % 100 != 0) || year % 400 == 0 ? 29 : 28
        case 4, 6, 9, 11: 30
        default: 31
        }
    }

    public func count(_ month: Int, _ day: Int) -> LifeYear.DayCount? { counts[Self.key(month, day)] }

    /// 0 for a day without anybody, 4 for the fullest ones, nil for a day that is not there or did not come yet.
    public func level(_ month: Int, _ day: Int) -> Int? {
        guard (1...12).contains(month), day >= 1, day <= length(of: month) else { return nil }
        guard (1..<month).reduce(day, { $0 + length(of: $1) }) <= lastDay else { return nil }
        guard let found = count(month, day), most > 0 else { return 0 }
        return min(4, Int((4 * Double(found.people) / Double(most)).rounded(.up)))
    }
}
