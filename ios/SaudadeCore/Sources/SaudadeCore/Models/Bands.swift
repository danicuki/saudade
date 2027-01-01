import Foundation

/// From how much closeness each step starts. The owner can change it, so the computer says it.
public struct Bands: Model {
    public let close: Double
    public let present: Double
    public let pastPeak: Double

    /// The ones of a new installation, until the computer answers.
    public static let usual = Bands(close: 20, present: 8, pastPeak: 12)

    public init(close: Double, present: Double, pastPeak: Double) {
        (self.close, self.present, self.pastPeak) = (close, present, pastPeak)
    }

    public init(_ reader: Reader) {
        close = reader["close"]
        present = reader["present"]
        pastPeak = reader["past_peak"]
    }

    public func band(today: Double?, peak: Double?) -> Band {
        let wasClose = (peak ?? 0) >= pastPeak
        guard let today else { return peak != nil && wasClose ? .past : .none }
        if today >= close { return .close }
        if today >= present { return .present }
        return wasClose ? .past : .distant
    }

    public func band(_ person: Someone) -> Band { band(today: person.today, peak: person.peak) }
}

/// Everybody with a closeness, as dots in rings: the nearer the middle, the more present today.
public struct ClosenessMap: Model {
    public let points: [Line]
    public let bands: Bands

    public init(_ reader: Reader) {
        points = reader["points"]
        bands = reader["circles"]
    }

    /// A person as the computer sends thousands of them: uid, name, today, peak, year of the peak, role, topics.
    public struct Line: Readable, Equatable {
        let uid: String
        let name: String
        let today: Double
        let peak: Double
        let year: String
        let role: String?

        public static var kind: String { "list" }
        public static func describeInside(_ reader: Reader) { JSONValue.describe(reader, "[]", optional: true) }

        public init(from decoder: any Decoder) throws {
            var line = try decoder.unkeyedContainer()
            uid = try line.decode(String.self)
            name = try line.decodeIfPresent(String.self) ?? ""
            today = try line.decodeIfPresent(Double.self) ?? 0
            peak = try line.decodeIfPresent(Double.self) ?? 0
            year = try line.decodeIfPresent(String.self) ?? ""
            role = try line.decodeIfPresent(String.self)
        }
    }

    public struct Dot: Identifiable, Sendable, Hashable {
        public let uid: String
        public let name: String
        public let today: Double
        public let peak: Double
        public let peakYear: String
        public let role: RoleCode?
        public let band: Band
        /// Where it is, from -1 to 1 each way, with the middle at 0.
        public fileprivate(set) var x = 0.0
        public fileprivate(set) var y = 0.0
        public var id: String { uid }
    }

    /// A slice of the rings, for the people of one role: where it starts and ends, in radians.
    public struct Sector: Sendable, Equatable {
        public let role: RoleCode?
        public let count: Int
        public let start: Double
        public let end: Double
    }

    /// From the middle outwards.
    public static let rings: [(band: Band, from: Double, to: Double)] = [(.close, 0, 0.2), (.present, 0.2, 0.42), (.past, 0.42, 0.62), (.distant, 0.62, 1)]

    private var people: [Dot] {
        points.map { line in
            Dot(uid: line.uid, name: line.name, today: line.today, peak: line.peak, peakYear: line.year,
                role: line.role.map { RoleCode(rawValue: $0) ?? .acquaintance }, band: bands.band(today: line.today, peak: line.peak))
        }
    }

    /// The dots in their places, and the slices of the roles. The same person is always in the same place.
    public func draw(withoutRole: Bool = true) -> (dots: [Dot], sectors: [Sector]) {
        let people = people.filter { withoutRole || $0.role != nil }
        let count = Dictionary(grouping: people, by: \.role).mapValues(\.count)
        // A role with a dozen people still gets room next to one with thousands.
        let order = (RoleCode.mapOrder.map(Optional.some) + [nil]).filter { count[$0] != nil }
        let soft = order.map { pow(Double(count[$0] ?? 0), 0.4) }
        let weights = soft.map { max(0.05, $0 / max(soft.reduce(0, +), .leastNonzeroMagnitude)) }
        let whole = max(weights.reduce(0, +), .leastNonzeroMagnitude)
        // The people without a role are at the foot.
        var start = -1.5 * Double.pi + (order.last == .some(nil) ? Double.pi * (weights.last ?? 0) / whole : 0)
        var sectors: [Sector] = []
        for (role, weight) in zip(order, weights) {
            let end = start + 2 * .pi * weight / whole
            sectors.append(Sector(role: role, count: count[role] ?? 0, start: start, end: end))
            start = end
        }
        let slice = Dictionary(uniqueKeysWithValues: sectors.map { ($0.role, $0) })
        var dots: [Dot] = []
        for ring in Self.rings {
            func weight(_ dot: Dot) -> Double { ring.band == .past ? dot.peak : max(dot.today, dot.peak * 0.6) }
            let inside = people.filter { $0.band == ring.band }.sorted { (weight($0), $0.uid) > (weight($1), $1.uid) }
            for (place, dot) in inside.enumerated() {
                guard let sector = slice[dot.role] else { continue }
                let part = (Double(place) + 0.5) / Double(inside.count)
                // As many dots for each piece of the ring, near its middle and near its edge.
                let radius = (ring.from * ring.from + part * (ring.to * ring.to - ring.from * ring.from)).squareRoot() * 0.97 + 0.015
                let span = sector.end - sector.start
                let edge = min(0.04, span * 0.12)
                let angle = sector.start + edge + Self.chance(dot.uid) * max(0, span - 2 * edge)
                var placed = dot
                (placed.x, placed.y) = (radius * cos(angle), radius * sin(angle))
                dots.append(placed)
            }
        }
        return (dots, sectors)
    }

    /// A number from 0 to 1 that is always the same for a text (FNV-1a), as on the web page.
    static func chance(_ text: String) -> Double {
        var hash: UInt32 = 2_166_136_261
        for letter in text.utf16 { hash = (hash ^ UInt32(letter)) &* 16_777_619 }
        return Double(hash % 100_000) / 100_000
    }
}

extension RoleCode {
    /// The order of the roles around the map.
    public static let mapOrder: [RoleCode] = [.family, .partner, .friend, .business, .team, .colleague, .academic, .deals, .service, .acquaintance]
}
