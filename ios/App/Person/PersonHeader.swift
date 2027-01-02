import SaudadeCore
import SwiftUI
import UIKit
import UniformTypeIdentifiers

/// The top of the page: the face, the name, and the ways to reach the person.
struct PersonHeader: View {
    let person: Person
    @ScaledMetric(relativeTo: .title3) private var symbolHeight: CGFloat = 26
    @Environment(Session.self) private var session

    var body: some View {
        Section {
            VStack(spacing: 10) {
                Avatar(uid: person.uid, name: person.name, band: person.band, hasPhoto: person.hasPhoto, side: 96)
                Text(verbatim: Words.name(person.name))
                    .font(.title.weight(.semibold))
                    .bookish()
                    .multilineTextAlignment(.center)
                    .accessibilityAddTraits(.isHeader)
                if !summary.isEmpty {
                    // Smaller than the name at every size: the largest letters make all styles alike.
                    Text(verbatim: summary).font(.subheadline).dynamicTypeSize(...DynamicTypeSize.accessibility2)
                        .foregroundStyle(.secondary).multilineTextAlignment(.center)
                }
                Chip(text: person.band.title, symbol: "circle.fill", color: person.band.color)
                    .accessibilityLabel(Text("Closeness: \(person.band.title)"))
                if !reaches.isEmpty, !person.isMe { buttons.padding(.top, 6) }
            }
            .frame(maxWidth: .infinity)
            .listRowBackground(Color.clear)
            .listRowInsets(EdgeInsets(top: 0, leading: 0, bottom: 16, trailing: 0))
            .listRowSeparator(.hidden)
        }
        if person.said.keptOut {
            Section {
                Label {
                    VStack(alignment: .leading, spacing: 2) {
                        Text("Do not contact").font(.headline)
                        if person.said.keptOutByRule, let reason = person.said.shutReason {
                            Text("By your rule: \(session.text(reason)).").font(.subheadline).foregroundStyle(.secondary)
                        } else {
                            Text("Never suggested to write to.").font(.subheadline).foregroundStyle(.secondary)
                        }
                    }
                } icon: {
                    Image(systemName: "nosign").foregroundStyle(.red)
                }
            }
        }
    }

    /// The ways that can be opened from the phone, each channel once, the best first.
    private var reaches: [Reach] {
        var seen = Set<String>()
        return Array(person.reach.filter { $0.url != nil && seen.insert($0.channel).inserted }.prefix(4))
    }

    private var buttons: some View {
        ViewThatFits(in: .horizontal) {
            HStack(spacing: 10) { ForEach(reaches) { button($0) } }
            VStack(spacing: 8) { ForEach(reaches) { button($0) } }
        }
    }

    private func button(_ reach: Reach) -> some View {
        ReachButton(reach: reach, name: person.name) {
            VStack(spacing: 4) {
                // The symbols have different heights: the same room for each keeps the buttons alike.
                Image(systemName: Words.channelSymbol(reach.channel)).font(.title3).frame(height: symbolHeight)
                Text(verbatim: Words.channel(reach.channel)).font(.caption).lineLimit(1)
            }
            .frame(minWidth: 68, maxWidth: .infinity)
            .padding(.vertical, 10)
            .background(Color(uiColor: .secondarySystemGroupedBackground), in: .rect(cornerRadius: 12))
        }
        .buttonStyle(.borderless)
        .contextMenu {
            if let value = reach.value {
                Button("Copy \(value)", systemImage: "doc.on.doc") { Clipboard.copy(value) }
            }
        }
    }

    /// "manager · Aurora Systems · Lisbon, Portugal".
    private var summary: String {
        let work = person.said.context.work.first
        return [work?.title, work?.org, person.said.place?.label].compactMap { $0 }.filter { !$0.isEmpty }.joined(separator: " · ")
    }
}

enum Clipboard {
    /// Stays on this phone (no other device of the person's receives it) and is gone in two minutes.
    @MainActor static func copy(_ text: String) {
        UIPasteboard.general.setItems([[UTType.plainText.identifier: text]],
                                      options: [.localOnly: true, .expirationDate: Date().addingTimeInterval(120)])
    }
}

/// The story of the relationship, with the owner's verdict.
struct StorySection: View {
    let story: Person.Story
    let judge: @MainActor (API.Area, String, Bool?) -> Void
    /// Writes it again. Only a story in another language needs it: the others are up to date.
    let write: (@MainActor () -> Void)?

    @State private var isOpen = false
    @State private var showsUnproven = false
    @Environment(Session.self) private var session

    var body: some View {
        Section {
            if story.unproven.isEmpty || showsUnproven {
                if let notice = story.notice { Text(verbatim: session.text(notice)).font(.footnote).foregroundStyle(.secondary) }
                VStack(alignment: .leading, spacing: 10) {
                    ForEach(Array((isOpen ? story.paragraphs : Array(story.paragraphs.prefix(1))).enumerated()), id: \.offset) { _, text in
                        Text(verbatim: text).bookish().textSelection(.enabled)
                    }
                }
                if story.paragraphs.count > 1 {
                    Button(isOpen ? "Show less" : "Read the whole story") { withAnimation { isOpen.toggle() } }
                }
            } else {
                Label("This story claims \(story.unproven.map(Words.claim).formatted()) without proof in the messages. Do not take it as a fact.",
                      systemImage: "exclamationmark.triangle")
                    .font(.subheadline)
                Button("Read it anyway") { withAnimation { showsUnproven = true } }
            }
            if story.isInOtherLanguage, let write {
                Button("Write it again in your language", systemImage: "arrow.triangle.2.circlepath", action: write).accessibilityIdentifier("write-story")
            }
            if let ref = story.ref { verdict(ref) }
        } header: {
            Text("Your story")
        } footer: {
            VStack(alignment: .leading, spacing: 4) {
                if story.isThin { Text("Some sentences were taken out because the messages did not prove them.") }
                if let model = story.model { Text("Written on your computer by \(model).") }
            }
        }
    }

    private func verdict(_ ref: String) -> some View {
        HStack(spacing: 12) {
            Text("Is it right?").foregroundStyle(.secondary)
            Spacer()
            Button { judge(.story, ref, story.verdict == "ok" ? nil : true) } label: {
                Label("Right", systemImage: story.verdict == "ok" ? "hand.thumbsup.fill" : "hand.thumbsup")
            }
            .accessibilityAddTraits(story.verdict == "ok" ? .isSelected : [])
            Button { judge(.story, ref, story.verdict == "errado" ? nil : false) } label: {
                Label("Wrong", systemImage: story.verdict == "errado" ? "hand.thumbsdown.fill" : "hand.thumbsdown")
            }
            .accessibilityAddTraits(story.verdict == "errado" ? .isSelected : [])
        }
        .labelStyle(.iconOnly)
        .buttonStyle(.borderless)
        .imageScale(.large)
    }
}
