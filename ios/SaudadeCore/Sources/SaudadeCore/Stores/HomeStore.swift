import Foundation
import Observation

/// Home: three answers that arrive on their own, because "who to reconnect with" weighs everybody
/// and takes longer.
@MainActor @Observable
public final class HomeStore {
    public let home = Loader<Home>()
    public let reconnections = Loader<Reconnections>()
    public let thisDay = Loader<ThisDay>()
    private let api: API
    @ObservationIgnored private var loadedDay: String?

    public init(api: API) { self.api = api }

    public func load(now: Date = Date(), zone: TimeZone = .current) async {
        let day = Self.day(now, zone)
        let minutes = zone.secondsFromGMT(for: now) / 60
        loadedDay = day
        async let counts: Void = home.load { [api] in try await api.home() }
        async let people: Void = reconnections.load { [api] in try await api.reconnections() }
        async let date: Void = thisDay.load { [api] in try await api.thisDay(day, minutesFromUTC: minutes) }
        _ = await (counts, people, date)
    }

    /// Asks when there is nothing yet, something failed, or the day turned.
    public func loadIfNeeded(now: Date = Date(), zone: TimeZone = .current) async {
        guard !home.isLoading else { return }
        let failed = home.failure != nil || reconnections.failure != nil || thisDay.failure != nil
        if home.value == nil || failed || loadedDay != Self.day(now, zone) { await load(now: now, zone: zone) }
    }

    static func day(_ date: Date, _ zone: TimeZone) -> String {
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = zone
        let parts = calendar.dateComponents([.year, .month, .day], from: date)
        return String(format: "%04d-%02d-%02d", parts.year ?? 0, parts.month ?? 0, parts.day ?? 0)
    }
}
