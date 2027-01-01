import SaudadeCore
import SwiftUI

/// The answer to a question, with the people and the messages it rests on, or how far it is.
struct AnswerView: View {
    let asked: AskStore.Asked
    let api: API
    @Environment(AskStore.self) private var store
    @Environment(Notices.self) private var notices
    @State private var reading: Citation?
    @State private var deeper: AskStore.Asked?
    @State private var correction = ""
    @State private var isSending = false

    var body: some View {
        List {
            Section {
                VStack(alignment: .leading, spacing: 8) {
                    Text(verbatim: Words.question(asked)).font(.title3.weight(.semibold)).bookish().textSelection(.enabled)
                    if let person = asked.question?.person { Chip(text: person.name, symbol: "person") }
                }
                .listRowBackground(Color.clear)
            }
            if let answer = asked.answer {
                said(answer)
                people(answer)
                table(answer)
                messages(answer)
                verdict(answer)
                deeper(answer)
                how(answer)
            } else if asked.isWaiting {
                waiting
            } else {
                failed
            }
        }
        .onPaper()
        .navigationTitle("Answer")
        .navigationBarTitleDisplayMode(.inline)
        .navigationDestination(item: $deeper) { AnswerView(asked: $0, api: api) }
        .sheet(item: $reading) { CitationSheet(citation: $0, api: api) }
        .sensoryFeedback(.success, trigger: asked.answer != nil) { !$0 && $1 }
        .accessibilityIdentifier("answer")
    }

    // MARK: Waiting

    private var waiting: some View {
        Section {
            VStack(alignment: .leading, spacing: 10) {
                if let progress = asked.progress { ProgressView(value: progress) } else { ProgressView() }
                Text(verbatim: Words.step(asked)).font(.subheadline)
            }
            .padding(.vertical, 4)
            .accessibilityElement(children: .combine)
            if asked.question?.deep == true {
                Button(asked.isStopping ? "Stopping…" : "Stop and answer with what was found") {
                    Task { do { try await asked.stop() } catch { notices.complain(error) } }
                }
                .disabled(asked.isStopping)
            }
        } footer: {
            Text("You can leave this screen or the app. Your computer goes on, and the answer will be in Ask.")
        }
    }

    private var failed: some View {
        Section {
            Label("There is no answer", systemImage: "exclamationmark.triangle").font(.headline)
            Text("If the model on your computer is busy, ask again in a few minutes.").foregroundStyle(.secondary)
            if let trouble = asked.trouble, !trouble.isEmpty { Text(verbatim: trouble).font(.footnote).foregroundStyle(.secondary) }
            if let question = asked.question { Button("Ask again") { ask(question) }.disabled(isSending) }
        }
    }

    private func ask(_ question: Question) {
        isSending = true
        Task {
            do { deeper = try await store.ask(question) } catch { notices.complain(error) }
            isSending = false
        }
    }

    // MARK: The answer

    private func said(_ answer: Answer) -> some View {
        Section {
            VStack(alignment: .leading, spacing: 10) {
                Text(linked(answer)).textSelection(.enabled)
                    .environment(\.openURL, OpenURLAction { url in
                        reading = Int(url.lastPathComponent).flatMap { number in answer.citations.first { $0.number == number } }
                        return .handled
                    })
                ForEach(Array(answer.notes.enumerated()), id: \.offset) { _, note in
                    Label { Text(verbatim: note.text) } icon: { Image(systemName: note.kindCode == "model" || note.kindCode == "likely" ? "questionmark.circle" : "info.circle") }
                        .font(.footnote)
                        .foregroundStyle(.secondary)
                }
            }
            if let person = answer.person, let note = person.note {
                NavigationLink(value: Route.person(uid: person.uid, name: person.name)) { Text(verbatim: note).font(.subheadline) }
            }
            if answer.needsIndex {
                NavigationLink(value: Route.searchIndex) { Label("Prepare the search", systemImage: "text.magnifyingglass") }
            }
        } footer: {
            VStack(alignment: .leading, spacing: 4) {
                if !answer.found, !answer.needsIndex {
                    Text("Nothing found is not a mistake: the archive may not have it, or the question can be said in other words.")
                }
                if let period = answer.period?.label, !period.isEmpty { Text("Period read in the question: \(period).") }
                Text(verbatim: source(answer))
            }
        }
    }

    /// The text, with each "[2]" leading to its message. When the people come below one by one, the
    /// text is only its first line.
    private func linked(_ answer: Answer) -> AttributedString {
        var text = answer.body
        let lines = text.split(separator: "\n")
        if answer.people.count > 1, lines.count == answer.people.count + 1 { text = String(lines[0]) }
        var out = AttributedString(text)
        for citation in answer.citations {
            for place in text.places(of: "[\(citation.number)]") {
                guard let start = AttributedString.Index(place.lowerBound, within: out), let end = AttributedString.Index(place.upperBound, within: out) else { continue }
                out[start..<end].link = URL(string: "saudade://citation/\(citation.number)")
            }
        }
        return out
    }

    private func source(_ answer: Answer) -> String {
        let seconds = Words.duration(max(1, Int(answer.seconds.rounded())))
        guard answer.route != "estrutural" else {
            return answer.plannedBy == nil
                ? String(localized: "Counted in the archive, in \(seconds).")
                : String(localized: "The model on your computer read the question, and the archive was counted, in \(seconds).")
        }
        let model = answer.model ?? String(localized: "the model on your computer")
        return answer.isResearch ? String(localized: "Research in depth with \(model), in \(seconds).") : String(localized: "Search read by \(model), in \(seconds).")
    }

    @ViewBuilder private func people(_ answer: Answer) -> some View {
        if !answer.people.isEmpty {
            Section("People") {
                ForEach(answer.people) { person in
                    NavigationLink(value: Route.person(uid: person.uid, name: person.name)) {
                        VStack(alignment: .leading, spacing: 3) {
                            Text(verbatim: Words.name(person.name)).font(.headline).bookish()
                            if let detail = person.detail, !detail.isEmpty { Text(verbatim: detail).font(.subheadline).foregroundStyle(.secondary) }
                            if let quote = person.quote, !quote.isEmpty { Text(verbatim: "“\(quote)”").font(.subheadline).italic() }
                        }
                    }
                }
            }
        }
        if !answer.mentioned.isEmpty {
            Section {
                DisclosureGroup("Who only wrote about the subject") {
                    ForEach(Array(answer.mentioned.enumerated()), id: \.offset) { _, person in
                        NavigationLink(value: Route.person(uid: person.uid ?? "", name: person.name)) { Text(verbatim: Words.name(person.name)) }
                    }
                }
            }
        }
    }

    // MARK: A list of people

    /// The people of a list shown here; the rest is one tap further.
    private static let first = 6

    @ViewBuilder private func table(_ answer: Answer) -> some View {
        if let table = answer.table, !table.rows.isEmpty, answer.people.isEmpty {
            Section {
                ForEach(table.rows.prefix(Self.first)) { TableLine(row: $0) }
                if table.rows.count > Self.first {
                    NavigationLink { TableView(table: table, title: Words.question(asked)) } label: { Text("See all \(table.rows.count)") }
                }
                CopyAddresses(table: table)
            } header: {
                Text("\(table.total) people")
            }
        }
    }

    // MARK: Where it comes from

    @ViewBuilder private func messages(_ answer: Answer) -> some View {
        if !answer.citations.isEmpty {
            Section("The messages behind it") {
                ForEach(answer.citations) { citation in
                    Button { reading = citation } label: {
                        VStack(alignment: .leading, spacing: 4) {
                            CitationHead(citation: citation)
                            Text(verbatim: Words.passage(citation)).font(.subheadline).lineLimit(5).frame(maxWidth: .infinity, alignment: .leading)
                        }
                        .contentShape(.rect)
                    }
                    .buttonStyle(.plain)
                    .accessibilityHint("Opens the whole passage.")
                    .accessibilityIdentifier("citation")
                }
            }
        }
    }

    @ViewBuilder private func how(_ answer: Answer) -> some View {
        let path = answer.data.path ?? []
        if !path.isEmpty || answer.consulted.count > answer.citations.count {
            Section {
                if !path.isEmpty {
                    DisclosureGroup("What it searched for") {
                        ForEach(Array(path.enumerated()), id: \.offset) { _, step in
                            LabeledContent {
                                if step.found > 0 { Text("\(step.found) findings") } else { Text("nothing new") }
                            } label: {
                                Text(verbatim: [step.asked ? String(localized: "The question as you asked it") : "“\(step.text)”", step.years].compactMap { $0 }.joined(separator: " · "))
                            }
                        }
                    }
                }
                if answer.consulted.count > answer.citations.count {
                    DisclosureGroup("The passages the model read") {
                        ForEach(answer.consulted) { passage in
                            LabeledContent { Text(verbatim: Day(passage.date)?.brief() ?? passage.date) } label: {
                                Label { Text(verbatim: passage.title ?? Words.channel(passage.channel)) } icon: { Image(systemName: Words.channelSymbol(passage.channel)) }
                            }
                            .font(.subheadline)
                        }
                    }
                }
            }
        }
    }

    // MARK: The owner's word

    @ViewBuilder private func verdict(_ answer: Answer) -> some View {
        if !answer.needsIndex {
            let right = answer.verdict?.isRight
            Section {
                HStack(spacing: 12) {
                    mark("Right", "checkmark", isOn: right == true) { judge(right == true ? nil : true) }
                    mark("Wrong", "xmark", isOn: right == false) { judge(right == false ? nil : false) }
                }
                .listRowInsets(EdgeInsets(top: 8, leading: 16, bottom: 8, trailing: 16))
                if right == false {
                    TextField("What would be right? (optional)", text: $correction, axis: .vertical).lineLimit(1...4)
                    Button("Save") { judge(false, expected: correction.trimmingCharacters(in: .whitespacesAndNewlines)) }
                        .disabled(correction == (answer.verdict?.expected ?? ""))
                }
            } header: {
                Text("Is this answer right?")
            }
            .onChange(of: answer.verdict, initial: true) { correction = answer.verdict?.expected ?? "" }
        }
    }

    private func mark(_ name: LocalizedStringKey, _ symbol: String, isOn: Bool, _ act: @escaping @MainActor () -> Void) -> some View {
        Button(action: act) {
            Label(name, systemImage: isOn ? symbol + ".circle.fill" : symbol).frame(maxWidth: .infinity)
        }
        .buttonStyle(.bordered)
        .tint(isOn ? .ember : .secondary)
        .accessibilityAddTraits(isOn ? .isSelected : [])
    }

    private func judge(_ right: Bool?, expected: String? = nil) {
        Task {
            do {
                try await asked.judge(right: right, expected: expected)
                if expected != nil { notices.say(String(localized: "Saved")) }
            } catch {
                notices.complain(error)
            }
        }
    }

    @ViewBuilder private func deeper(_ answer: Answer) -> some View {
        if answer.canGoDeeper, let question = asked.question {
            Section {
                Button("Research in depth", systemImage: "magnifyingglass") {
                    ask(Question(question.text, person: question.person, groups: question.groups, deep: true))
                }
                .disabled(isSending)
                .accessibilityIdentifier("deeper")
            } footer: {
                Text("Many searches, with other words, and one answer from all of them. It takes some minutes.")
            }
        }
    }
}

// MARK: - A list of people

private struct TableLine: View {
    let row: Answer.Table.Row
    @Environment(Session.self) private var session

    var body: some View {
        NavigationLink(value: Route.person(uid: row.uid, name: row.name)) {
            VStack(alignment: .leading, spacing: 3) {
                HStack {
                    Text(verbatim: Words.name(row.name)).font(.headline).bookish()
                    if row.keptOut != nil { Image(systemName: "nosign").font(.footnote).foregroundStyle(.red).accessibilityLabel("do not contact") }
                    Spacer()
                    if let last = Day(row.last) { Text(verbatim: last.brief()).font(.footnote).foregroundStyle(.secondary) }
                }
                if let email = row.email { Text(verbatim: email).font(.subheadline).foregroundStyle(.secondary) }
                Text("sent: \(row.sent), received: \(row.received)").font(.footnote).foregroundStyle(.secondary)
            }
        }
    }
}

private struct CopyAddresses: View {
    let table: Answer.Table
    @Environment(Notices.self) private var notices

    var body: some View {
        let addresses = table.addresses
        if !addresses.isEmpty {
            Button("Copy the addresses", systemImage: "doc.on.doc") {
                Clipboard.copy(addresses.joined(separator: "\n"))
                notices.say(String(localized: "\(addresses.count) addresses copied"))
            }
        }
    }
}

private struct TableView: View {
    let table: Answer.Table
    let title: String

    var body: some View {
        List {
            Section {
                CopyAddresses(table: table)
            } footer: {
                if table.rows.contains(where: { $0.keptOut != nil }) { Text("Whoever must not be contacted is left out of the copy.") }
            }
            Section {
                ForEach(table.rows) { TableLine(row: $0) }
            } footer: {
                if table.total > table.rows.count { Text("The first \(table.rows.count). Ask for fewer people to see the others.") }
            }
        }
        .onPaper()
        .navigationTitle(Text(verbatim: title))
        .navigationBarTitleDisplayMode(.inline)
    }
}

// MARK: - A passage

struct CitationHead: View {
    let citation: Citation

    var body: some View {
        HStack(spacing: 6) {
            Text(verbatim: "[\(citation.number)]").foregroundStyle(.tint).fontWeight(.semibold)
            Image(systemName: Words.channelSymbol(citation.channel)).accessibilityLabel(Text(verbatim: Words.channel(citation.channel)))
            Text(verbatim: who).lineLimit(1)
            Spacer()
            Text(verbatim: Day(citation.date)?.brief() ?? citation.date)
        }
        .font(.footnote)
        .foregroundStyle(.secondary)
    }

    private var who: String {
        if let title = citation.title, !title.isEmpty { return title }
        return citation.people.map { Words.name($0.name) }.joined(separator: ", ")
    }
}

/// A whole passage, with a way to the conversation it is from.
struct CitationSheet: View {
    let citation: Citation
    let api: API
    @State private var conversation: ConversationLink?
    @State private var isLooking = false
    @Environment(\.dismiss) private var dismiss
    @Environment(Notices.self) private var notices

    var body: some View {
        NavigationStack {
            List {
                Section {
                    Text(verbatim: Words.passage(citation)).textSelection(.enabled)
                } header: {
                    Text(verbatim: when).textCase(nil)
                }
                Section {
                    Button { open() } label: {
                        HStack {
                            Label("Open the conversation", systemImage: "bubble.left.and.bubble.right")
                            if isLooking { Spacer(); ProgressView() }
                        }
                    }
                    .disabled(isLooking)
                }
                if !citation.people.isEmpty {
                    Section("People") {
                        ForEach(Array(citation.people.enumerated()), id: \.offset) { _, person in
                            if let uid = person.uid {
                                NavigationLink(value: Route.person(uid: uid, name: person.name)) { Text(verbatim: Words.name(person.name)).bookish() }
                            }
                        }
                    }
                }
            }
            .onPaper()
            .navigationTitle(Text(verbatim: citation.title.flatMap { $0.isEmpty ? nil : $0 } ?? Words.channel(citation.channel)))
            .navigationBarTitleDisplayMode(.inline)
            .navigationDestination(item: $conversation) { ConversationView(link: $0, api: api) }
            .routes(api)
            .toolbar { ToolbarItem(placement: .confirmationAction) { Button("Done") { dismiss() } } }
        }
        .presentationDetents([.medium, .large])
    }

    private var when: String {
        let day = Day(citation.date)?.long ?? citation.date
        guard let end = Day(citation.end), citation.end != citation.date else { return "\(Words.channel(citation.channel)) · \(day)" }
        return "\(Words.channel(citation.channel)) · \(day) – \(end.long)"
    }

    private func open() {
        isLooking = true
        Task {
            do {
                if let row = try await api.conversation(of: citation) {
                    conversation = ConversationLink(id: row.id, title: row.person?.name ?? row.title, source: row.source, at: citation.time)
                } else {
                    notices.say(String(localized: "The conversation was not found."))
                }
            } catch {
                notices.complain(error)
            }
            isLooking = false
        }
    }
}

extension Words {
    /// A passage as it is read: the archive writes the owner's lines as "EU:".
    static func passage(_ citation: Citation) -> String {
        guard citation.channel != "email" else { return citation.text }
        return citation.text.split(separator: "\n", omittingEmptySubsequences: false).map { line in
            line.hasPrefix("EU: ") ? String(localized: "You: \(String(line.dropFirst(4)))") : String(line)
        }.joined(separator: "\n")
    }
}
