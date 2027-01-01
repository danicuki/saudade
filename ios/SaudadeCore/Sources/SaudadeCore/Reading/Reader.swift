import Foundation

/// A name of a field in an answer.
struct Key: CodingKey {
    let stringValue: String
    let intValue: Int? = nil
    init(_ name: String) { stringValue = name }
    init?(stringValue: String) { self.init(stringValue) }
    init?(intValue: Int) { nil }
}

/// Reads the fields of one JSON object, forgiving: a field that is missing, null or of another type
/// gives the value's own default (an empty text, zero, an empty list) or nil, never an error. So an
/// older app still opens what a newer computer sends, and the other way round.
///
/// The same code also tells which fields a model reads (`Contract.fields(of:)`): then there is no
/// answer behind it, each field asked for is written down, and the defaults come back.
public struct Reader {
    private let box: KeyedDecodingContainer<Key>?
    private let notes: Notes?
    private let path: String

    /// The fields a model asked for, by their path ("rows[].name").
    final class Notes {
        var fields: [String: String] = [:]
    }

    init(_ decoder: any Decoder) throws {
        box = try decoder.container(keyedBy: Key.self)
        notes = nil
        path = ""
    }

    private init(notes: Notes, path: String) {
        box = nil
        self.notes = notes
        self.path = path
    }

    private init() {
        box = nil
        notes = nil
        path = ""
    }

    static func describing(_ notes: Notes) -> Reader { Reader(notes: notes, path: "") }

    /// An object with no field at all: every value is its default.
    static var empty: Reader { Reader() }

    /// Writes down a field and gives the reader of what is inside it.
    func inside(_ key: String, _ kind: String) -> Reader? {
        guard let notes else { return nil }
        let at = path.isEmpty ? key : key == "[]" || key == "{}" ? path + key : "\(path).\(key)"
        notes.fields[at] = kind
        return Reader(notes: notes, path: at)
    }

    /// The field as the plain type asked for, or nil when it is not there or is something else.
    func plain<T: Decodable>(_ type: T.Type, _ key: String) -> T? {
        guard let box else { return nil }
        return (try? box.decodeIfPresent(type, forKey: Key(key))) ?? nil
    }

    /// A field the model can do without.
    public subscript<T: Readable>(key: String) -> T? {
        if notes != nil { T.describe(self, key, optional: true) }
        return T.read(self, key)
    }

    /// A field with a default.
    public subscript<T: Readable & Defaulted>(key: String) -> T {
        if notes != nil { T.describe(self, key, optional: false) }
        return T.read(self, key) ?? T.fallback
    }
}

/// A type a field can have.
public protocol Readable: Decodable, Sendable {
    /// Its name in the list of fields ("string", "number", "bool", "object", "list"...).
    static var kind: String { get }
    static func read(_ reader: Reader, _ key: String) -> Self?
    static func describe(_ reader: Reader, _ key: String, optional: Bool)
    static func describeInside(_ reader: Reader)
}

/// A type with a value to fall back on when the field is not there.
public protocol Defaulted {
    static var fallback: Self { get }
}

extension Readable {
    public static func read(_ reader: Reader, _ key: String) -> Self? { reader.plain(Self.self, key) }

    public static func describe(_ reader: Reader, _ key: String, optional: Bool) {
        guard let inner = reader.inside(key, optional ? kind + "?" : kind) else { return }
        describeInside(inner)
    }

    public static func describeInside(_ reader: Reader) {}
}

extension String: Readable, Defaulted {
    public static var kind: String { "string" }
    public static var fallback: String { "" }
}

extension Bool: Readable, Defaulted {
    public static var kind: String { "bool" }
    public static var fallback: Bool { false }
}

extension Double: Readable, Defaulted {
    public static var kind: String { "number" }
    public static var fallback: Double { 0 }
}

extension Int: Readable, Defaulted {
    public static var kind: String { "number" }
    public static var fallback: Int { 0 }

    public static func read(_ reader: Reader, _ key: String) -> Int? {
        if let whole = reader.plain(Int.self, key) { return whole }
        guard let number = reader.plain(Double.self, key), number.isFinite, abs(number) < 1e15 else { return nil }
        return Int(number.rounded())
    }
}

/// An element of a list or a dictionary that may not be what is expected: then it is left out.
private struct Maybe<T: Decodable>: Decodable {
    let value: T?
    init(from decoder: any Decoder) throws { value = try? T(from: decoder) }
}

extension Array: Readable where Element: Readable {
    public static var kind: String { "list" }

    public static func read(_ reader: Reader, _ key: String) -> [Element]? {
        reader.plain([Maybe<Element>].self, key)?.compactMap(\.value)
    }

    public static func describeInside(_ reader: Reader) {
        Element.describe(reader, "[]", optional: false)
    }
}

extension Array: Defaulted where Element: Readable {
    public static var fallback: [Element] { [] }
}

extension Dictionary: Readable where Key == String, Value: Readable {
    public static var kind: String { "dictionary" }

    public static func read(_ reader: Reader, _ key: String) -> [String: Value]? {
        reader.plain([String: Maybe<Value>].self, key)?.compactMapValues(\.value)
    }

    public static func describeInside(_ reader: Reader) {
        Value.describe(reader, "{}", optional: false)
    }
}

extension Dictionary: Defaulted where Key == String, Value: Readable {
    public static var fallback: [String: Value] { [:] }
}

/// An object of an answer. A model is a list of `reader["field"]`, nothing else.
public protocol Model: Readable, Defaulted, Equatable {
    init(_ reader: Reader)
}

extension Model {
    public static var kind: String { "object" }
    public static var fallback: Self { Self(.empty) }
    public init(from decoder: any Decoder) throws { self.init(try Reader(decoder)) }
    public static func describeInside(_ reader: Reader) { _ = Self(reader) }
}

/// What the app reads of each answer. `ios/Contract/reads.json` keeps this list, and a test on the
/// computer's side checks that its answers still have every field, with the same type.
public enum Contract {
    /// Path of the field -> its type; "?" at the end: it may be missing or null.
    public static func fields<T: Model>(of model: T.Type) -> [String: String] {
        let notes = Reader.Notes()
        T.describeInside(.describing(notes))
        return notes.fields
    }
}
