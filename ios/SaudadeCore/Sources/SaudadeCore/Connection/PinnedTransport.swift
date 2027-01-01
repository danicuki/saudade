#if canImport(Security) && canImport(CryptoKit)
import Foundation
import Security

/// HTTPS to the computer and to nothing else: the certificate must be the one of the pairing code,
/// whatever the address. Answers live in memory: no cache, no cookies, nothing on disk.
public final class PinnedTransport: NSObject, Transport, URLSessionTaskDelegate, @unchecked Sendable {
    private let fingerprint: Fingerprint
    private let lock = NSLock()
    /// The addresses that last showed another certificate (a stranger with the same home address).
    private var strangers: Set<String> = []
    private var session: URLSession!

    public init(fingerprint: Fingerprint) {
        self.fingerprint = fingerprint
        super.init()
        let settings = URLSessionConfiguration.ephemeral
        settings.urlCache = nil
        settings.httpCookieStorage = nil
        settings.httpShouldSetCookies = false
        settings.urlCredentialStorage = nil
        settings.requestCachePolicy = .reloadIgnoringLocalCacheData
        settings.tlsMinimumSupportedProtocolVersion = .TLSv12
        settings.waitsForConnectivity = false
        settings.connectionProxyDictionary = [:]   // straight to the computer: no proxy learns of it
        session = URLSession(configuration: settings, delegate: self, delegateQueue: nil)
    }

    /// Ends the connections. The session holds its delegate until then.
    public func close() { session.invalidateAndCancel() }

    public func send(_ request: Request, to address: Address, token: String?, language: String) async throws -> Response {
        guard let url = URL(string: "https://\(address)\(request.target)") else { throw TransportProblem.notReached }
        var ask = URLRequest(url: url, timeoutInterval: request.timeout)
        ask.httpMethod = request.method.rawValue
        ask.setValue("application/json", forHTTPHeaderField: "Accept")
        ask.setValue(language, forHTTPHeaderField: "X-Contatos-Lang")
        if let token { ask.setValue("Bearer \(token)", forHTTPHeaderField: "Authorization") }
        if let body = request.body {
            ask.setValue("application/json", forHTTPHeaderField: "Content-Type")
            ask.httpBody = body
        }
        forget(stranger: address)
        do {
            let (data, answer) = try await session.data(for: ask)
            guard let answer = answer as? HTTPURLResponse else { throw TransportProblem.interrupted }
            return Response(status: answer.statusCode, data: data)
        } catch let error as URLError {
            if isStranger(address) { throw TransportProblem.otherCertificate }
            if error.code == .cancelled { throw CancellationError() }
            throw Self.problem(error.code)
        }
    }

    static func problem(_ code: URLError.Code) -> TransportProblem {
        switch code {
        case .cannotConnectToHost, .cannotFindHost, .dnsLookupFailed, .notConnectedToInternet, .internationalRoamingOff,
             .dataNotAllowed, .secureConnectionFailed, .appTransportSecurityRequiresSecureConnection, .badURL,
             .serverCertificateUntrusted, .serverCertificateHasBadDate, .serverCertificateNotYetValid,
             .serverCertificateHasUnknownRoot, .clientCertificateRejected, .callIsActive:
            .notReached
        default:
            .interrupted
        }
    }

    // The one check that matters: is this the certificate of the pairing code?
    public func urlSession(
        _ session: URLSession, didReceive challenge: URLAuthenticationChallenge,
        completionHandler: @escaping @Sendable (URLSession.AuthChallengeDisposition, URLCredential?) -> Void
    ) {
        let space = challenge.protectionSpace
        guard space.authenticationMethod == NSURLAuthenticationMethodServerTrust, let trust = space.serverTrust else {
            return completionHandler(.cancelAuthenticationChallenge, nil)
        }
        if let leaf = (SecTrustCopyCertificateChain(trust) as? [SecCertificate])?.first,
           fingerprint.matches(certificate: SecCertificateCopyData(leaf) as Data) {
            completionHandler(.useCredential, URLCredential(trust: trust))
        } else {
            lock.withLock { _ = strangers.insert("\(space.host):\(space.port)") }
            completionHandler(.cancelAuthenticationChallenge, nil)
        }
    }

    // The computer never sends the phone elsewhere.
    public func urlSession(
        _ session: URLSession, task: URLSessionTask, willPerformHTTPRedirection response: HTTPURLResponse,
        newRequest request: URLRequest, completionHandler: @escaping @Sendable (URLRequest?) -> Void
    ) {
        completionHandler(nil)
    }

    private func key(_ address: Address) -> String { "\(address.host):\(address.port)" }
    private func forget(stranger address: Address) { lock.withLock { _ = strangers.remove(key(address)) } }
    private func isStranger(_ address: Address) -> Bool { lock.withLock { strangers.contains(key(address)) } }
}
#endif
