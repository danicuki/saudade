import Charts
import SaudadeCore
import SwiftUI

/// One circle: how it went over the years, its people, and what makes it one.
struct CircleView: View {
    let key: String
    let name: String
    let api: API
    @State private var page = Loader<CirclePage>()
    @State private var naming: CircleName?
    /// Only who talked with the owner in this year.
    @State private var year: Int?
    @State private var showsAll = false
    @Environment(Notices.self) private var notices

    var body: some View {
        Loaded(loader: page, retry: load) { circle in
            List {
                if let failure = page.failure { StaleRow(failure: failure, retry: load) }
                summary(circle)
                people(circle)
                if !circle.emails.isEmpty {
                    Section {
                        NavigationLink(value: Route.circleEmails(circle.emails)) {
                            LabeledContent { Text(circle.emails.count, format: .number) } label: { Label("Email addresses", systemImage: "at") }
                        }
                        .accessibilityIdentifier("circle-emails")
                    }
                }
                if !circle.subs.isEmpty { parts(circle.subs) }
                if !circle.sources.isEmpty { sources(circle) }
                others("Also in its groups", circle.nearby, footer: "They are in groups or lists of this circle, but live more in another one.") { person in
                    Button("It is of this circle", systemImage: "plus.circle") { set(person, member: true) }
                }
                others("You took out of this circle", circle.takenOut, footer: "They stay out in every update.") { person in
                    Button("Put back", systemImage: "arrow.uturn.backward") { set(person, member: nil) }
                }
            }
            .onPaper()
            .pullToRefresh(load)
        }
        .navigationTitle(Text(verbatim: Words.circle(page.value?.name ?? name)))
        .navigationBarTitleDisplayMode(.inline)
        .toolbar { ToolbarItem(placement: .topBarTrailing) { menu } }
        .renaming($naming, api: api, done: load)
        .task { await load() }
        .accessibilityIdentifier("circle")
    }

    private var menu: some View {
        Menu("More actions", systemImage: "ellipsis.circle") {
            if let circle = page.value {
                Button("Rename", systemImage: "pencil") { naming = CircleName(circle) }
                if !circle.emails.isEmpty {
                    Button("Copy \(circle.emails.count) emails", systemImage: "doc.on.doc") {
                        Clipboard.copy(circle.emails.map(\.email).joined(separator: ", "))
                        notices.say(String(localized: "Copied"))
                    }
                }
                Button(circle.isHidden ? "Show" : "Hide", systemImage: circle.isHidden ? "eye" : "eye.slash") { hide(!circle.isHidden) }
            }
        }
        .disabled(page.value == nil)
    }

    // MARK: Over the years

    private func summary(_ circle: CirclePage) -> some View {
        Section {
            VStack(alignment: .leading, spacing: 4) {
                Text("\(circle.size) people").font(.headline)
                if circle.close > 0 {
                    Text("\(circle.close) close today").foregroundStyle(Band.close.color)
                } else if circle.present > 0 {
                    Text("\(circle.present) present today").foregroundStyle(Band.present.color)
                }
                if circle.isHidden { SmallNote("Hidden from the list of circles", systemImage: "eye.slash").foregroundStyle(.secondary) }
            }
            .accessibilityElement(children: .combine)
            if let parent = circle.parent {
                NavigationLink(value: Route.circle(key: parent.key, name: parent.name)) { Text("Part of \(Words.circle(parent.name))") }
            }
            let rhythm = circle.rhythm
            if rhythm.count > 1 {
                VStack(alignment: .leading, spacing: 8) {
                    Text(year.map { String(localized: "\(talked(in: $0, circle).count) people of \(Words.plainYear($0))") } ?? String(localized: "Touch a year to see who was there"))
                        .font(.subheadline)
                        .foregroundStyle(.secondary)
                    Chart(rhythm) { point in
                        BarMark(x: .value("Year", point.year), y: .value("Conversations", point.count))
                            .foregroundStyle(Color.ember)
                            .opacity(year == nil || year == point.year ? 1 : 0.35)
                    }
                    .years(rhythm.map(\.year), picked: $year, height: 120)
                }
            }
        }
    }

    private func talked(in year: Int, _ circle: CirclePage) -> [CircleMember] { circle.members.filter { $0.years.contains(year) } }

    // MARK: Who is in it

    private func people(_ circle: CirclePage) -> some View {
        let members = year.map { talked(in: $0, circle) } ?? circle.members
        let limit = 20
        return Section {
            ForEach(showsAll ? members[...] : members.prefix(limit)) { member in
                link(member.person, member.last)
                    .accessibilityIdentifier("circle-member")
                    .swipeActions { Button("Not of this circle", systemImage: "minus.circle") { set(member.person, member: false) }.tint(.red) }
                    .contextMenu { Button("Not of this circle", systemImage: "minus.circle") { set(member.person, member: false) } }
            }
            if members.count > limit, !showsAll { Button("Show all \(members.count)") { withAnimation { showsAll = true } } }
        } header: {
            if let year { Text("People of \(Words.plainYear(year))") } else { Text("The closest first") }
        }
    }

    private func link(_ person: Someone, _ last: String? = nil) -> some View {
        NavigationLink(value: Route.person(uid: person.uid, name: person.name)) {
            SomeoneRow(person: person, details: [Words.role(code: person.mainRole), Day(last)?.ago()].compactMap { $0 }.joined(separator: " · "))
        }
    }

    private func others(_ title: LocalizedStringKey, _ people: [CircleNeighbour], footer: LocalizedStringKey,
                        @ViewBuilder action: @escaping (Someone) -> some View) -> some View {
        Section {
            if !people.isEmpty {
                DisclosureGroup {
                    ForEach(people) { one in
                        link(one.person).swipeActions { action(one.person) }.contextMenu { action(one.person) }
                    }
                } label: {
                    LabeledContent(title) { Text(people.count, format: .number) }
                }
            }
        } footer: {
            if !people.isEmpty { Text(footer) }
        }
    }

    // MARK: What makes it one

    private func parts(_ subs: [CircleLink]) -> some View {
        Section("Circles inside it") {
            ForEach(subs) { sub in
                NavigationLink(value: Route.circle(key: sub.key, name: sub.name)) {
                    LabeledContent { Text("\(sub.size) people") } label: { Text(verbatim: Words.circle(sub.name)) }
                }
            }
        }
    }

    private func sources(_ circle: CirclePage) -> some View {
        Section {
            ForEach(Array(circle.sources.enumerated()), id: \.offset) { _, source in
                LabeledContent {
                    Text("\(source.inside) of \(source.count)").monospacedDigit()
                } label: {
                    Label {
                        VStack(alignment: .leading, spacing: 2) {
                            Text(verbatim: source.title ?? String(localized: "Group without a name"))
                            Text(verbatim: [Words.circleSource(source.kind), Words.years(source.first, source.last)].compactMap { $0 }.joined(separator: " · "))
                                .font(.footnote)
                                .foregroundStyle(.secondary)
                        }
                    } icon: {
                        Image(systemName: Words.circleSourceSymbol(source.kind))
                    }
                }
            }
        } header: {
            Text("What makes this circle")
        } footer: {
            Text("How many people of each group are here.")
        }
    }

    // MARK: Changing it

    private func set(_ person: Someone, member: Bool?) {
        let before = page.value?.members.first { $0.id == person.uid }?.said ?? (member == nil ? false : nil)
        Task {
            do {
                try await api.setInCircle(person.uid, circle: key, member: member)
                await load()
                let name = Words.name(person.name)
                notices.say(member == false ? String(localized: "\(name) is out of this circle") : String(localized: "\(name) is in this circle")) {
                    do {
                        try await api.setInCircle(person.uid, circle: key, member: before)
                        await load()
                    } catch {
                        notices.complain(error)
                    }
                }
            } catch {
                notices.complain(error)
            }
        }
    }

    private func hide(_ hidden: Bool) {
        Task {
            do {
                try await api.hideCircle(key, hidden)
                await load()
                notices.say(hidden ? String(localized: "“\(Words.circle(name))” is hidden") : String(localized: "“\(Words.circle(name))” shows again"))
            } catch {
                notices.complain(error)
            }
        }
    }

    private func load() async { await page.load { [api, key] in try await api.circle(key) } }
}
