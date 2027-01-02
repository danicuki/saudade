import SaudadeCore
import SwiftUI

/// What only the owner can decide, by kind, and the decisions the map does not follow yet.
struct ReviewView: View {
    let api: API
    @State private var pairs = Loader<PairsPage>()
    @State private var counts = Loader<ReviewCounts>()
    @State private var relations = Loader<RelationQuestions>()
    @State private var work: MapWork
    @Environment(Notices.self) private var notices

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
                if let total = relations.value?.total, total > 0 {
                    Section("Who they are to each other") { row("How are they related?", "person.line.dotted.person", total, .relations) }
                }
                Section { NavigationLink(value: Route.quality) { Label("How often it was right", systemImage: "checkmark.seal") } }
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
        if !work.isRunning, page.toApply > 0 {
            Section {
                Button("Apply \(page.toApply) decisions", systemImage: "arrow.triangle.2.circlepath") {
                    Task { do { try await work.start { try await $0.applyDecisions() } } catch { notices.complain(error) } }
                }
                .accessibilityIdentifier("apply")
            } footer: {
                Text("They are saved. To show in the map, your computer puts the people together again, in about a minute.")
            }
        }
        WorkSection(work: work)
    }

    private func load() async {
        async let first: Void = pairs.load { [api] in try await api.pairs(1) }
        async let second: Void = counts.load { [api] in try await api.reviewCounts() }
        async let third: Void = relations.load { [api] in try await api.relationQuestions(1) }
        _ = await (first, second, third)
    }
}
