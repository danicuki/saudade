import SaudadeCore
import SwiftUI

/// A drawing that two fingers bring nearer, one finger drags and a tap asks about.
struct MapSurface: View {
    @Binding var port: Viewport
    let tap: @MainActor (_ spot: MapPoint, _ frame: Viewport.Frame) -> Void
    let draw: @MainActor (GraphicsContext, Viewport, Viewport.Frame) -> Void

    /// How it was when the fingers touched it, and what they did since.
    @State private var held: Viewport?
    @State private var pinch: (by: Double, around: MapPoint)?
    @State private var drag = CGSize.zero
    /// The part of the drag that is done already: lifting one of two fingers must not move the map.
    @State private var done = CGSize.zero

    var body: some View {
        GeometryReader { place in
            let frame = Viewport.Frame(width: place.size.width, height: place.size.height)
            Canvas { [port, draw] context, _ in draw(context, port, frame) }
                .contentShape(.rect)
                .gesture(SpatialTapGesture(count: 2).onEnded { touch in
                    port = port.zoomed(to: port.zoom * 2, around: MapPoint(touch.location), in: frame)
                })
                .simultaneousGesture(SpatialTapGesture().onEnded { tap(MapPoint($0.location), frame) })
                .gesture(
                    DragGesture()
                        .onChanged { move in
                            drag = move.translation
                            follow(frame)
                        }
                        .onEnded { _ in
                            held = nil
                            (drag, done) = (.zero, .zero)
                        }
                )
                .simultaneousGesture(
                    MagnifyGesture()
                        .onChanged { move in
                            pinch = (by: Double(move.magnification), around: MapPoint(move.startLocation))
                            follow(frame)
                        }
                        .onEnded { _ in (held, pinch, done) = (nil, nil, drag) }
                )
        }
        .clipped()
    }

    private func follow(_ frame: Viewport.Frame) {
        let start = held ?? port
        held = start
        let near = pinch.map { start.zoomed(to: start.zoom * $0.by, around: $0.around, in: frame) } ?? start
        port = near.moved(by: MapPoint(x: drag.width - done.width, y: drag.height - done.height), in: frame)
    }
}

extension MapPoint {
    init(_ point: CGPoint) { self.init(x: point.x, y: point.y) }
    var cg: CGPoint { CGPoint(x: x, y: y) }

    func distance(to other: MapPoint) -> Double { ((x - other.x) * (x - other.x) + (y - other.y) * (y - other.y)).squareRoot() }
}

/// What was touched on a map, at its foot, with the way to its page.
struct MapCard<Content: View>: View {
    let route: Route
    let close: @MainActor () -> Void
    @ViewBuilder let content: Content

    var body: some View {
        HStack(spacing: 12) {
            NavigationLink(value: route) {
                HStack {
                    content
                    Spacer(minLength: 8)
                    Image(systemName: "chevron.right").foregroundStyle(.secondary).accessibilityHidden(true)
                }
                .contentShape(.rect)
            }
            .buttonStyle(.plain)
            .accessibilityIdentifier("map-card")
            Button("Close", systemImage: "xmark", action: close).labelStyle(.iconOnly).buttonStyle(.bordered).buttonBorderShape(.circle)
        }
        .padding(14)
        .background(.regularMaterial, in: .rect(cornerRadius: 18))
        .padding(12)
        .transition(.move(edge: .bottom).combined(with: .opacity))
    }
}
