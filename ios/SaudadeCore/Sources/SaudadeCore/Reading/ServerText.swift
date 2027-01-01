import Foundation

/// Any JSON value, kept as it came: what the app must send back untouched (the "undo" of an action).
public indirect enum JSONValue: Codable, Sendable, Equatable, Readable {
    case null
    case bool(Bool)
    case whole(Int)
    case number(Double)
    case text(String)
    case list([JSONValue])
    case object([String: JSONValue])

    public static var kind: String { "any" }

    public init(from decoder: any Decoder) throws {
        let box = try decoder.singleValueContainer()
        if box.decodeNil() {
            self = .null
        } else if let value = try? box.decode(Bool.self) {
            self = .bool(value)
        } else if let value = try? box.decode(Int.self) {
            self = .whole(value)
        } else if let value = try? box.decode(Double.self) {
            self = .number(value)
        } else if let value = try? box.decode(String.self) {
            self = .text(value)
        } else if let value = try? box.decode([JSONValue].self) {
            self = .list(value)
        } else {
            self = .object(try box.decode([String: JSONValue].self))
        }
    }

    public func encode(to encoder: any Encoder) throws {
        var box = encoder.singleValueContainer()
        switch self {
        case .null: try box.encodeNil()
        case .bool(let value): try box.encode(value)
        case .whole(let value): try box.encode(value)
        case .number(let value): try box.encode(value)
        case .text(let value): try box.encode(value)
        case .list(let value): try box.encode(value)
        case .object(let value): try box.encode(value)
        }
    }
}

/// A text from the computer. Most come ready to show, in the person's language. Some come as a
/// message to translate where it is shown, `{"k": key, "a": values}`: the key is the Portuguese
/// sentence, or the one and the many of a count (docs/I18N.md).
public indirect enum ServerText: Sendable, Equatable, Readable {
    case ready(String)
    case message(one: String, many: String?, values: [String: ServerText])

    public static var kind: String { "text" }

    private struct Parts: Decodable {
        let k: Sentence
        let a: [String: ServerText]?
    }

    private enum Sentence: Decodable {
        case one(String)
        case count(String, String)

        init(from decoder: any Decoder) throws {
            let box = try decoder.singleValueContainer()
            if let pair = try? box.decode([String].self), pair.count == 2 {
                self = .count(pair[0], pair[1])
            } else {
                self = .one(try box.decode(String.self))
            }
        }
    }

    public init(from decoder: any Decoder) throws {
        if let parts = try? Parts(from: decoder) {
            switch parts.k {
            case .one(let key): self = .message(one: key, many: nil, values: parts.a ?? [:])
            case .count(let one, let many): self = .message(one: one, many: many, values: parts.a ?? [:])
            }
            return
        }
        let box = try decoder.singleValueContainer()
        if let text = try? box.decode(String.self) {
            self = .ready(text)
        } else if let whole = try? box.decode(Int.self) {
            self = .ready(String(whole))
        } else if let number = try? box.decode(Double.self) {
            self = .ready(String(number))
        } else {
            throw DecodingError.dataCorruptedError(in: box, debugDescription: "not a text")
        }
    }

    /// Whether the catalog is needed to show it in another language than Portuguese.
    public var needsCatalog: Bool {
        if case .message = self { return true }
        return false
    }

    /// The text in the language of `catalog`.
    public func text(_ catalog: Catalog = .portuguese) -> String {
        switch self {
        case .ready(let text):
            return text
        case .message(let one, let many, let values):
            let shown = values.mapValues { $0.text(catalog) }
            guard let many else { return Catalog.fill(catalog.sentence(one), with: shown) }
            return Catalog.fill(catalog.sentence(one, many, count: shown["n"] ?? "0"), with: shown)
        }
    }
}

/// The sentences of the computer in one language (`GET /api/i18n`), by the Portuguese sentence.
/// Without them the Portuguese sentence itself is shown.
public struct Catalog: Model {
    public let lang: String
    let sentences: [String: Entry]

    public static let portuguese = Catalog(lang: "pt", sentences: [:])

    init(lang: String, sentences: [String: Entry]) {
        self.lang = lang
        self.sentences = sentences
    }

    public init(_ reader: Reader) {
        lang = reader["lang"]
        sentences = reader["catalog"]
    }

    /// One sentence, or the one and the many of a count.
    enum Entry: Readable, Equatable {
        case one(String)
        case count(one: String, other: String)

        static let kind = "any"

        private struct Forms: Decodable {
            let one: String
            let other: String
        }

        init(from decoder: any Decoder) throws {
            if let forms = try? Forms(from: decoder) {
                self = .count(one: forms.one, other: forms.other)
            } else {
                self = .one(try decoder.singleValueContainer().decode(String.self))
            }
        }
    }

    func sentence(_ key: String) -> String {
        if case .one(let text)? = sentences[key], !text.isEmpty { return text }
        // "circle\u{4}present": the part before the mark only tells two meanings apart.
        return key.split(separator: "\u{4}", omittingEmptySubsequences: false).last.map(String.init) ?? key
    }

    func sentence(_ one: String, _ many: String, count: String) -> String {
        let single = Double(count) == 1
        if case .count(let first, let other)? = sentences["\(one)|\(many)"] { return single ? first : other }
        return single ? one : many
    }

    /// Puts the values in their places ("{name}"), in one pass: a value is never read as a sentence.
    static func fill(_ sentence: String, with values: [String: String]) -> String {
        guard !values.isEmpty else { return sentence }
        var out = ""
        var rest = Substring(sentence)
        while let open = rest.firstIndex(of: "{") {
            out += rest[..<open]
            let after = rest.index(after: open)
            if let close = rest[after...].firstIndex(of: "}"), let value = values[String(rest[after..<close])] {
                out += value
                rest = rest[rest.index(after: close)...]
            } else {
                out += "{"
                rest = rest[after...]
            }
        }
        return out + rest
    }
}

extension String {
    /// Every place where the words are, whatever their capitals and accents.
    public func places(of words: String) -> [Range<String.Index>] {
        let words = words.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !words.isEmpty else { return [] }
        var out: [Range<String.Index>] = []
        var rest = startIndex..<endIndex
        while let found = range(of: words, options: [.caseInsensitive, .diacriticInsensitive], range: rest) {
            out.append(found)
            guard found.upperBound > found.lowerBound else { break }
            rest = found.upperBound..<endIndex
        }
        return out
    }
}
