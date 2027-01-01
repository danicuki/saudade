import SaudadeCore
import SwiftUI

/// The outlines of the countries as shapes, in a drawing of height 1.
struct WorldPaths: Sendable {
    let countries: [(code: String, path: Path)]

    init(_ map: WorldMap) {
        countries = map.countries.map { country in
            var path = Path()
            for line in country.lines {
                path.addLines(line.map { CGPoint(x: $0.x * WorldMap.proportion, y: $0.y) })
                path.closeSubpath()
            }
            return (country.code, path)
        }
    }
}

/// Draws the world: the countries darker the more people live there, and a circle for each city.
@MainActor struct WorldDrawing {
    let world: WorldPaths
    let places: PlacesPage
    var picked: PlacesPage.City?

    private static let land = Color(light: 0xd9d1c4, dark: 0x3a3532)

    func draw(_ context: GraphicsContext, _ port: Viewport, _ frame: Viewport.Frame) {
        let (corner, height) = (port.spot(of: MapPoint(x: 0, y: 0), in: frame), port.size(in: frame).height)
        let most = places.countries.map(\.count).max() ?? 1
        let count = Dictionary(places.countries.map { ($0.code, $0.count) }) { first, _ in first }
        var land = context
        land.translateBy(x: corner.x, y: corner.y)
        land.scaleBy(x: height, y: height)
        for country in world.countries {
            land.fill(country.path, with: .color(Self.land))
            if let here = count[country.code], here > 0 {
                let share = log1p(Double(here)) / log1p(Double(max(most, 2)))
                land.fill(country.path, with: .color(Color.ember.opacity(0.15 + 0.5 * share)))
            }
            land.stroke(country.path, with: .color(.paper), lineWidth: 0.6 / height)
        }
        for city in places.cities.reversed() {   // the largest on top
            let middle = spot(city, port, frame)
            let radius = radius(city)
            let circle = Path(ellipseIn: CGRect(x: middle.x - radius, y: middle.y - radius, width: 2 * radius, height: 2 * radius))
            context.fill(circle, with: .color(Color.ember.opacity(city == picked ? 1 : 0.75)))
            context.stroke(circle, with: .color(.white), lineWidth: city == picked ? 3 : 1)
        }
    }

    func spot(_ city: PlacesPage.City, _ port: Viewport, _ frame: Viewport.Frame) -> MapPoint {
        port.spot(of: WorldMap.project(latitude: city.latitude, longitude: city.longitude), in: frame)
    }

    /// The circle grows with the people, not its width.
    private func radius(_ city: PlacesPage.City) -> Double {
        let most = Double(places.cities.map(\.count).max() ?? 1)
        return 3 + 11 * (Double(city.count) / max(1, most)).squareRoot()
    }

    /// The city under a finger, if there is one near.
    func city(at touch: MapPoint, _ port: Viewport, _ frame: Viewport.Frame) -> PlacesPage.City? {
        places.cities.map { ($0, spot($0, port, frame).distance(to: touch)) }.filter { $0.1 < 30 }.min { $0.1 < $1.1 }?.0
    }
}
