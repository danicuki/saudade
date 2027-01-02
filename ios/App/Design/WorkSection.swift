import SaudadeCore
import SwiftUI

/// A work on the computer, in a list: how far it is, and then how it ended.
struct WorkSection: View {
    let work: MapWork
    var stop: (@MainActor () -> Void)?
    @Environment(Session.self) private var session

    var body: some View {
        if work.isRunning {
            Section {
                VStack(alignment: .leading, spacing: 8) {
                    if let progress = work.job?.progress { ProgressView(value: progress) } else { ProgressView() }
                    Text(verbatim: work.job?.detail ?? String(localized: "Your computer is working…")).font(.subheadline)
                }
                .accessibilityElement(children: .combine)
                if let stop { Button("Stop", systemImage: "stop.circle", action: stop) }
            } footer: {
                Text("It goes on if you leave.")
            }
        } else if let outcome = work.outcome {
            Section {
                switch outcome {
                case .done(let message):
                    Label { Text(verbatim: message.map(session.text) ?? String(localized: "Ready")) } icon: { Image(systemName: "checkmark.circle").foregroundStyle(.green) }
                case .failed(let text):
                    Label("It did not work", systemImage: "exclamationmark.triangle")
                    if !text.isEmpty { Text(verbatim: text).font(.footnote).foregroundStyle(.secondary) }
                }
            }
        }
    }
}
