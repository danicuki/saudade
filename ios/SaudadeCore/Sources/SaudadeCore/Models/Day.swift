import Foundation

/// A day as the computer writes it: "2026-03-09". It is the same day in every time zone.
public struct Day: Hashable, Sendable {
    public let year: Int
    public let month: Int
    public let day: Int

    /// The day it is at this moment in a place.
    public init(_ moment: Date = Date(), _ zone: TimeZone = .current) {
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = zone
        let parts = calendar.dateComponents([.year, .month, .day], from: moment)
        (year, month, day) = (parts.year ?? 0, parts.month ?? 1, parts.day ?? 1)
    }

    /// Reads "2026-03-09", also with an hour after it. nil for anything else.
    public init?(_ text: String?) {
        guard let parts = text?.prefix(10).split(separator: "-", omittingEmptySubsequences: false), parts.count == 3,
              let year = Int(parts[0]), let month = Int(parts[1]), let day = Int(parts[2]),
              year > 0, (1...12).contains(month), (1...31).contains(day) else { return nil }
        (self.year, self.month, self.day) = (year, month, day)
    }

    public var text: String { String(format: "%04d-%02d-%02d", year, month, day) }

    /// Noon of that day where the phone is, to write it in the person's own way.
    public var date: Date {
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = .current
        return calendar.date(from: DateComponents(year: year, month: month, day: day, hour: 12)) ?? .distantPast
    }

    /// Whole days from this one to another.
    public func days(to other: Day) -> Int { Int((other.date.timeIntervalSince(date) / 86_400).rounded()) }
}
