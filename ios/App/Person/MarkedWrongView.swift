import SaudadeCore
import SwiftUI

/// What the owner marked as wrong on a person's page, to put back what was marked by mistake.
struct MarkedWrongView: View {
    let store: PersonStore
    @State private var saving: String?
    @Environment(Notices.self) private var notices

    var body: some View {
        Loaded(loader: store.person, retry: { await store.load() }) { person in
            if person.markedWrong == 0 {
                ContentUnavailableView("Nothing is marked as wrong", systemImage: "checkmark.circle")
            } else {
                list(person)
            }
        }
        .navigationTitle("Marked as wrong by you")
        .navigationBarTitleDisplayMode(.inline)
        .accessibilityIdentifier("marked-wrong")
    }

    private func list(_ person: Person) -> some View {
        List {
            if !person.wrongFacts.isEmpty {
                Section("Facts") {
                    ForEach(person.wrongFacts) { fact in
                        row(Words.factValue(fact), "\(Words.field(fact.field)) · \(Words.source(fact.source))", fact.id) {
                            if let ref = fact.ref { try await $0.judge($1, .fact, ref: ref, right: nil) }
                        }
                    }
                }
            }
            if !person.wrongTopics.isEmpty {
                Section("What you talk about") {
                    ForEach(person.wrongTopics) { topic in
                        row(topic.label, nil, topic.id) {
                            if let ref = topic.ref { try await $0.judge($1, .topic, ref: ref, right: nil) }
                        }
                    }
                }
            }
            if !person.wrongLife.isEmpty {
                Section("Life line") {
                    ForEach(person.wrongLife) { fact in
                        row(fact.text, fact.when, fact.id) { _ = try await $0.judgeLife($1, key: fact.key, right: nil) }
                    }
                }
            }
        }
        .onPaper()
    }

    private func row(_ text: String, _ details: String?, _ id: String, _ putBack: @escaping @Sendable (API, String) async throws -> Void) -> some View {
        HStack {
            VStack(alignment: .leading, spacing: 2) {
                Text(verbatim: text)
                if let details, !details.isEmpty { Text(verbatim: details).font(.footnote).foregroundStyle(.secondary) }
            }
            Spacer()
            if saving == id {
                ProgressView()
            } else {
                Button("Put back") {
                    saving = id
                    Task {
                        do {
                            try await store.change(putBack)
                            notices.say(String(localized: "It is on the page again"))
                        } catch {
                            notices.complain(error)
                        }
                        saving = nil
                    }
                }
                .buttonStyle(.bordered)
                .disabled(saving != nil)
            }
        }
    }
}
