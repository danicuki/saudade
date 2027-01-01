import Foundation

/// Where people live: how many in each country and city.
public struct PlacesPage: Model {
    public let people: Int
    public let placed: Int
    public let likely: Int
    public let unknown: Int
    public let countries: [Country]
    public let cities: [City]

    public struct Country: Model, Identifiable, Hashable {
        public let code: String
        public let name: String
        public let count: Int
        public let likely: Int
        public var id: String { code }

        public init(_ reader: Reader) {
            code = reader["country"]
            name = reader["name"]
            count = reader["count"]
            likely = reader["likely"]
        }
    }

    public struct City: Model, Identifiable, Hashable {
        public let country: String
        /// Its name in the filter of people; `label` is the one to show.
        public let code: String
        public let label: String
        public let count: Int
        public let likely: Int
        public let latitude: Double
        public let longitude: Double
        public var id: String { "\(country) \(code)" }

        public init(_ reader: Reader) {
            country = reader["country"]
            code = reader["city"]
            label = reader["label"]
            count = reader["count"]
            likely = reader["likely"]
            latitude = reader["lat"]
            longitude = reader["lon"]
        }
    }

    public init(_ reader: Reader) {
        people = reader["total_people"]
        placed = reader["with_place"]
        likely = reader["likely_count"]
        unknown = reader["unknown_count"]
        countries = reader["countries"]
        cities = reader["cities"]
    }
}

/// The outlines of the countries, as the computer keeps them: no map is asked of anybody else.
public struct WorldShapes: Model {
    public let countries: [Shape]

    public struct Shape: Model {
        public let code: String
        /// Polygons of rings of [longitude, latitude].
        public let polygons: [[[[Double]]]]

        public init(_ reader: Reader) {
            code = reader["id"]
            polygons = reader["p"]
        }
    }

    public init(_ reader: Reader) { countries = reader["countries"] }
}

/// A point of the drawn map: 0 to 1 from left to right and from top to bottom.
public struct MapPoint: Equatable, Sendable {
    public let x: Double
    public let y: Double
    public init(x: Double, y: Double) { (self.x, self.y) = (x, y) }
}

/// The outlines ready to draw, in the Natural Earth projection (Tom Patterson's polynomials).
public struct WorldMap: Sendable {
    /// Width of the whole map for a height of 1.
    public static let proportion = 2.7354 / 1.4224

    public let countries: [Outline]

    public struct Outline: Sendable, Identifiable {
        public let code: String
        /// Lines to draw: a country cut by the edge of the map has more of them.
        public let lines: [[MapPoint]]
        public var id: String { code }
    }

    public init(_ shapes: WorldShapes) {
        countries = shapes.countries.map { country in
            Outline(code: country.code, lines: country.polygons.flatMap { $0 }.flatMap(Self.lines))
        }
    }

    public static func project(latitude: Double, longitude: Double) -> MapPoint {
        let (lat, lon) = (max(-90, min(90, latitude)) * .pi / 180, max(-180, min(180, longitude)) * .pi / 180)
        let (two, four) = (lat * lat, lat * lat * lat * lat)
        let x = lon * (0.8707 - 0.131979 * two + four * (-0.013791 + four * (0.003971 * two - 0.001529 * four)))
        let y = lat * (1.007226 + two * (0.015085 + four * (-0.044475 + 0.028874 * two - 0.005916 * four)))
        return MapPoint(x: 0.5 + x / (2 * 2.7354), y: 0.5 - y / (2 * 1.4224))
    }

    private static func lines(_ ring: [[Double]]) -> [[MapPoint]] {
        var (out, line, before) = ([[MapPoint]](), [MapPoint](), Double?.none)
        for point in ring where point.count == 2 {
            if let before, abs(point[0] - before) > 170 {
                out.append(line)
                line = []
            }
            line.append(project(latitude: point[1], longitude: point[0]))
            before = point[0]
        }
        out.append(line)
        return out.filter { $0.count > 2 }
    }
}
