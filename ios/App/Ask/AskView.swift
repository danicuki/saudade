import SaudadeCore
import SwiftUI

struct AskTab: View {
    let api: API

    var body: some View {
        NavigationStack {
            AskView(api: api)
                .navigationBarTitleDisplayMode(.large)
                .routes(api)
        }
    }
}

extension AskStore.Memory {
    /// Only the numbers of the works: the questions and the answers stay on the computer.
    static let phone = AskStore.Memory(
        load: { UserDefaults.standard.stringArray(forKey: "asked") ?? [] },
        save: { UserDefaults.standard.set($0, forKey: "asked") })
}

/// A question to the whole archive, or about one person. The questions asked before stay below, each
/// with its answer or how far it is.
struct AskView: View {
    let api: API
    private let about: PersonLink?
    @Environment(AskStore.self) private var store
    @Environment(Notices.self) private var notices
    @State private var draft: Question
    @State private var opened: AskStore.Asked?
    @State private var isSending = false
    @FocusState private var isWriting: Bool

    init(api: API, about: PersonLink? = nil) {
        self.api = api
        self.about = about
        _draft = State(initialValue: Question(person: about))
    }

    var body: some View {
        List {
            Section { composer } footer: {
                Text("The answer shows the messages it rests on, or says it found nothing. Your computer does all the work.")
            }
            if shown.isEmpty { suggestions } else { questions }
            if about == nil {
                Section {
                    NavigationLink(value: Route.markedAnswers) { Label("Answers you marked", systemImage: "checkmark.seal") }
                    NavigationLink(value: Route.searchIndex) { Label("What the search covers", systemImage: "text.magnifyingglass") }
                }
            }
        }
        .onPaper()
        .scrollDismissesKeyboard(.interactively)
        .navigationTitle(about.map { Text("Ask about \($0.name)") } ?? Text("Ask"))
        .navigationDestination(item: $opened) { AnswerView(asked: $0, api: api) }
        .task { await store.comeBack() }
        .accessibilityIdentifier("ask")
    }

    private var shown: [AskStore.Asked] {
        guard let about else { return store.asked }
        return store.asked.filter { $0.question?.person?.uid == about.uid }
    }

    // MARK: Writing

    @ViewBuilder private var composer: some View {
        TextField("Ask anything about your messages", text: $draft.text, axis: .vertical)
            .lineLimit(2...8)
            .focused($isWriting)
            .accessibilityIdentifier("question")
        Toggle("Look in groups too", isOn: $draft.groups).font(.subheadline)
        Button { send(draft) } label: {
            HStack {
                if isSending { ProgressView().tint(.white) } else { Image(systemName: "arrow.up") }
                Text("Ask")
            }
            .frame(maxWidth: .infinity)
        }
        .prominent()
        .disabled(!draft.isReady || isSending)
        .accessibilityIdentifier("send")
    }

    private func send(_ question: Question) {
        isWriting = false
        isSending = true
        Task {
            do {
                opened = try await store.ask(question)
                draft = Question(person: about, groups: draft.groups)
            } catch {
                notices.complain(error)
            }
            isSending = false
        }
    }

    // MARK: What to ask

    /// Questions ready to send, and the start of others: the person ends them.
    private var suggestions: some View {
        Section("You can ask") {
            ForEach(about == nil ? Self.whole : Self.wholeAboutOne, id: \.self) { text in
                Button { send(Question(text, person: about)) } label: { suggestion(text, "arrow.up.circle") }
            }
            ForEach(about == nil ? Self.started : Self.startedAboutOne, id: \.self) { text in
                Button {
                    draft.text = text + " "
                    isWriting = true
                } label: {
                    suggestion(text + "…", "pencil")
                }
            }
        }
        .disabled(isSending)
    }

    private func suggestion(_ text: String, _ symbol: String) -> some View {
        Label { Text(verbatim: text).foregroundStyle(.primary) } icon: { Image(systemName: symbol) }
    }

    private static var whole: [String] {
        [String(localized: "Who did I talk to the most in 2020?"), String(localized: "Who do I owe a reply to for more than 30 days?"),
         String(localized: "Who have I not talked to for over a year?"), String(localized: "The emails of the 10 closest people")]
    }

    private static var started: [String] {
        [String(localized: "When did I first write to"), String(localized: "Who knows about")]
    }

    private static var wholeAboutOne: [String] {
        [String(localized: "When did we first talk?"), String(localized: "In which year did we talk the most?")]
    }

    private static var startedAboutOne: [String] { [String(localized: "What did we say about")] }

    private var questions: some View {
        Section("Your questions") {
            ForEach(shown) { one in
                Button { opened = one } label: { AskedLine(asked: one) }
                    .buttonStyle(.plain)
                    .swipeActions(edge: .trailing) {
                        Button("Remove", systemImage: "trash", role: .destructive) { store.forget(one) }
                    }
                    .accessibilityIdentifier("asked-row")
            }
        }
    }
}

/// A question of the list, with the start of its answer.
private struct AskedLine: View {
    let asked: AskStore.Asked

    var body: some View {
        HStack(spacing: 10) {
            VStack(alignment: .leading, spacing: 3) {
                Text(verbatim: Words.question(asked)).font(.headline).bookish().lineLimit(2)
                Group {
                    if let answer = asked.answer {
                        Text(verbatim: answer.body.split(separator: "\n").first.map(String.init) ?? "").lineLimit(2)
                    } else if asked.isWaiting {
                        Text(verbatim: Words.step(asked))
                    } else {
                        Text("No answer")
                    }
                }
                .font(.subheadline)
                .foregroundStyle(.secondary)
            }
            Spacer(minLength: 0)
            if asked.isWaiting { ProgressView() } else {
                Image(systemName: "chevron.forward").font(.footnote.weight(.semibold)).foregroundStyle(.tertiary).accessibilityHidden(true)
            }
        }
        .contentShape(.rect)
        .accessibilityElement(children: .combine)
        .accessibilityAddTraits(.isButton)
    }
}

extension Words {
    @MainActor static func question(_ asked: AskStore.Asked) -> String { asked.question?.text ?? String(localized: "A question you asked before") }

    /// What the computer is doing for a question.
    @MainActor static func step(_ asked: AskStore.Asked) -> String {
        if asked.failure != nil { return String(localized: "Waiting for your computer…") }
        if let detail = asked.job?.detail, !detail.isEmpty { return detail }
        return switch asked.job?.done ?? 0 {
        case 0: String(localized: "Reading the question…")
        case 1: String(localized: "Searching the archive…")
        case 2, 3: String(localized: "The model on your computer is reading the messages…")
        default: String(localized: "Checking the quotes…")
        }
    }
}
