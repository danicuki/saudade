import Foundation

/// The computer introducing itself (`GET /api/phone/hello`).
public struct Hello: Model {
    public let api: Int
    public let version: String
    public let name: String
    public let demo: Bool
    public let addresses: [String]

    /// The answers this app can read. The computer raises its own number only when an answer
    /// changes in a way an older app cannot read.
    public static let knownAPI = 1

    public init(_ reader: Reader) {
        api = reader["api"]
        version = reader["version"]
        name = reader["name"]
        demo = reader["demo"]
        addresses = reader["addresses"]
    }
}

/// The answer to a pairing code: the key of this phone.
public struct PairAnswer: Model {
    public let token: String
    public let server: Hello

    public init(_ reader: Reader) {
        token = reader["token"]
        server = reader["server"]
    }
}

/// An error of the computer: a text to show and a code to act on.
struct Refusal: Model {
    let error: String
    let code: String
    /// Who has already what was asked for.
    let other: PersonLink?

    init(_ reader: Reader) {
        error = reader["error"]
        code = reader["code"]
        other = reader["other"]
    }
}

/// A part of Saudade that is not ready on that computer answers only `{"available": false}`.
struct Availability: Model {
    let available: Bool?
    init(_ reader: Reader) { available = reader["available"] }
}
