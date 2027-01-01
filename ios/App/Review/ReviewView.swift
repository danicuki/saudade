import SaudadeCore
import SwiftUI

/// What only the owner can decide, by kind, and the decisions the map does not follow yet.
struct ReviewView: View {
    let api: API
    @State private var pairs = Loader<PairsPage>()
    @State private var counts = Loader<ReviewCounts>()
    @State private var work: MapWork
    @Environment(Notices.self) private var notices
    @Environment(Session.self) private var session

    init(api: API) {
        self.api = api
        _work = State(initialValue: MapWork(api: api))
    }

    var body: some View {
        Loaded(loader: pairs, retry: load) { page in
            List {
                if let failure = pairs.failure { StaleRow(failure: failure, retry: load) }
                apply(page)
                who(page)
                if let counts = counts.value, counts.roles > 0 {
                    Section("Who they are to you") { row("Uncertain roles", "questionmark.bubble", counts.roles, .uncertainRoles) }
                }
            }
            .onPaper()
            .pullToRefresh { await load() }
        }
        .navigationTitle("Review")
        .task {
            await load()
            await work.look()
        }
        .onChange(of: work.outcome) { if work.outcome != nil { Task { await load() } } }
        .accessibilityIdentifier("review")
    }

    @ViewBuilder private func who(_ page: PairsPage) -> some View {
        let joined = counts.value?.joined ?? 0
        if page.pending + page.likely + page.whoIs.groups + page.sameName.groups + joined == 0 {
            Section { Label("No question about who is who", systemImage: "checkmark.circle").foregroundStyle(.secondary) }
        } else {
            Section {
                if page.pending > 0 { row("The same person?", "person.2", page.pending, .pairs) }
                if page.likely > 0 { row("Almost certain, many at once", "checklist", page.likely, .likely) }
                if page.whoIs.groups > 0 { row("Who is this?", "person.fill.questionmark", page.whoIs.groups, .whoIs) }
                if page.sameName.groups > 0 { row("Many with the same name", "person.3", page.sameName.groups, .sameName) }
                if joined > 0 { row("Joined by the computer", "arrow.triangle.merge", joined, .joined) }
            } header: {
                Text("Who is who")
            } footer: {
                if page.decidedToday > 0 { Text("\(page.decidedToday) decided today") }
            }
        }
    }

    private func row(_ title: LocalizedStringKey, _ symbol: String, _ count: Int, _ route: Route) -> some View {
        NavigationLink(value: route) {
            LabeledContent { Text(count, format: .number).monospacedDigit() } label: { Label(title, systemImage: symbol) }
        }
    }

    // MARK: Making the map follow

    @ViewBuilder private func apply(_ page: PairsPage) -> some View {
        if work.isRunning {
            Section {
                VStack(alignment: .leading, spacing: 8) {
                    if let progress = work.job?.progress { ProgressView(value: progress) } else { ProgressView() }
                    Text(verbatim: work.job?.detail ?? String(localized: "Your computer is working…")).font(.subheadline)
                }
                .accessibilityElement(children: .combine)
            } footer: {
                Text("It goes on if you leave.")
            }
        } else if page.toApply > 0 {
            Section {
                Button("Apply \(page.toApply) decisions", systemImage: "arrow.triangle.2.circlepath") {
                    Task { do { try await work.start { try await $0.applyDecisions() } } catch { notices.complain(error) } }
                }
                .accessibilityIdentifier("apply")
            } footer: {
                Text("They are saved. To show in the map, your computer puts the people together again, in about a minute.")
            }
        }
        switch work.outcome {
        case .done(let message):
            Section { Label { Text(verbatim: message.map(session.text) ?? String(localized: "Ready")) } icon: { Image(systemName: "checkmark.circle").foregroundStyle(.green) } }
        case .failed(let text):
            Section {
                Label("It did not work", systemImage: "exclamationmark.triangle")
                if !text.isEmpty { Text(verbatim: text).font(.footnote).foregroundStyle(.secondary) }
            }
        case nil:
            EmptyView()
        }
    }

    private func load() async {
        async let first: Void = pairs.load { [api] in try await api.pairs(1) }
        async let second: Void = counts.load { [api] in try await api.reviewCounts() }
        _ = await (first, second)
    }
}
