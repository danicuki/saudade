import Foundation
import Testing
@testable import SaudadeCore

@Suite("The maps") struct MapTests {
    private let examples = Examples(folder: Files.contract).api

    @Test func theProjectionIsNaturalEarth() {
        // The values of the published table: at 45 degrees a parallel has 0.784/0.8707 of the equator.
        let (middle, edge, top) = (WorldMap.project(latitude: 0, longitude: 0), WorldMap.project(latitude: 0, longitude: 180), WorldMap.project(latitude: 90, longitude: 0))
        #expect(middle == MapPoint(x: 0.5, y: 0.5))
        #expect(abs(edge.x - 1) < 1e-4 && abs(top.y) < 1e-4)
        let north = WorldMap.project(latitude: 45, longitude: 180)
        #expect(abs((north.x - 0.5) / 0.5 - 0.784 / 0.8707) < 1e-3)
        #expect(WorldMap.project(latitude: -30, longitude: -60).y > 0.5)
    }

    /// The same places as on the web page: the numbers are the ones of `project` in views/places.js,
    /// from the middle of the map, where 1 is its edge.
    @Test func theWebPageDrawsTheSameMap() {
        for (latitude, longitude, x, y) in [(30.0, -60.0, -0.319085, 0.371332), (45, 180, 0.900778, 0.556527), (60, 25, 0.113736, 0.733032),
                                            (75, -40, -0.159264, 0.891814), (83, -30, -0.107965, 0.962768), (-55, -70, -0.330099, -0.675802)] {
            let spot = WorldMap.project(latitude: latitude, longitude: longitude)
            // The page rounds the height of the globe to 1.425; here it is 1.4224.
            #expect(abs((spot.x - 0.5) * 2 - x) < 1e-5 && abs((0.5 - spot.y) * 2 * 1.4224 / 1.425 - y) < 1e-5, "\(latitude)")
        }
    }

    @Test func aCountryCutByTheEdgeHasTwoLines() throws {
        let ring = "[[179, 70], [180, 68], [-180, 68], [-179, 66], [-178, 67], [179, 71], [178, 70], [177, 69]]"
        let shapes = try JSONDecoder().decode(WorldShapes.self, from: Data(#"{"countries": [{"id": "XX", "p": [[\#(ring)]]}]}"#.utf8))
        let map = WorldMap(shapes)
        #expect(map.countries[0].lines.count == 2)
        #expect(map.countries[0].lines.allSatisfy { line in zip(line, line.dropFirst()).allSatisfy { abs($0.x - $1.x) < 0.1 } })
    }

    @Test func theExamplesDrawTheWorldAndItsCities() async throws {
        let map = WorldMap(try await examples.world())
        #expect(map.countries.count > 150)
        #expect(map.countries.flatMap(\.lines).flatMap { $0 }.allSatisfy { (-0.001...1.001).contains($0.x) && (-0.001...1.001).contains($0.y) })
        let places = try await examples.placesPage()
        #expect(places.countries.reduce(0) { $0 + $1.count } == places.placed && places.placed + places.unknown == places.people)
        #expect(places.cities.allSatisfy { city in places.countries.contains { $0.code == city.country } })
    }

    @Test func eachStepIsInItsRing() async throws {
        let map = try await examples.closenessMap()
        #expect(map.bands == Bands.usual && map.points.count > 100)
        let (dots, sectors) = map.draw()
        #expect(dots.count == map.points.count && sectors.reduce(0) { $0 + $1.count } == dots.count)
        #expect(abs(sectors.reduce(0) { $0 + $1.end - $1.start } - 2 * .pi) < 1e-9)
        for dot in dots {
            let ring = try #require(ClosenessMap.rings.first { $0.band == dot.band })
            let radius = (dot.x * dot.x + dot.y * dot.y).squareRoot()
            #expect(radius > ring.from * 0.97 && radius < ring.to * 0.97 + 0.02, "\(dot.band)")
        }
        #expect(map.draw().dots == dots)
        #expect(map.draw(withoutRole: false).dots.allSatisfy { $0.role != nil })
    }

    @Test func nobodyOnTheMapDrawsNothing() throws {
        let map = try JSONDecoder().decode(ClosenessMap.self, from: Data(#"{"points": [], "circles": {}}"#.utf8))
        #expect(map.draw().dots.isEmpty && map.draw().sectors.isEmpty)
    }

    @Test func theStepsFollowTheOwnersNumbers() {
        let bands = Bands(close: 30, present: 10, pastPeak: 40)
        #expect(bands.band(today: 30, peak: nil) == .close && bands.band(today: 29, peak: 99) == .present)
        #expect(bands.band(today: 2, peak: 40) == .past && bands.band(today: 2, peak: 39) == .distant)
        #expect(bands.band(today: nil, peak: 50) == .past && bands.band(today: nil, peak: nil) == .none)
    }
}

@Suite("What shows of a map") struct ViewportTests {
    private let frame = Viewport.Frame(width: 400, height: 800)
    private func near(_ one: MapPoint, _ other: MapPoint) -> Bool { abs(one.x - other.x) < 1e-6 && abs(one.y - other.y) < 1e-6 }

    @Test func allOfItFitsAtFirst() {
        let port = Viewport(proportion: 2, closest: 10)
        #expect(port.size(in: frame) == (400, 200))
        #expect(port.spot(of: MapPoint(x: 0, y: 0), in: frame) == MapPoint(x: 0, y: 300))
        #expect(near(port.point(at: MapPoint(x: 400, y: 500), in: frame), MapPoint(x: 1, y: 1)))
    }

    @Test func zoomKeepsWhatIsUnderTheFingers() {
        var port = Viewport(proportion: 2, closest: 40).zoomed(to: 8, around: MapPoint(x: 200, y: 400), in: frame)
        let spot = MapPoint(x: 150, y: 420)
        let held = port.point(at: spot, in: frame)
        port = port.zoomed(to: 16, around: spot, in: frame)
        #expect(near(port.spot(of: held, in: frame), spot) && port.zoom == 16)
        #expect(port.zoomed(to: 99, around: spot, in: frame).zoom == 40 && port.zoomed(to: 0.1, around: spot, in: frame).zoom == 1)
    }

    @Test func draggingStopsAtTheEdge() {
        let port = Viewport(proportion: 2, closest: 40).zoomed(to: 8, around: MapPoint(x: 200, y: 400), in: frame)
        #expect(near(port.moved(by: MapPoint(x: 320, y: 0), in: frame).centre, MapPoint(x: 0.4, y: 0.5)))
        #expect(port.moved(by: MapPoint(x: 99_999, y: 0), in: frame).spot(of: MapPoint(x: 0, y: 0), in: frame).x == 0)
        #expect(Viewport(proportion: 2, closest: 40).moved(by: MapPoint(x: 50, y: 50), in: frame).centre == MapPoint(x: 0.5, y: 0.5))
    }

    @Test func showsTheseWithRoomAround() {
        let points = [MapPoint(x: 0.45, y: 0.3), MapPoint(x: 0.55, y: 0.35)]
        let port = Viewport(proportion: 2, closest: 40).showing(points, in: frame)
        #expect(abs(port.zoom - 8) < 1e-6)
        for point in points {
            let spot = port.spot(of: point, in: frame)
            #expect((30...370).contains(spot.x) && (0...800).contains(spot.y))
        }
        #expect(port.showing([], in: frame).zoom == 1 && abs(port.showing([points[0]], in: frame).zoom - 40 / 3) < 1e-6)
    }
}
