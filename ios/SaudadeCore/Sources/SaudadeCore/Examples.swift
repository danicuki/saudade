import Foundation

/// Answers from files instead of a computer: invented people, to look around without pairing and for
/// the tests of the screens. The files are the ones of `ios/Contract/` (tools/ios_fixtures.py writes
/// them from the demo base). Nothing is saved and nothing uses the network.
public struct Examples: Sendable {
    /// The code of the refusal when something would be saved.
    public static let readOnly = "examples"
    /// The code of an answer they do not have: only some of the invented people have a page.
    public static let leftOut = "examples_left_out"

    private let calls: [String: [Call]]
    private let photos: [String: Data]

    private struct Call: Sendable {
        let items: [String: String]
        let answer: JSONValue
    }

    private struct File: Decodable {
        let method: String
        let calls: [Entry]

        struct Entry: Decodable {
            let path: String
            let query: [String: String]?
            let answer: JSONValue?
            let base64: String?
        }
    }

    public init(folder: URL) {
        var calls: [String: [Call]] = [:]
        var photos: [String: Data] = [:]
        let names = (try? FileManager.default.contentsOfDirectory(atPath: folder.path)) ?? []
        for name in names.sorted() where name.hasSuffix(".json") {
            guard let data = try? Data(contentsOf: folder.appendingPathComponent(name)),
                  let file = try? JSONDecoder().decode(File.self, from: data), file.method == "GET" else { continue }
            for entry in file.calls {
                if let answer = entry.answer {
                    calls[entry.path, default: []].append(Call(items: entry.query ?? [:], answer: answer))
                } else if let photo = entry.base64.flatMap({ Data(base64Encoded: $0) }) {
                    photos[entry.path] = photo
                }
            }
        }
        self.calls = calls
        self.photos = photos
    }

    public var isEmpty: Bool { calls.isEmpty }
    public var api: API { API(pauses: []) { try answer($0) } }

    func answer(_ request: Request) throws -> Response {
        guard request.method == .get else { throw Failure.refused(text: "", code: Self.readOnly) }
        if let photo = photos[request.path] { return Response(status: 200, data: photo) }
        let asked = Dictionary(request.items.map { ($0.name, $0.value) }) { $1 }
        guard let known = calls[request.path] else { throw Failure.refused(text: "", code: Self.leftOut) }
        // The call with the most of this question's values; the first one when none has any.
        func likeness(_ call: Call) -> Int { call.items.filter { asked[$0.key] == $0.value }.count }
        let best = known.enumerated().max { (likeness($0.element), -$0.offset) < (likeness($1.element), -$1.offset) }
        let answer = best?.element.answer ?? .null
        return try Self.response(200, request.path == "/api/people" ? Self.filter(answer, asked) : answer)
    }

    private static func response(_ status: Int, _ body: JSONValue) throws -> Response {
        Response(status: status, data: try JSONEncoder().encode(body))
    }

    /// The little the examples need of the computer's search: a name, a circle, a role.
    private static func filter(_ answer: JSONValue, _ asked: [String: String]) -> JSONValue {
        guard case .object(var page) = answer, case .list(let all)? = page["rows"] else { return answer }
        func plain(_ text: String) -> String { text.folding(options: [.caseInsensitive, .diacriticInsensitive], locale: nil) }
        let rows = all.filter { row in
            guard case .object(let fields) = row else { return false }
            if let words = asked["q"] {
                guard case .text(let name)? = fields["name"], plain(name).contains(plain(words)) else { return false }
            }
            if let circle = asked["circle"], fields["circle"] != .text(circle) { return false }
            if let role = asked["role"], fields["main_role"] != .text(role) { return false }
            return true
        }
        page["rows"] = .list(rows)
        page["total"] = .whole(rows.count)
        return .object(page)
    }
}
