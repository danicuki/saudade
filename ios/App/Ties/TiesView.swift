import SaudadeCore
import SwiftUI

/// The people of the owner's life and the ties between them: who is often together is drawn near.
struct TiesView: View {
    let api: API
    @State private var graph = Loader<TieGraph>()
    @State private var circles = Loader<CirclesPage>()
    @State private var drawing = TieDrawing()
    @State private var port = Viewport(proportion: 1, closest: 12)
    @State private var circle: String?
    @State private var words = ""

    var body: some View {
        Loaded(loader: graph, retry: load) { found in
            if !found.isBuilt {
                ContentUnavailableView("No ties yet", systemImage: "link", description: Text("Your computer works them out with the circles."))
            } else if found.nodes.isEmpty {
                ContentUnavailableView("Nobody with ties here", systemImage: "link", description: Text("Choose another circle."))
            } else {
                surface
            }
        }
        .background(Color.paper)
        .navigationTitle("Ties")
        .navigationBarTitleDisplayMode(.inline)
        .searchable(text: $words, prompt: Text("Find somebody here"))
        .autocorrectionDisabled()
        .toolbar {
            ToolbarItemGroup(placement: .topBarTrailing) {
                NavigationLink(value: Route.tiePath(drawing.picked.map { PersonLink(uid: $0.uid, name: $0.name) })) {
                    Label("How are two people tied?", systemImage: "point.topleft.down.to.point.bottomright.curvepath")
                }
                .accessibilityIdentifier("tie-path-open")
                Menu("Circle", systemImage: "circle.hexagongrid") {
                    Picker("Circle", selection: $circle) {
                        Text("The closest to you").tag(String?.none)
                        ForEach(circles.value?.circles ?? []) { Text(verbatim: $0.name).tag(String?.some($0.key)) }
                    }
                }
            }
        }
        .onChange(of: words) {
            drawing.words = words.trimmingCharacters(in: .whitespaces)
            if drawing.found.count == 1 { withAnimation(.snappy) { drawing.picked = drawing.found.first } }
        }
        .task(id: circle) { await load() }
        .task { await circles.load { [api] in try await api.circles() } }
        .accessibilityIdentifier("ties")
    }

    private var surface: some View {
        MapSurface(port: $port) { spot, frame in
            withAnimation(.snappy) { drawing.picked = drawing.node(at: spot, port, frame) }
        } draw: { [drawing] in
            drawing.draw($0, $1, $2)
        }
        .accessibilityElement()
        .accessibilityLabel("Drawing of the ties between \(drawing.nodes.count) people")
        .accessibilityHint("The page of each person says their strongest ties in words.")
        .safeAreaInset(edge: .top) {
            if let failure = graph.failure { StaleRow(failure: failure, retry: load).padding().background(.bar) }
        }
        .overlay(alignment: .bottom) {
            if let node = drawing.picked {
                MapCard(route: .personTies(uid: node.uid, name: node.name)) {
                    withAnimation(.snappy) { drawing.picked = nil }
                } content: {
                    VStack(alignment: .leading, spacing: 2) {
                        Text(verbatim: Words.name(node.name)).font(.headline).bookish()
                        Text("\(drawing.ties(of: node.uid)) ties here").foregroundStyle(.secondary)
                    }
                }
            }
        }
    }

    private func load() async {
        let chosen = circle
        await graph.load { [api] in try await api.ties(circle: chosen) }
        guard chosen == circle, let found = graph.value else { return }
        let spots = await Task.detached(priority: .userInitiated) { found.layout() }.value
        guard chosen == circle, !Task.isCancelled else { return }
        drawing.show(found, at: spots)
        port = Viewport(proportion: 1, closest: 12)
    }
}

/// The people and the lines between them, with what was touched and looked for.
@MainActor private struct TieDrawing {
    private(set) var nodes: [TieGraph.Node] = []
    private var spots: [String: MapPoint] = [:]
    private var edges: [TieGraph.Edge] = []
    private var heaviest = 1.0
    /// The circles with a colour of their own: the ones with most people here.
    private var colors: [String: Color] = [:]
    private var named: Set<String> = []
    var picked: TieGraph.Node?
    var words = "" {
        didSet { look() }
    }
    private(set) var found: [TieGraph.Node] = []

    private static let palette: [Color] = [.blue, .orange, .green, .purple, .pink, .teal, .brown, .indigo]

    mutating func show(_ graph: TieGraph, at places: [MapPoint]) {
        (nodes, edges, picked) = (graph.nodes, graph.edges, nil)
        spots = Dictionary(zip(graph.nodes.map(\.uid), places)) { first, _ in first }
        heaviest = max(1e-9, graph.edges.map(\.weight).max() ?? 1)
        let sizes = Dictionary(grouping: graph.nodes.compactMap(\.circle)) { $0 }.mapValues(\.count)
        let largest = sizes.sorted { ($0.value, $1.key) > ($1.value, $0.key) }.prefix(Self.palette.count)
        colors = Dictionary(uniqueKeysWithValues: zip(largest.map(\.key), Self.palette))
        named = Set(graph.nodes.sorted { ($0.today ?? 0) > ($1.today ?? 0) }.prefix(12).map(\.uid))
        look()
    }

    private mutating func look() { found = words.isEmpty ? [] : nodes.filter { !$0.name.places(of: words).isEmpty } }

    func ties(of uid: String) -> Int { edges.filter { $0.a == uid || $0.b == uid }.count }

    func draw(_ context: GraphicsContext, _ port: Viewport, _ frame: Viewport.Frame) {
        let near = picked.map { one in Set(edges.filter { $0.a == one.uid || $0.b == one.uid }.flatMap { [$0.a, $0.b] } + [one.uid]) }
        for edge in edges {
            guard let a = spots[edge.a], let b = spots[edge.b] else { continue }
            let isOn = picked == nil || edge.a == picked?.uid || edge.b == picked?.uid
            var line = Path()
            line.move(to: port.spot(of: a, in: frame).cg)
            line.addLine(to: port.spot(of: b, in: frame).cg)
            let strength = edge.weight / heaviest
            context.stroke(line, with: .color(.secondary.opacity(isOn ? 0.15 + 0.5 * strength : 0.04)), lineWidth: 0.5 + 2.5 * strength)
        }
        let looked = Set(found.map(\.uid))
        for node in nodes {
            guard let place = spots[node.uid] else { continue }
            let (spot, radius) = (port.spot(of: place, in: frame).cg, radius(node, port))
            let isOn = (near?.contains(node.uid) ?? true) && (words.isEmpty || looked.contains(node.uid))
            let circle = Path(ellipseIn: CGRect(x: spot.x - radius, y: spot.y - radius, width: 2 * radius, height: 2 * radius))
            let color = node.circle.flatMap { colors[$0] } ?? .gray
            context.fill(circle, with: .color(color.opacity(isOn ? 0.9 : 0.15)))
            if node == picked { context.stroke(circle, with: .color(.primary), lineWidth: 2) }
            if node == picked || (isOn && (port.zoom > 3 || near != nil || named.contains(node.uid) || (!words.isEmpty && found.count < 8))) {
                context.draw(Text(verbatim: node.name).font(.caption2), at: CGPoint(x: spot.x, y: spot.y + radius + 8))
            }
        }
    }

    /// Larger for who is closer to the owner today.
    private func radius(_ node: TieGraph.Node, _ port: Viewport) -> Double { (3 + (node.today ?? 0) / 14) * port.zoom.squareRoot() }

    func node(at touch: MapPoint, _ port: Viewport, _ frame: Viewport.Frame) -> TieGraph.Node? {
        nodes.compactMap { node in spots[node.uid].map { (node, port.spot(of: $0, in: frame).distance(to: touch)) } }
            .filter { $0.1 < 24 }
            .min { $0.1 < $1.1 }?.0
    }
}
