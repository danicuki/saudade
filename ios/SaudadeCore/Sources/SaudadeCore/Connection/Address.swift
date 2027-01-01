import Foundation

/// Where the computer listens: a host and a port, as the pairing code and `hello` write them
/// ("192.168.1.20:8768", "[fd7a::5]:8768", "my-computer.local:8768").
public struct Address: Hashable, Sendable, Codable, CustomStringConvertible {
    public let host: String
    public let port: Int

    /// nil when the text is not an address, or when it is on the public internet: Saudade is only
    /// ever reached on the home network or on a private network of the person's own.
    public init?(_ text: String) {
        let text = text.trimmingCharacters(in: .whitespaces).lowercased()
        let host: String, port: Substring
        if text.hasPrefix("[") {
            guard let close = text.firstIndex(of: "]"), text[close...].hasPrefix("]:") else { return nil }
            host = String(text[text.index(after: text.startIndex)..<close])
            port = text[text.index(close, offsetBy: 2)...]
            guard host.contains(":"), Self.isPrivateIPv6(host) else { return nil }
        } else {
            let parts = text.split(separator: ":", omittingEmptySubsequences: false)
            guard parts.count == 2 else { return nil }
            host = String(parts[0])
            port = parts[1]
            guard Self.isPrivateIPv4(host) ?? Self.isPrivateName(host) else { return nil }
        }
        guard !port.isEmpty, port.allSatisfy(\.isASCIIDigit), let number = Int(port), (1...65_535).contains(number)
        else { return nil }
        self.host = host
        self.port = number
    }

    public var description: String { host.contains(":") ? "[\(host)]:\(port)" : "\(host):\(port)" }

    public init(from decoder: any Decoder) throws {
        let box = try decoder.singleValueContainer()
        guard let address = Address(try box.decode(String.self)) else {
            throw DecodingError.dataCorruptedError(in: box, debugDescription: "not a private address")
        }
        self = address
    }

    public func encode(to encoder: any Encoder) throws {
        var box = encoder.singleValueContainer()
        try box.encode(description)
    }

    /// nil when the host is not four numbers.
    private static func isPrivateIPv4(_ host: String) -> Bool? {
        let parts = host.split(separator: ".", omittingEmptySubsequences: false)
        guard parts.allSatisfy({ !$0.isEmpty && $0.allSatisfy(\.isASCIIDigit) }) else { return nil }
        let numbers = parts.compactMap { UInt8($0) }
        guard parts.count == 4, numbers.count == 4 else { return false }
        switch (numbers[0], numbers[1]) {
        case (10, _), (127, _), (192, 168), (169, 254): return true
        case (172, 16...31): return true
        case (100, 64...127): return true   // Tailscale and the like
        default: return false
        }
    }

    private static func isPrivateIPv6(_ host: String) -> Bool {
        guard host.allSatisfy({ $0.isHexDigit || $0 == ":" }) else { return false }
        if host == "::1" { return true }
        guard let first = host.split(separator: ":", omittingEmptySubsequences: false).first,
              first.count == 4, let head = UInt16(first, radix: 16) else { return false }
        return head & 0xfe00 == 0xfc00 || head & 0xffc0 == 0xfe80   // fc00::/7 and fe80::/10
    }

    /// A name only the home network or a private network knows.
    private static func isPrivateName(_ host: String) -> Bool {
        let labels = host.split(separator: ".", omittingEmptySubsequences: false)
        guard labels.allSatisfy({ label in
            !label.isEmpty && label.count <= 63 && !label.hasPrefix("-") && !label.hasSuffix("-")
                && label.allSatisfy { $0.isASCII && ($0.isLetter || $0.isNumber || $0 == "-") }
        }) else { return false }
        return labels.count == 1 || ["local", "lan", "internal"].contains(labels.last ?? "")
            || host.hasSuffix(".home.arpa") || host.hasSuffix(".ts.net")
    }
}

extension Character {
    var isASCIIDigit: Bool { ("0"..."9").contains(self) }
}
