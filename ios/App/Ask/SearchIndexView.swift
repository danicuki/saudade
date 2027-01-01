import SaudadeCore
import SwiftUI

/// What the questions search: the words, and the meaning when the owner wants it. The index is built
/// on the computer.
struct SearchIndexView: View {
    @State private var store: IndexStore
    @Environment(Notices.self) private var notices

    init(api: API) { _store = State(initialValue: IndexStore(api: api)) }

    var body: some View {
        Loaded(loader: store.status, retry: { await store.load() }) { status in
            List {
                if let failure = store.status.failure { StaleRow(failure: failure) { await store.load() } }
                if store.isBuilding { building }
                if let trouble = store.trouble, !trouble.isEmpty {
                    Section { Label { Text(verbatim: trouble) } icon: { Image(systemName: "exclamationmark.triangle").foregroundStyle(.orange) } }
                }
                words(status)
                if status.isIndexed { meaning(status) }
            }
            .onPaper()
            .pullToRefresh { await store.load() }
        }
        .navigationTitle("What the search covers")
        .navigationBarTitleDisplayMode(.inline)
        .task { await store.load() }
        .accessibilityIdentifier("search-index")
    }

    private var building: some View {
        Section {
            VStack(alignment: .leading, spacing: 8) {
                if let progress = store.job?.progress { ProgressView(value: progress) } else { ProgressView() }
                Text(verbatim: store.job?.detail ?? String(localized: "Building the search index…")).font(.subheadline)
                if let left = store.job?.meta.secondsLeft, left > 0 {
                    Text("About \(Words.duration(Int(left))) left").font(.footnote).foregroundStyle(.secondary)
                }
            }
            .accessibilityElement(children: .combine)
            if store.job?.meta.vectors == true {
                Button(store.isStopping ? "Stopping…" : "Stop") { act { try await store.stop() } }.disabled(store.isStopping)
            }
        } footer: {
            Text("It goes on if you leave. What is already built can be searched meanwhile.")
        }
    }

    private func words(_ status: MemoryStatus) -> some View {
        Section {
            if status.isIndexed {
                LabeledContent("Passages") { Text(status.passages, format: .number) }
                if let day = Day(status.indexedOn) { LabeledContent("Last built") { Text(verbatim: day.ago()) } }
            } else {
                Text("The search is not ready yet. Until then only questions about counts and dates have an answer.")
            }
            Button(status.isIndexed ? "Read the new messages" : "Prepare the search") { act { try await store.build(meaning: false) } }
                .disabled(store.isBuilding)
        } header: {
            Text("Words")
        } footer: {
            Text("Your computer reads your messages. It may take some minutes in a large archive, and uses no model.")
        }
    }

    private func meaning(_ status: MemoryStatus) -> some View {
        Section {
            LabeledContent("Passages") { Text(verbatim: "\(status.withMeaning.formatted()) / \(status.passages.formatted())") }
            if status.hasModel == false {
                Text("Your computer does not have the model \(status.meaningModel) yet. Download it there, in Ask.").foregroundStyle(.secondary)
            } else if !status.hasAllMeaning {
                Button(status.withMeaning > 0 ? "Go on" : "Turn on the search by meaning") { act { try await store.build(meaning: true) } }
                    .disabled(store.isBuilding)
            }
        } header: {
            Text("Meaning")
        } footer: {
            if let seconds = status.secondsLeft, seconds > 0, !status.hasAllMeaning {
                Text("It also finds what was said in other words. Your computer needs about \(Words.duration(Int(seconds))), and you can stop and go on later.")
            } else {
                Text("It also finds what was said in other words.")
            }
        }
    }

    private func act(_ work: @escaping @MainActor () async throws -> Void) {
        Task { do { try await work() } catch { notices.complain(error) } }
    }
}

/// The questions whose answers the owner called right or wrong. They teach the computer.
struct MarkedAnswersView: View {
    let api: API
    @State private var marked = Loader<MarkedQuestions>()
    @State private var opened: AskStore.Asked?
    @Environment(AskStore.self) private var store
    @Environment(Notices.self) private var notices

    var body: some View {
        Loaded(loader: marked, retry: load) { found in
            if found.marked.isEmpty {
                ContentUnavailableView("No answer marked yet", systemImage: "checkmark.seal",
                                       description: Text("Say under an answer whether it is right or wrong. The questions stay here, to ask again."))
            } else {
                List {
                    if let failure = marked.failure { StaleRow(failure: failure, retry: load) }
                    ForEach(found.marked) { question in
                        Button { ask(question) } label: { line(question) }
                            .buttonStyle(.plain)
                            .accessibilityHint("Asks it again.")
                            .swipeActions(edge: .trailing) {
                                Button("Take the mark off", systemImage: "xmark") { unmark(question) }.tint(.red)
                            }
                    }
                }
                .onPaper()
                .pullToRefresh { await load() }
            }
        }
        .navigationTitle("Answers you marked")
        .navigationBarTitleDisplayMode(.inline)
        .navigationDestination(item: $opened) { AnswerView(asked: $0, api: api) }
        .task { await load() }
    }

    private func line(_ question: MarkedQuestion) -> some View {
        HStack(alignment: .firstTextBaseline, spacing: 12) {
            Image(systemName: question.isRight ? "checkmark.circle.fill" : "xmark.circle.fill")
                .foregroundStyle(question.isRight ? .green : .red)
                .accessibilityLabel(question.isRight ? Text("Right") : Text("Wrong"))
            VStack(alignment: .leading, spacing: 3) {
                Text(verbatim: question.question).font(.headline).bookish()
                if let name = question.personName { Text("about \(name)").font(.subheadline).foregroundStyle(.secondary) }
                if let expected = question.expected, !expected.isEmpty { Text("Right would be: \(expected)").font(.subheadline).foregroundStyle(.secondary) }
            }
            Spacer(minLength: 0)
        }
        .contentShape(.rect)
        .accessibilityElement(children: .combine)
    }

    private func load() async { await marked.load { [api] in try await api.markedQuestions() } }

    private func ask(_ question: MarkedQuestion) {
        let person = question.uid.map { PersonLink(uid: $0, name: question.personName ?? "") }
        Task {
            do {
                opened = try await store.ask(Question(question.question, person: person, groups: question.groups, deep: question.route == "pesquisa"))
            } catch {
                notices.complain(error)
            }
        }
    }

    private func unmark(_ question: MarkedQuestion) {
        Task {
            do {
                try await api.unmark(question.id)
                await load()
            } catch {
                notices.complain(error)
            }
        }
    }
}
