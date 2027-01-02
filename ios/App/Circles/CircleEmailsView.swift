import SaudadeCore
import SwiftUI

/// The best address of each person of a circle, to write to all of them.
struct CircleEmailsView: View {
    let emails: [CirclePage.MemberEmail]
    @Environment(Notices.self) private var notices

    var body: some View {
        List {
            Section {
                ForEach(emails) { one in
                    NavigationLink(value: Route.person(uid: one.uid, name: one.name)) {
                        VStack(alignment: .leading, spacing: 2) {
                            Text(verbatim: Words.name(one.name)).bookish()
                            Text(verbatim: one.email).font(.subheadline).foregroundStyle(.secondary)
                        }
                        .accessibilityElement(children: .combine)
                    }
                    .contextMenu { Button("Copy", systemImage: "doc.on.doc") { copy(one.email) } }
                }
            } footer: {
                Text("Who has no address that works, or is not to be contacted, is not here.")
            }
        }
        .onPaper()
        .navigationTitle("Email addresses")
        .navigationBarTitleDisplayMode(.inline)
        .toolbar {
            ToolbarItem(placement: .topBarTrailing) {
                Menu("Copy all", systemImage: "doc.on.doc") {
                    Button("With commas between them") { copy(joined(", ")) }
                    Button("One on each line") { copy(joined("\n")) }
                }
            }
        }
        .accessibilityIdentifier("circle-emails-list")
    }

    private func joined(_ separator: String) -> String { emails.map(\.email).joined(separator: separator) }

    private func copy(_ text: String) {
        Clipboard.copy(text)
        notices.say(String(localized: "Copied"))
    }
}
