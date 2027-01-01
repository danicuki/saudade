import SaudadeCore
import SwiftUI

/// Everybody with a closeness, as dots in rings: nearer the middle, more present today.
struct ClosenessMapView: View {
    let api: API
    @State private var map = Loader<ClosenessMap>()
    @State private var drawing = RingDrawing()
    @State private var port = Viewport(proportion: 1, closest: 12)
    @State private var words = ""
    @State private var hidesWithoutRole = false

    var body: some View {
        Loaded(loader: map, retry: load) { found in
            if found.points.isEmpty {
                ContentUnavailableView("No closeness yet", systemImage: "scope", description: Text("Your computer works it out when it reads your messages."))
            } else {
                VStack(spacing: 0) {
                    roles
                    surface
                }
            }
        }
        .background(Color.paper)
        .navigationTitle("Map")
        .navigationBarTitleDisplayMode(.inline)
        .searchable(text: $words, prompt: Text("Find somebody on the map"))
        .autocorrectionDisabled()
        .toolbar {
            ToolbarItemGroup(placement: .topBarTrailing) {
                Button("See all of it", systemImage: "arrow.down.right.and.arrow.up.left") { port = Viewport(proportion: 1, closest: 12) }.disabled(port.zoom == 1)
                Menu("More actions", systemImage: "ellipsis.circle") { Toggle("Hide who has no role", isOn: $hidesWithoutRole) }
            }
        }
        .onChange(of: words) {
            drawing.words = words.trimmingCharacters(in: .whitespaces)
            if drawing.found.count == 1 { withAnimation(.snappy) { drawing.picked = drawing.found.first } }
        }
        .onChange(of: hidesWithoutRole) { place() }
        .task {
            await load()
            place()
        }
        .accessibilityIdentifier("closeness-map")
    }

    private var surface: some View {
        MapSurface(port: $port) { spot, frame in
            withAnimation(.snappy) { drawing.picked = drawing.dot(at: spot, port, frame) }
        } draw: { [drawing] in
            drawing.draw($0, $1, $2)
        }
        .accessibilityElement()
        .accessibilityLabel("Map of closeness, with \(drawing.dots.count) people")
        .accessibilityHint("The list of people, in the order of closeness, says the same in words.")
        .overlay(alignment: .bottom) {
            if let dot = drawing.picked {
                MapCard(route: .person(uid: dot.uid, name: dot.name)) {
                    withAnimation(.snappy) { drawing.picked = nil }
                } content: {
                    VStack(alignment: .leading, spacing: 2) {
                        Text(verbatim: Words.name(dot.name)).font(.headline).bookish()
                        Text(verbatim: [dot.role?.label, dot.band.title].compactMap { $0 }.joined(separator: " · ")).foregroundStyle(.secondary)
                        Text("\(Int(dot.today.rounded())) of 100 today, \(Int(dot.peak.rounded())) at the peak in \(dot.peakYear)").font(.footnote).foregroundStyle(.secondary)
                    }
                }
            } else if !drawing.words.isEmpty {
                Text("\(drawing.found.count) found").font(.subheadline).padding(10).background(.regularMaterial, in: .capsule).padding(12)
            }
        }
    }

    /// The colours, each with its role: a tap leaves only that one.
    private var roles: some View {
        ScrollView(.horizontal) {
            HStack(spacing: 8) {
                ForEach(Array(drawing.sectors.enumerated()), id: \.offset) { _, sector in
                    let isOn = drawing.role == .some(sector.role)
                    Button {
                        withAnimation { drawing.role = isOn ? nil : .some(sector.role) }
                    } label: {
                        HStack(spacing: 6) {
                            Circle().fill(RoleCode.color(sector.role)).frame(width: 10, height: 10)
                            Text(verbatim: sector.role?.label ?? String(localized: "no role"))
                            Text(sector.count, format: .number).foregroundStyle(.secondary)
                        }
                        .font(.subheadline)
                        .padding(.horizontal, 12)
                        .padding(.vertical, 8)
                        .background(isOn ? RoleCode.color(sector.role).opacity(0.25) : Color.bubble, in: .capsule)
                    }
                    .buttonStyle(.plain)
                    .accessibilityAddTraits(isOn ? .isSelected : [])
                }
            }
            .padding(.horizontal)
            .padding(.vertical, 8)
        }
        .scrollIndicators(.hidden)
    }

    private func place() {
        guard let map = map.value else { return }
        (drawing.dots, drawing.sectors) = map.draw(withoutRole: !hidesWithoutRole)
    }

    private func load() async { await map.load { [api] in try await api.closenessMap() } }
}

/// The rings and the dots, with what was touched and looked for.
@MainActor private struct RingDrawing {
    var dots: [ClosenessMap.Dot] = []
    var sectors: [ClosenessMap.Sector] = []
    var picked: ClosenessMap.Dot?
    /// nil: everybody; otherwise only this role, which may be no role.
    var role: RoleCode??
    var words = "" {
        didSet { found = words.isEmpty ? [] : dots.filter { !$0.name.places(of: words).isEmpty } }
    }
    private(set) var found: [ClosenessMap.Dot] = []

    func draw(_ context: GraphicsContext, _ port: Viewport, _ frame: Viewport.Frame) {
        let (middle, half) = (port.spot(of: MapPoint(x: 0.5, y: 0.5), in: frame).cg, port.size(in: frame).width / 2)
        func ring(_ radius: Double) -> Path { Path(ellipseIn: CGRect(x: middle.x - radius * half, y: middle.y - radius * half, width: 2 * radius * half, height: 2 * radius * half)) }
        for (band, _, to) in ClosenessMap.rings.reversed() {
            context.fill(ring(to), with: .color(band.color.opacity(0.07)))
            context.stroke(ring(to), with: .color(band.color.opacity(0.35)), lineWidth: 1)
        }
        for sector in sectors where sectors.count > 1 {
            var line = Path()
            line.move(to: CGPoint(x: middle.x + 0.2 * half * cos(sector.start), y: middle.y + 0.2 * half * sin(sector.start)))
            line.addLine(to: CGPoint(x: middle.x + half * cos(sector.start), y: middle.y + half * sin(sector.start)))
            context.stroke(line, with: .color(.secondary.opacity(0.25)), lineWidth: 0.5)
        }
        let looked = Set(found.map(\.uid))
        for dot in dots {
            let isShown = (role == nil || role == .some(dot.role)) && (words.isEmpty || looked.contains(dot.uid))
            let (spot, radius) = (spot(dot, port, frame), radius(dot, port))
            let circle = Path(ellipseIn: CGRect(x: spot.x - radius, y: spot.y - radius, width: 2 * radius, height: 2 * radius))
            context.fill(circle, with: .color(RoleCode.color(dot.role).opacity(isShown ? 0.85 : 0.1)))
            if dot == picked || (isShown && !words.isEmpty) { context.stroke(circle, with: .color(.primary), lineWidth: 2) }
            if dot == picked || (isShown && port.zoom > 4 && radius > 6) || (isShown && !words.isEmpty && found.count < 8) {
                context.draw(Text(verbatim: dot.name).font(.caption2), at: CGPoint(x: spot.x, y: spot.y + radius + 8))
            }
        }
        for (band, from, _) in ClosenessMap.rings where from > 0 {
            context.draw(Text(verbatim: band.title).font(.caption2.weight(.semibold)).foregroundStyle(band.color), at: CGPoint(x: middle.x, y: middle.y - from * half - 8))
        }
    }

    private func spot(_ dot: ClosenessMap.Dot, _ port: Viewport, _ frame: Viewport.Frame) -> MapPoint {
        port.spot(of: MapPoint(x: 0.5 + dot.x / 2, y: 0.5 + dot.y / 2), in: frame)
    }

    /// Larger for who was closer at the peak, and when the map is nearer.
    private func radius(_ dot: ClosenessMap.Dot, _ port: Viewport) -> Double { (2 + dot.peak / 20) * port.zoom.squareRoot() }

    func dot(at touch: MapPoint, _ port: Viewport, _ frame: Viewport.Frame) -> ClosenessMap.Dot? {
        dots.filter { (role == nil || role == .some($0.role)) && (words.isEmpty || !$0.name.places(of: words).isEmpty) }
            .map { ($0, spot($0, port, frame).distance(to: touch)) }
            .filter { $0.1 < 24 }
            .min { $0.1 < $1.1 }?.0
    }
}
