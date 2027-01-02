import SaudadeCore
import SwiftUI

/// How often the computer was right, by what the owner marked and decided.
struct QualityView: View {
    let api: API
    @State private var quality = Loader<Quality>()

    var body: some View {
        Loaded(loader: quality, retry: load) { quality in
            List {
                if let failure = self.quality.failure { StaleRow(failure: failure, retry: load) }
                marks(quality.marks)
                decisions(quality.decisions)
                Section {
                    NavigationLink(value: Route.comments) { Label("Your comments", systemImage: "exclamationmark.bubble") }
                }
            }
            .onPaper()
            .pullToRefresh { await load() }
        }
        .navigationTitle("How often it was right")
        .navigationBarTitleDisplayMode(.inline)
        .task { await load() }
        .accessibilityIdentifier("quality")
    }

    private func load() async { await quality.load { [api] in try await api.quality() } }

    private func marks(_ marks: Quality.Marks) -> some View {
        Section {
            mark(Text("Facts"), marks.facts)
            mark(Text("Topics"), marks.topics)
            mark(Text("Stories"), marks.stories)
            mark(Text("People suggested for campaigns"), marks.suggestions)
        } header: {
            Text("What you marked")
        } footer: {
            Text("On a person's page, swipe a fact or a topic to say if it is right. The marks measure the answers.")
        }
    }

    private func mark(_ name: Text, _ mark: Quality.Mark) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            HStack {
                name
                Spacer()
                if let share = mark.share { Text(share, format: .percent.precision(.fractionLength(0))).monospacedDigit().foregroundStyle(.secondary) }
            }
            if let share = mark.share {
                ProgressView(value: share).tint(.green).accessibilityHidden(true)
                Text("right: \(mark.right), wrong: \(mark.wrong)").font(.footnote).foregroundStyle(.secondary)
            } else {
                Text("Nothing marked yet").font(.footnote).foregroundStyle(.secondary)
            }
        }
        .accessibilityElement(children: .combine)
    }

    private func decisions(_ decisions: Quality.Decisions) -> some View {
        Section("What you decided") {
            count(Text("Pairs of addresses: the same person"), decisions.same)
            count(Text("Pairs of addresses: different people"), decisions.different)
            count(Text("People whose roles you confirmed"), decisions.rolesConfirmed)
            count(Text("People whose roles you changed"), decisions.rolesChanged)
        }
    }

    private func count(_ name: Text, _ count: Int) -> some View {
        LabeledContent { Text(count, format: .number).monospacedDigit() } label: { name }
    }
}
