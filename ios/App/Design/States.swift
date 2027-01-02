import SaudadeCore
import SwiftUI

/// What to tell the person when something did not work, and what to look at.
struct Trouble: Equatable {
    let title: String
    let detail: String
    let symbol: String

    init(_ failure: Failure) {
        switch failure {
        case .unreachable:
            title = String(localized: "Your computer is not reachable")
            detail = String(localized: "Check that it is on, that Saudade is open on it, and that this iPhone is on the same network or on your private network (Tailscale or VPN).")
            symbol = "wifi.exclamationmark"
        case .otherComputer:
            title = String(localized: "This is not your computer")
            detail = String(localized: "Something else answered at its address, so nothing was sent. If you set Saudade up again, pair this iPhone again.")
            symbol = "exclamationmark.shield"
        case .interrupted:
            title = String(localized: "The connection was cut")
            detail = String(localized: "The change may or may not have been saved. Look again before repeating it.")
            symbol = "bolt.horizontal"
        case .removed:
            title = String(localized: "This iPhone was removed")
            detail = String(localized: "Pair it again with your computer to go on.")
            symbol = "iphone.slash"
        case .busy:
            title = String(localized: "Your computer is busy")
            detail = String(localized: "It is saving other work. Try again in a moment.")
            symbol = "hourglass"
        case .appTooOld:
            title = String(localized: "This app is out of date")
            detail = String(localized: "The Saudade on your computer is newer. Install the new version of this app.")
            symbol = "arrow.down.app"
        case .unavailable:
            title = String(localized: "Not ready yet")
            detail = String(localized: "Your computer has not prepared this part.")
            symbol = "clock"
        case .refused(_, Examples.readOnly):
            title = String(localized: "These are examples")
            detail = String(localized: "Nothing is saved here. Pair this iPhone with your computer to use your own map.")
            symbol = "theatermasks"
        case .refused(_, Examples.leftOut):
            title = String(localized: "Not in the examples")
            detail = String(localized: "Only some of the invented people have a page.")
            symbol = "theatermasks"
        case .refused(_, Examples.noAnswer):
            title = String(localized: "Not in the examples")
            detail = String(localized: "They answer only a few questions. Your computer answers any question.")
            symbol = "theatermasks"
        case .refused(_, "not_found"):
            title = String(localized: "Not here any more")
            detail = String(localized: "It may have been joined with another person, or left the map.")
            symbol = "questionmark.circle"
        case .refused(let text, _), .onAnotherPage(let text, _):
            title = String(localized: "It did not work")
            detail = text.isEmpty ? String(localized: "Your computer could not answer this.") : text
            symbol = "exclamationmark.triangle"
        case .unreadable:
            title = String(localized: "It did not work")
            detail = String(localized: "The answer could not be read. This app and your computer may have different versions.")
            symbol = "exclamationmark.triangle"
        }
    }
}

/// A whole screen with nothing to show because of a failure.
struct TroubleView: View {
    let failure: Failure
    let retry: @MainActor () async -> Void

    var body: some View {
        let trouble = Trouble(failure)
        ContentUnavailableView {
            Label(trouble.title, systemImage: trouble.symbol)
        } description: {
            Text(verbatim: trouble.detail)
        } actions: {
            RetryButton(retry: retry).prominent()
        }
        .accessibilityIdentifier("trouble")
    }
}

struct RetryButton: View {
    let retry: @MainActor () async -> Void
    @State private var isTrying = false

    var body: some View {
        Button {
            isTrying = true
            Task {
                await retry()
                isTrying = false
            }
        } label: {
            if isTrying { ProgressView() } else { Text("Try again") }
        }
        .disabled(isTrying)
    }
}

/// One answer of the computer: waiting, failed, or there.
struct Loaded<Value: Sendable, Content: View>: View {
    let loader: Loader<Value>
    let retry: @MainActor () async -> Void
    @ViewBuilder let content: (Value) -> Content

    var body: some View {
        Group {
            if let value = loader.value {
                content(value)
            } else if let failure = loader.failure {
                TroubleView(failure: failure, retry: retry)
            } else {
                ProgressView().controlSize(.large).frame(maxWidth: .infinity, maxHeight: .infinity)
            }
        }
        .background(Color.paper)
    }
}

/// A line on top of a list that could not be brought up to date: what it shows is what came before.
struct StaleRow: View {
    let failure: Failure
    let retry: @MainActor () async -> Void

    var body: some View {
        let trouble = Trouble(failure)
        VStack(alignment: .leading, spacing: 6) {
            Label(trouble.title, systemImage: trouble.symbol).font(.subheadline.weight(.semibold))
            Text("This is what it said last.").font(.subheadline).foregroundStyle(.secondary)
            RetryButton(retry: retry).buttonStyle(.bordered).controlSize(.small)
        }
        .padding(.vertical, 4)
    }
}

extension View {
    /// Pull to refresh that finishes its work even when the list is redrawn meanwhile.
    func pullToRefresh(_ work: @escaping @MainActor () async -> Void) -> some View {
        refreshable { await Task { await work() }.value }
    }
}
