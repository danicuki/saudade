import Foundation
import Observation

/// One answer a screen shows: what came last, whether it is being asked for again, and what went
/// wrong the last time. While a new answer is on its way, or when it fails, the old one stays.
@MainActor @Observable
public final class Loader<Value: Sendable> {
    public private(set) var value: Value?
    public private(set) var failure: Failure?
    public private(set) var isLoading = false
    @ObservationIgnored private var turn = 0

    public init(_ value: Value? = nil) { self.value = value }

    /// Asks. An answer that arrives after a newer question is dropped.
    public func load(_ ask: @Sendable () async throws -> Value) async {
        turn += 1
        let mine = turn
        isLoading = true
        do {
            let fresh = try await ask()
            guard mine == turn else { return }
            value = fresh
            failure = nil
        } catch {
            guard mine == turn else { return }
            if !error.isCancellation { failure = Failure(error) }
        }
        isLoading = false
    }

    /// A change the computer already confirmed, shown without asking again.
    public func set(_ value: Value) {
        turn += 1
        self.value = value
        failure = nil
        isLoading = false
    }
}
