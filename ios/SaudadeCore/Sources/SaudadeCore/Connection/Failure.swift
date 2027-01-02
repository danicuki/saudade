import Foundation

/// Why a screen has nothing to show, in the terms the person can act on. The words are the app's.
public enum Failure: Error, Equatable, Sendable {
    /// No address answered: the computer is off, asleep, or this phone is on another network.
    case unreachable
    /// Addresses answered, but none is the computer of the pairing.
    case otherComputer
    /// The connection broke after the question was sent: it may or may not have been done.
    case interrupted
    /// This phone was removed on the computer.
    case removed
    /// The computer is busy writing: try again shortly.
    case busy
    /// The computer is newer than this app can read.
    case appTooOld
    /// This part of Saudade is not ready on that computer.
    case unavailable
    /// The computer said no, with its own text.
    case refused(text: String, code: String)
    /// An address asked for one person is on the page of another.
    case onAnotherPage(text: String, PersonLink)
    /// An answer that is not what was expected.
    case unreadable

    public init(_ error: any Error) {
        switch error {
        case let failure as Failure: self = failure
        case TransportProblem.otherCertificate: self = .otherComputer
        case TransportProblem.interrupted: self = .interrupted
        case is TransportProblem: self = .unreachable
        default: self = .unreadable
        }
    }

    /// The failure of an answer that is not a success.
    init(_ response: Response) {
        let refusal = (try? JSONDecoder().decode(Refusal.self, from: response.data)) ?? .fallback
        switch (response.status, refusal.code) {
        case (401, _), (_, "key"): self = .removed
        case (503, _): self = .busy
        default: self = refusal.other.map { .onAnotherPage(text: refusal.error, $0) } ?? .refused(text: refusal.error, code: refusal.code)
        }
    }
}

extension Error {
    /// The question was dropped on purpose (the person typed another letter, left the screen).
    public var isCancellation: Bool { self is CancellationError }
}
