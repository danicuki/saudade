import Foundation

/// People and how tied they are to each other, as the archive shows them.
public struct TieGraph: Model {
    public let isBuilt: Bool
    public let nodes: [Node]
    public let edges: [Edge]

    public struct Node: Model, Identifiable, Hashable {
        public let uid: String
        public let name: String
        public let today: Double?
        public let peak: Double?
        /// The key of the circle they are most of.
        public let circle: String?
        public var id: String { uid }

        public init(_ reader: Reader) {
            uid = reader["uid"]
            name = reader["name"]
            today = reader["today"]
            peak = reader["peak"]
            circle = reader["circle"]
        }
    }

    public struct Edge: Model {
        public let a: String
        public let b: String
        public let weight: Double

        public init(_ reader: Reader) {
            a = reader["a"]
            b = reader["b"]
            weight = reader["w"]
        }
    }

    public init(_ reader: Reader) {
        isBuilt = reader["built"]
        nodes = reader["nodes"]
        edges = reader["edges"]
    }

    /// Where each person is drawn, from 0 to 1 each way: strongly tied people end up close. Worked
    /// out once (Fruchterman and Reingold), always the same for the same people.
    public func layout(steps: Int = 320) -> [MapPoint] {
        let count = nodes.count
        guard count > 1 else { return nodes.map { _ in MapPoint(x: 0.5, y: 0.5) } }
        let width = 1000.0
        let rest = min(160, width / Double(count).squareRoot() * 0.75)
        var (x, y) = ([Double](), [Double]())
        for node in nodes {     // at first on a disc, by a fixed number of each person
            let (angle, far) = (2 * Double.pi * ClosenessMap.chance(node.uid), width / 2 * ClosenessMap.chance(node.uid + "·").squareRoot())
            x.append(cos(angle) * far)
            y.append(sin(angle) * far)
        }
        let place = Dictionary(nodes.enumerated().map { ($1.uid, $0) }) { first, _ in first }
        let most = max(1e-9, edges.map(\.weight).max() ?? 0)
        let links = edges.compactMap { edge -> (a: Int, b: Int, pull: Double)? in
            guard let a = place[edge.a], let b = place[edge.b], a != b else { return nil }
            return (a, b, 0.15 + 0.85 * edge.weight / most)
        }
        // Somebody in a large group has many ties: each pulls less, so that a group is a cloud, not a dot.
        var degree = [Double](repeating: 1, count: count)
        for link in links { degree[link.a] += 1; degree[link.b] += 1 }
        let share = degree.map { 1 / $0.squareRoot() }
        let gravity = 2.2 * Double(count) * rest * rest / (width * width / 4)
        for step in 0..<steps {
            let heat = width / 10 * (1 - Double(step) / Double(steps)) + 1
            var (dx, dy) = ([Double](repeating: 0, count: count), [Double](repeating: 0, count: count))
            for i in 0..<count {
                for j in (i + 1)..<max(i + 1, count) {
                    var (ex, ey) = (x[i] - x[j], y[i] - y[j])
                    if ex * ex + ey * ey < 0.01 { (ex, ey) = (0.1 * (ClosenessMap.chance("\(i):\(j)") - 0.5), 0.1) }
                    let push = rest * rest / max(0.01, ex * ex + ey * ey)
                    dx[i] += ex * push; dy[i] += ey * push
                    dx[j] -= ex * push; dy[j] -= ey * push
                }
            }
            for link in links {
                let (ex, ey) = (x[link.a] - x[link.b], y[link.a] - y[link.b])
                let pull = (ex * ex + ey * ey).squareRoot() / rest * link.pull
                dx[link.a] -= ex * pull * share[link.a]; dy[link.a] -= ey * pull * share[link.a]
                dx[link.b] += ex * pull * share[link.b]; dy[link.b] += ey * pull * share[link.b]
            }
            for i in 0..<count {
                dx[i] -= x[i] * gravity
                dy[i] -= y[i] * gravity
                let far = max(1e-9, (dx[i] * dx[i] + dy[i] * dy[i]).squareRoot())
                let move = min(far, heat)
                x[i] += dx[i] / far * move
                y[i] += dy[i] / far * move
            }
        }
        let (left, right, top, foot) = (x.min() ?? 0, x.max() ?? 0, y.min() ?? 0, y.max() ?? 0)
        let side = max(1, right - left, foot - top) * 1.12
        return zip(x, y).map { MapPoint(x: 0.5 + ($0 - (left + right) / 2) / side, y: 0.5 + ($1 - (top + foot) / 2) / side) }
    }
}

/// What two people share, and how strong it is among all the ties.
public struct Tie: Model {
    /// From 0 to 1: the part of all the ties that are weaker.
    public let share: Double?
    public let places: Int
    public let threads: Int
    public let relation: String?
    public let relationLabel: String?

    public init(_ reader: Reader) {
        share = reader["share"]
        places = reader["places"]
        threads = reader["threads"]
        relation = reader["relation"]
        relationLabel = reader["relation_label"]
    }

    public enum Strength: Sendable { case veryStrong, strong, medium, weak }

    public var strength: Strength? {
        guard let share else { return nil }
        return share >= 0.95 ? .veryStrong : share >= 0.8 ? .strong : share >= 0.5 ? .medium : .weak
    }
}

/// The strongest ties of a person, and where the owner stands among them.
public struct PersonTies: Model {
    public let isBuilt: Bool
    public let name: String
    public let today: Double?
    public let owner: Owner?
    public let ties: [Item]

    public struct Owner: Model {
        public let rank: Int
        /// How many are more tied to this person than the owner is.
        public let above: Int

        public init(_ reader: Reader) {
            rank = reader["rank"]
            above = reader["above"]
        }
    }

    public struct Item: Model, Identifiable {
        public let uid: String
        public let name: String
        public let today: Double?
        public let isAboveOwner: Bool
        public let tie: Tie
        public var id: String { uid }

        public init(_ reader: Reader) {
            uid = reader["uid"]
            name = reader["name"]
            today = reader["today"]
            isAboveOwner = reader["above_owner"]
            tie = Tie(reader)
        }
    }

    public init(_ reader: Reader) {
        isBuilt = reader["built"]
        name = reader["name"]
        today = reader["today"]
        owner = reader["owner"]
        ties = reader["ties"]
    }
}

/// How two people are tied: straight, or through others.
public struct TiePath: Model {
    public let isBuilt: Bool
    public let isFound: Bool
    public let direct: Tie?
    public let chain: [Step]
    public let links: [Tie]

    public struct Step: Model, Hashable {
        public let uid: String
        public let name: String

        public init(_ reader: Reader) {
            uid = reader["uid"]
            name = reader["name"]
        }
    }

    public init(_ reader: Reader) {
        isBuilt = reader["built"]
        isFound = reader["found"]
        direct = reader["direct"]
        chain = reader["chain"]
        links = reader["links"]
    }
}
