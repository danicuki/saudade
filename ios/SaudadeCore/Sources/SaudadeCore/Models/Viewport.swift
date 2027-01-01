import Foundation

/// The part of a drawing that shows on the screen: how near, and around what. Points of the drawing
/// go from 0 to 1 each way.
public struct Viewport: Equatable, Sendable {
    public private(set) var zoom = 1.0
    public private(set) var centre = MapPoint(x: 0.5, y: 0.5)
    /// Width of the drawing for a height of 1.
    public let proportion: Double
    public let closest: Double

    /// The size of the place it is shown in.
    public struct Frame: Equatable, Sendable {
        public let width: Double
        public let height: Double
        public init(width: Double, height: Double) { (self.width, self.height) = (max(1, width), max(1, height)) }
    }

    public init(proportion: Double, closest: Double) { (self.proportion, self.closest) = (proportion, closest) }

    /// The size of the whole drawing at this zoom; at 1 all of it fits.
    public func size(in frame: Frame) -> (width: Double, height: Double) {
        let width = min(frame.width, frame.height * proportion) * zoom
        return (width, width / proportion)
    }

    public func spot(of point: MapPoint, in frame: Frame) -> MapPoint {
        let whole = size(in: frame)
        return MapPoint(x: frame.width / 2 + (point.x - centre.x) * whole.width, y: frame.height / 2 + (point.y - centre.y) * whole.height)
    }

    public func point(at spot: MapPoint, in frame: Frame) -> MapPoint {
        let whole = size(in: frame)
        return MapPoint(x: centre.x + (spot.x - frame.width / 2) / whole.width, y: centre.y + (spot.y - frame.height / 2) / whole.height)
    }

    /// Nearer or farther, with what is under `spot` staying there.
    public func zoomed(to zoom: Double, around spot: MapPoint, in frame: Frame) -> Viewport {
        let held = point(at: spot, in: frame)
        var out = self
        out.zoom = min(closest, max(1, zoom))
        let whole = out.size(in: frame)
        out.centre = MapPoint(x: held.x - (spot.x - frame.width / 2) / whole.width, y: held.y - (spot.y - frame.height / 2) / whole.height)
        return out.kept(in: frame)
    }

    /// Dragged by this much of the screen.
    public func moved(by drag: MapPoint, in frame: Frame) -> Viewport {
        let whole = size(in: frame)
        var out = self
        out.centre = MapPoint(x: centre.x - drag.x / whole.width, y: centre.y - drag.y / whole.height)
        return out.kept(in: frame)
    }

    /// As near as all these points allow, with some room around them, and never so near that one
    /// place fills the screen.
    public func showing(_ points: [MapPoint], in frame: Frame) -> Viewport {
        guard let left = points.map(\.x).min(), let right = points.map(\.x).max(), let top = points.map(\.y).min(), let foot = points.map(\.y).max() else {
            return Viewport(proportion: proportion, closest: closest)
        }
        var out = Viewport(proportion: proportion, closest: closest)
        let whole = out.size(in: frame)
        out.zoom = min(max(1, closest / 3), max(1, min(frame.width / max(1, (right - left) * whole.width), frame.height / max(1, (foot - top) * whole.height)) * 0.8))
        out.centre = MapPoint(x: (left + right) / 2, y: (top + foot) / 2)
        return out.kept(in: frame)
    }

    /// The drawing never leaves an empty side while it has more to show there.
    private func kept(in frame: Frame) -> Viewport {
        func keep(_ middle: Double, _ seen: Double) -> Double { seen >= 1 ? 0.5 : min(1 - seen / 2, max(seen / 2, middle)) }
        let whole = size(in: frame)
        var out = self
        out.centre = MapPoint(x: keep(centre.x, frame.width / whole.width), y: keep(centre.y, frame.height / whole.height))
        return out
    }
}
