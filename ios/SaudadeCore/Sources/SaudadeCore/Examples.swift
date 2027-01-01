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
    private let files: [String: Data]

    private struct Call: Sendable {
        let items: [String: String]
        let answer: Data
    }

    public init(folder: URL) {
        var calls: [String: [Call]] = [:]
        var files: [String: Data] = [:]
        let names = (try? FileManager.default.contentsOfDirectory(atPath: folder.path)) ?? []
        for name in names.sorted() where name.hasSuffix(".json") {
            guard let data = try? Data(contentsOf: folder.appendingPathComponent(name)),
                  let file = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any],
                  file["method"] as? String == "GET", let entries = file["calls"] as? [[String: Any]] else { continue }
            for entry in entries {
                guard let path = entry["path"] as? String else { continue }
                if let answer = entry["answer"], let data = try? JSONSerialization.data(withJSONObject: answer) {
                    calls[path, default: []].append(Call(items: entry["query"] as? [String: String] ?? [:], answer: data))
                } else if let file = (entry["base64"] as? String).flatMap({ Data(base64Encoded: $0) }) {
                    files[path] = file
                }
            }
        }
        self.calls = calls
        self.files = files
    }

    public var isEmpty: Bool { calls.isEmpty }
    public var api: API { API(pauses: []) { try answer($0) } }

    func answer(_ request: Request) throws -> Response {
        guard request.method == .get else { throw Failure.refused(text: "", code: Self.readOnly) }
        if let file = files[request.path] { return Response(status: 200, data: file) }
        let asked = Dictionary(request.items.map { ($0.name, $0.value) }) { $1 }
        // An answer about another conversation is no answer.
        let known = (calls[request.path] ?? []).filter { $0.items["id"] == nil || $0.items["id"] == asked["id"] }
        // The call with the most of this question's values; the first one when none has any.
        func likeness(_ call: Call) -> Int { call.items.filter { asked[$0.key] == $0.value }.count }
        let best = known.enumerated().max { (likeness($0.element), -$0.offset) < (likeness($1.element), -$1.offset) }
        guard let answer = best?.element.answer else { throw Failure.refused(text: "", code: Self.leftOut) }
        let fitting = switch request.path {
        case "/api/people": Self.filter(answer, "rows", asked)
        case "/api/messages/threads": Self.filter(answer, "threads", asked)
        default: answer
        }
        return Response(status: 200, data: fitting)
    }

    /// The little the examples need of the computer's search: the words, a circle, a role, a channel, a person.
    private static func filter(_ answer: Data, _ list: String, _ asked: [String: String]) -> Data {
        guard var page = (try? JSONSerialization.jsonObject(with: answer)) as? [String: Any], let all = page[list] as? [[String: Any]] else { return answer }
        func plain(_ text: String) -> String { text.folding(options: [.caseInsensitive, .diacriticInsensitive], locale: nil) }
        let rows = all.filter { row in
            func has(_ field: String, _ wanted: String?) -> Bool { wanted == nil || row[field] as? String == wanted }
            if let words = asked["q"], !["name", "title", "subject", "snippet"].contains(where: { plain(row[$0] as? String ?? "").contains(plain(words)) }) {
                return false
            }
            if let sources = asked["source"], !sources.split(separator: ",").contains(where: { has("source", String($0)) }) { return false }
            if let person = asked["person"], (row["person"] as? [String: Any])?["uid"] as? String != person { return false }
            return has("circle", asked["circle"]) && has("main_role", asked["role"])
        }
        page[list] = rows
        page["total"] = rows.count
        return (try? JSONSerialization.data(withJSONObject: page)) ?? answer
    }
}
