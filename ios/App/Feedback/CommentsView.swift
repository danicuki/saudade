import SaudadeCore
import SwiftUI

/// What the owner wrote about the screens: read again, copied, settled and erased.
struct CommentsView: View {
    private let api: API
    @State private var store: CommentsStore
    @State private var isWriting = false
    @Environment(Notices.self) private var notices

    init(api: API) {
        self.api = api
        _store = State(initialValue: CommentsStore(api: api))
    }

    var body: some View {
        Loaded(loader: store.page, retry: { await store.load() }) { page in
            if page.items.isEmpty {
                ContentUnavailableView {
                    Label("No comments yet", systemImage: "exclamationmark.bubble")
                } description: {
                    Text("Write what went wrong, or an idea. It stays on your computer, and nobody receives it.")
                } actions: {
                    Button("Write a comment") { isWriting = true }.buttonStyle(.borderedProminent)
                }
            } else {
                list(page.items)
            }
        }
        .navigationTitle("Comments")
        .toolbar {
            ToolbarItemGroup(placement: .topBarTrailing) {
                if let items = store.page.value?.items, !items.isEmpty {
                    Button("Copy all", systemImage: "doc.on.doc") {
                        Clipboard.copy(items.map(Self.plain).joined(separator: "\n\n"))
                        notices.say(String(localized: "Copied"))
                    }
                }
                Button("Write a comment", systemImage: "square.and.pencil") { isWriting = true }.accessibilityIdentifier("write-comment")
            }
        }
        .sheet(isPresented: $isWriting) { CommentForm(api: api) { await store.load() } }
        .task { await store.load() }
        .accessibilityIdentifier("comments")
    }

    private func list(_ items: [Comment]) -> some View {
        List {
            if let failure = store.page.failure { StaleRow(failure: failure, retry: { await store.load() }) }
            Section {
                ForEach(items) { row($0) }
            } footer: {
                Text("Nobody receives these comments. To send one to somebody, copy it.")
            }
        }
        .onPaper()
        .pullToRefresh { await store.load() }
    }

    @ViewBuilder private func row(_ comment: Comment) -> some View {
        Group {
            if let uid = comment.uid {
                NavigationLink(value: Route.person(uid: uid, name: String(localized: "Person"))) { words(comment) }
            } else {
                words(comment)
            }
        }
        .swipeActions(edge: .leading) { settle(comment) }
        .swipeActions(edge: .trailing) { erase(comment) }
        .contextMenu {
            Button("Copy", systemImage: "doc.on.doc") { Clipboard.copy(Self.plain(comment)) }
            settle(comment)
            erase(comment)
        }
        .accessibilityIdentifier("comment")
    }

    private func words(_ comment: Comment) -> some View {
        VStack(alignment: .leading, spacing: 4) {
            Text(verbatim: comment.text).foregroundStyle(comment.isSettled ? .secondary : .primary)
            HStack(spacing: 4) {
                if comment.isSettled { Image(systemName: "checkmark.circle.fill").foregroundStyle(.green).accessibilityLabel("settled") }
                Text(verbatim: Self.place(comment))
            }
            .font(.footnote)
            .foregroundStyle(.secondary)
        }
        .accessibilityElement(children: .combine)
    }

    private func settle(_ comment: Comment) -> some View {
        Button(comment.isSettled ? "Open again" : "Settled", systemImage: comment.isSettled ? "arrow.uturn.backward" : "checkmark") {
            Task { do { try await store.settle(comment, !comment.isSettled) } catch { notices.complain(error) } }
        }
        .tint(.green)
    }

    private func erase(_ comment: Comment) -> some View {
        Button("Erase", systemImage: "trash", role: .destructive) {
            Task { await notices.act(String(localized: "Comment erased")) { try await store.erase(comment) } undo: { try await store.putBack($0) } }
        }
    }

    /// "2 Jan 2027 · Places · An idea".
    private static func place(_ comment: Comment) -> String {
        [comment.moment.formatted(date: .abbreviated, time: .omitted), comment.screen.map(Words.screen), Words.commentKind(comment.kindCode)]
            .compactMap { $0 }
            .joined(separator: " · ")
    }

    private static func plain(_ comment: Comment) -> String { "\(place(comment))\n\(comment.text)" }
}

/// Writes one comment. What was typed stays when it could not be saved.
struct CommentForm: View {
    let api: API
    let saved: @MainActor () async -> Void
    @State private var comment: NewComment
    @State private var failure: Failure?
    @State private var isSaving = false
    @FocusState private var isTyping: Bool
    @Environment(Notices.self) private var notices
    @Environment(\.dismiss) private var dismiss

    init(api: API, about comment: NewComment = NewComment(), saved: @escaping @MainActor () async -> Void = {}) {
        (self.api, self.saved) = (api, saved)
        _comment = State(initialValue: comment)
    }

    var body: some View {
        NavigationStack {
            Form {
                if let failure {
                    Section { Label(Trouble(failure).title, systemImage: Trouble(failure).symbol) } footer: { Text(verbatim: Trouble(failure).detail) }
                }
                Section {
                    TextField("What you saw, or what you want", text: $comment.text, axis: .vertical)
                        .lineLimit(5...12)
                        .focused($isTyping)
                        .accessibilityIdentifier("comment-text")
                } footer: {
                    if comment.isTooLong {
                        Text("It is too long. The most is \(NewComment.longest) letters.").foregroundStyle(.red)
                    } else {
                        Text("It stays on your computer, and nobody receives it.")
                    }
                }
                Section { about }
            }
            .onPaper()
            .disabled(isSaving)
            .navigationTitle("Comment")
            .navigationBarTitleDisplayMode(.inline)
            .toolbar {
                ToolbarItem(placement: .cancellationAction) { Button("Cancel") { dismiss() } }
                ToolbarItem(placement: .confirmationAction) {
                    if isSaving { ProgressView() } else { Button("Save", action: save).disabled(!comment.isReady) }
                }
            }
            .onAppear { isTyping = true }
        }
        .interactiveDismissDisabled(!comment.words.isEmpty)
    }

    @ViewBuilder private var about: some View {
        Picker("Kind", selection: $comment.kind) {
            ForEach(Comment.Kind.allCases, id: \.self) { Text(verbatim: Words.commentKind($0.rawValue)).tag($0) }
        }
        if let person = comment.person {
            Toggle(isOn: $comment.isAboutPerson) { Text("About \(Words.name(person.name))") }
        } else {
            Picker("Screen", selection: $comment.screen) {
                Text("None in particular").tag(Comment.Screen?.none)
                ForEach(Comment.Screen.allCases, id: \.self) { Text(verbatim: Words.screen($0.rawValue)).tag(Comment.Screen?.some($0)) }
            }
        }
    }

    private func save() {
        isSaving = true
        failure = nil
        Task {
            do {
                try await api.write(comment)
                notices.say(String(localized: "Comment saved on your computer"))
                dismiss()
                await saved()
            } catch {
                failure = Failure(error)
            }
            isSaving = false
        }
    }
}

extension Words {
    static func commentKind(_ code: String) -> String {
        switch Comment.Kind(rawValue: code) {
        case .failed: String(localized: "Something did not work")
        case .wrong: String(localized: "Something is wrong here")
        case .idea: String(localized: "An idea")
        case .other: String(localized: "Something else")
        case nil: code
        }
    }

    /// A screen by its code, which the web page shares.
    static func screen(_ code: String) -> String {
        switch Comment.Screen(rawValue: code) {
        case .home: String(localized: "Home")
        case .people: String(localized: "People")
        case .person: String(localized: "A person's page")
        case .ask: String(localized: "Ask")
        case .messages: String(localized: "Messages")
        case .news: String(localized: "What's new")
        case .rewind: String(localized: "Rewind")
        case .review: String(localized: "Review")
        case .circles: String(localized: "Circles")
        case .map: String(localized: "Map")
        case .places: String(localized: "Places")
        case .orgs: String(localized: "Companies")
        case .ties: String(localized: "Ties")
        case .list: String(localized: "Lists")
        case .share: String(localized: "Campaigns")
        case .sources: String(localized: "Sources")
        case .settings: String(localized: "Preferences")
        case nil: code
        }
    }
}
