import Foundation

/// The link in the QR code of **Preferences > iPhone > Add an iPhone** (docs/IPHONE.md):
/// `saudade://pair?v=1&a=<host:port>,<host:port>&f=<fingerprint>&c=<code>`.
public struct PairingLink: Equatable, Sendable, Identifiable {
    public let addresses: [Address]
    public let fingerprint: Fingerprint
    public let code: String
    public var id: String { code }

    public enum Problem: Error, Equatable, Sendable {
        /// Some other link or text.
        case notSaudade
        /// Made by a newer Saudade than this app knows.
        case newer
        /// A Saudade link with something missing or wrong in it.
        case damaged
        /// It points at the public internet, where Saudade never is.
        case notPrivate
    }

    public static let scheme = "saudade"
    static let version = 1

    public init(_ text: String) throws(Problem) {
        let text = text.trimmingCharacters(in: .whitespacesAndNewlines)
        let parts = text.split(separator: "?", maxSplits: 1, omittingEmptySubsequences: false)
        let head = parts[0].lowercased()
        guard head == "\(Self.scheme)://pair" || head == "\(Self.scheme)://pair/" else { throw .notSaudade }
        guard parts.count == 2, text.count <= 4_000 else { throw .damaged }

        var fields: [String: String] = [:]
        for item in parts[1].split(separator: "&") {
            let pair = item.split(separator: "=", maxSplits: 1, omittingEmptySubsequences: false)
            guard pair.count == 2, let value = pair[1].removingPercentEncoding else { continue }
            fields[String(pair[0])] = value
        }
        guard let version = Int(fields["v"] ?? "") else { throw .damaged }
        guard version <= Self.version else { throw .newer }
        guard let fingerprint = Fingerprint(fields["f"] ?? ""), let code = fields["c"], !code.isEmpty else { throw .damaged }
        let given = (fields["a"] ?? "").split(separator: ",").map(String.init)
        guard !given.isEmpty else { throw .damaged }
        var addresses: [Address] = []
        for address in given.compactMap(Address.init) where !addresses.contains(address) { addresses.append(address) }
        guard !addresses.isEmpty else { throw .notPrivate }

        self.addresses = Array(addresses.prefix(16))
        self.fingerprint = fingerprint
        self.code = code
    }
}
