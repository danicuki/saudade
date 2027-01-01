import SaudadeCore
import SwiftUI
import UIKit

/// Asks once more before connecting, because a link can also come from a message or a web page, and
/// then looks for the computer.
struct PairingSheet: View {
    let link: PairingLink

    @Environment(Session.self) private var session
    @Environment(\.dismiss) private var dismiss
    @State private var work: Task<Void, Never>?
    @State private var failure: Failure?
    @State private var done = false

    var body: some View {
        NavigationStack {
            VStack(spacing: 20) {
                Spacer()
                Image(systemName: done ? "checkmark.circle.fill" : "desktopcomputer")
                    .font(.system(size: 56))
                    .foregroundStyle(.tint)
                    .accessibilityHidden(true)
                if work != nil {
                    Text("Looking for your computer…").font(.title2.weight(.semibold))
                    Text("If iOS asks about devices on your local network, allow it: that is how this app reaches your computer.")
                        .foregroundStyle(.secondary)
                    ProgressView()
                } else if let failure {
                    Text(verbatim: title(failure)).font(.title2.weight(.semibold))
                    Text(verbatim: detail(failure)).foregroundStyle(.secondary)
                } else {
                    Text("Connect to this computer?").font(.title2.weight(.semibold))
                    Text("Go on only if this code is on the screen of your own computer.").foregroundStyle(.secondary)
                    Text(verbatim: link.addresses.map(\.description).joined(separator: "\n"))
                        .font(.footnote.monospaced())
                        .foregroundStyle(.secondary)
                }
                Spacer()
                if work == nil {
                    Button {
                        start()
                    } label: {
                        Group { if failure == nil { Text("Connect") } else { Text("Try again") } }.frame(maxWidth: .infinity)
                    }
                    .prominent()
                    .controlSize(.large)
                }
            }
            .multilineTextAlignment(.center)
            .padding(24)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) { Button("Cancel") { dismiss() } }
            }
        }
        .presentationDetents([.medium, .large])
        .interactiveDismissDisabled(work != nil)
        .sensoryFeedback(.success, trigger: done)
        .onDisappear { work?.cancel() }
    }

    private func start() {
        failure = nil
        work = Task {
            do {
                try await session.pair(link, name: UIDevice.current.name, model: Self.model)
                done = true
                dismiss()
            } catch {
                if !error.isCancellation { failure = Failure(error) }
            }
            work = nil
        }
    }

    private func title(_ failure: Failure) -> String {
        if case .refused(_, "pair") = failure { return String(localized: "This code is no longer good") }
        return Trouble(failure).title
    }

    private func detail(_ failure: Failure) -> String {
        switch failure {
        case .refused(_, "pair"):
            String(localized: "A code works once and for ten minutes. Ask your computer for a new one.")
        case .unreachable:
            String(localized: "Check that this iPhone and the computer are on the same network, and that Settings > Privacy & Security > Local Network lets Saudade in.")
        default:
            Trouble(failure).detail
        }
    }

    /// "iPhone16,1": tells this phone apart in the computer's list.
    private static var model: String {
        if let simulated = ProcessInfo.processInfo.environment["SIMULATOR_MODEL_IDENTIFIER"] { return simulated }
        var system = utsname()
        uname(&system)
        return withUnsafeBytes(of: &system.machine) { bytes in
            String(decoding: bytes.prefix { $0 != 0 }, as: UTF8.self)
        }
    }
}
