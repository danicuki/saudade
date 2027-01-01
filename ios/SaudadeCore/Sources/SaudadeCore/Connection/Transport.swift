import Foundation

/// One question to the computer.
public struct Request: Sendable, Equatable {
    public enum Method: String, Sendable { case get = "GET", post = "POST" }

    public var method: Method
    public var path: String
    public var items: [Item]
    public var body: Data?
    public var timeout: TimeInterval

    public struct Item: Sendable, Equatable {
        public let name: String
        public let value: String
    }

    public init(get path: String, _ items: [(String, String)] = [], timeout: TimeInterval = 30) {
        method = .get
        self.path = path
        self.items = items.map(Item.init)
        self.timeout = timeout
    }

    public init(post path: String, _ body: JSONValue = .object([:]), timeout: TimeInterval = 60) {
        method = .post
        self.path = path
        items = []
        self.body = try? JSONEncoder().encode(body)
        self.timeout = timeout
    }

    /// Path and query, each value escaped whole ("&", "+" and "=" in a search are words, not marks).
    public var target: String {
        guard !items.isEmpty else { return path }
        return path + "?" + items.map { "\(Self.escape($0.name))=\(Self.escape($0.value))" }.joined(separator: "&")
    }

    private static let plain = CharacterSet(charactersIn: "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-._~")
    private static func escape(_ text: String) -> String { text.addingPercentEncoding(withAllowedCharacters: plain) ?? "" }
}

/// What came back, whatever the status.
public struct Response: Sendable {
    public let status: Int
    public let data: Data

    public init(status: Int, data: Data) {
        self.status = status
        self.data = data
    }
}

/// Why no answer came.
public enum TransportProblem: Error, Equatable, Sendable {
    /// The computer was not reached: nothing was sent, so it is safe to ask again elsewhere.
    case notReached
    /// The connection broke or took too long after it was made: the question may have been done.
    case interrupted
    /// Something else answered at that address: its certificate is not the one of the pairing.
    case otherCertificate
}

/// Carries one question to one address. The real one is `PinnedTransport`; tests bring their own.
public protocol Transport: Sendable {
    func send(_ request: Request, to address: Address, token: String?, language: String) async throws -> Response
    /// Nothing more will be asked: ends its connections.
    func close()
}

extension Transport {
    public func close() {}
}
