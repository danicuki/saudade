import SaudadeCore
import SwiftUI

/// One year of the owner's life: its numbers, its people and each of its days.
struct RewindYearView: View {
    private let api: API
    @State private var year: Int
    @State private var page = Loader<LifeYear>()
    @State private var aside: MessagesAside?

    init(api: API, year: Int) {
        self.api = api
        _year = State(initialValue: year)
    }

    var body: some View {
        Loaded(loader: page, retry: load) { found in
            List {
                if let failure = page.failure { StaleRow(failure: failure, retry: load) }
                if found.isEmpty {
                    Section { Text("Nobody here in this year.").foregroundStyle(.secondary) }
                } else {
                    numbers(found)
                    DaysSection(page: found)
                    ranked(found)
                    arrivals(found)
                    missed(found)
                    channels(found)
                }
            }
            .onPaper()
            .pullToRefresh(load)
            .opacity(found.year == year ? 1 : 0.4)
        }
        .navigationTitle(Text(verbatim: Words.plainYear(year)))
        .opens($aside, api)
        .toolbar {
            ToolbarItemGroup(placement: .topBarTrailing) {
                turn(to: page.value?.previous) { Label("Year before", systemImage: "chevron.left") }.accessibilityIdentifier("year-before")
                turn(to: page.value?.next) { Label("Year after", systemImage: "chevron.right") }
            }
        }
        .task(id: year) { if page.value?.year != year { await load() } }
        .accessibilityIdentifier("rewind-year")
    }

    private func load() async { await page.load { [api, year] in try await api.lifeYear(year) } }

    private func turn(to other: Int?, @ViewBuilder label: () -> some View) -> some View {
        Button { if let other { year = other } } label: { label() }
            .disabled(other == nil || page.value?.year != year)
    }

    // MARK: Numbers

    private func numbers(_ found: LifeYear) -> some View {
        Section {
            if let totals = found.totals {
                LabeledContent("People") { Text(totals.people, format: .number) }
                LabeledContent("Days with contact") { Text("\(totals.days) of \(totals.daysInAll)") }
                LabeledContent("Messages received") { Text(totals.received, format: .number) }
                LabeledContent("Messages sent") { Text(totals.sent, format: .number) }
                if totals.calls > 0 { LabeledContent("Calls") { Text(totals.calls, format: .number) } }
            }
        } footer: {
            if let totals = found.totals, totals.peopleBefore > 0 {
                let (before, change) = (Words.plainYear(found.year - 1), totals.people - totals.peopleBefore)
                if change > 0 {
                    Text("\(change) more people than in \(before)")
                } else if change < 0 {
                    Text("\(-change) fewer people than in \(before)")
                } else {
                    Text("As many people as in \(before)")
                }
            }
        }
    }

    @ViewBuilder private func channels(_ found: LifeYear) -> some View {
        if !found.channels.isEmpty {
            Section("Messages by channel") {
                ForEach(found.channels) { channel in
                    LabeledContent { Text(channel.messages, format: .number) } label: {
                        Label { Text(verbatim: Words.channel(channel.code)) } icon: { Image(systemName: Words.channelSymbol(channel.code)) }
                    }
                }
            }
        }
    }

    // MARK: People

    /// A line with a face, which opens the person; their messages of the year are one swipe away.
    private func line(_ person: Someone, _ circle: String?, @ViewBuilder details: () -> some View) -> some View {
        let details = details()
        return NavigationLink(value: Route.person(uid: person.uid, name: person.name)) {
            FaceRow {
                Avatar(uid: person.uid, name: person.name, band: Band(code: circle), hasPhoto: person.hasPhoto)
            } content: {
                VStack(alignment: .leading, spacing: 3) {
                    Text(verbatim: Words.name(person.name)).font(.headline).bookish()
                    details.font(.subheadline).foregroundStyle(.secondary)
                }
            }
            .accessibilityElement(children: .combine)
        }
        .offers(MessagesAside(person, year: year), in: $aside)
    }

    @ViewBuilder private func ranked(_ found: LifeYear) -> some View {
        if !found.people.isEmpty {
            Section {
                ForEach(found.people) { one in
                    line(one.person, one.circleCode) {
                        Text(verbatim: "\(String(localized: "\(one.days) days")) · \(said(one))")
                        MoveNote(move: one.move)
                    }
                }
            } header: {
                Text("The people of \(Words.plainYear(found.year))")
            } footer: {
                Text("By the days with contact.")
            }
        }
    }

    private func said(_ one: LifeYear.Ranked) -> String {
        one.messages > 0 || one.calls == 0 ? String(localized: "\(one.messages) messages") : String(localized: "\(one.calls) calls")
    }

    @ViewBuilder private func arrivals(_ found: LifeYear) -> some View {
        if !found.new.isEmpty {
            Section {
                ForEach(found.new) { one in
                    line(one.person, one.circleCode) { if let day = one.day { Text("since \(day.long)") } }
                }
            } header: {
                Text("\(found.newTotal) people arrived")
            } footer: {
                more(found.newTotal - found.new.count)
            }
        }
        if !found.back.isEmpty {
            Section {
                ForEach(found.back) { one in
                    line(one.person, one.circleCode) {
                        if let day = one.day { Text("back on \(day.long)") }
                        if one.yearsOfSilence > 0 { SmallNote("after \(one.yearsOfSilence) years without a word", systemImage: "sunrise").foregroundStyle(.tint) }
                    }
                }
            } header: {
                Text("\(found.backTotal) people came back")
            } footer: {
                more(found.backTotal - found.back.count)
            }
        }
    }

    @ViewBuilder private func missed(_ found: LifeYear) -> some View {
        if !found.missed.isEmpty {
            Section {
                ForEach(found.missed) { one in
                    line(one.person, one.circleCode) {
                        if let back = one.yearBack {
                            Text("came back in \(Words.plainYear(back))")
                        } else if let last = one.last {
                            Text("no contact since \(last.long)")
                        }
                    }
                }
            } header: {
                Text("\(found.missedTotal) people were missed")
            } footer: {
                VStack(alignment: .leading, spacing: 4) {
                    more(found.missedTotal - found.missed.count)
                    found.isPartial ? Text("Present in the three years before, and not yet in this one.") : Text("Present in the three years before, and not in this one.")
                }
            }
        }
    }

    @ViewBuilder private func more(_ count: Int) -> some View {
        if count > 0 { Text("and \(count) more people") }
    }
}

/// Where somebody stood the year before.
private struct MoveNote: View {
    let move: LifeYear.Ranked.Move

    var body: some View {
        switch move {
        case .first: SmallNote("first year", systemImage: "sparkles").foregroundStyle(.tint)
        case .back: SmallNote("back again", systemImage: "arrow.uturn.left").foregroundStyle(.tint)
        case .up(let places): SmallNote("\(places) places up", systemImage: "arrow.up")
        case .down(let places): SmallNote("\(places) places down", systemImage: "arrow.down")
        case .same: EmptyView()
        }
    }
}

// MARK: Day by day

/// Each day of the year as a square, stronger with more people. A touch says which day it is.
private struct DaysSection: View {
    let page: LifeYear
    @State private var picked: LifeYear.DayCount?

    var body: some View {
        if !page.days.isEmpty {
            Section {
                VStack(alignment: .leading, spacing: 8) {
                    caption.font(.subheadline).foregroundStyle(.secondary)
                    YearDrawing(board: YearBoard(page), picked: $picked)
                }
                if let picked { NavigationLink(value: messages(of: picked)) { Text("Messages of \(day(picked).monthAndYear)") } }
                if let streak = page.streak, let from = streak.from, let to = streak.to {
                    NavigationLink(value: Route.person(uid: streak.person.uid, name: streak.person.name)) {
                        VStack(alignment: .leading, spacing: 2) {
                            Text("\(streak.days) days in a row with \(Words.name(streak.person.name))")
                            Text("From \(from.monthAndDay) to \(to.monthAndDay)").font(.footnote).foregroundStyle(.secondary)
                        }
                    }
                }
            } header: {
                Text("Day by day")
            } footer: {
                if let busiest = page.busiest, let day = busiest.day { Text("The fullest day was \(day.monthAndDay), with \(busiest.people) people.") }
            }
            .onChange(of: page.year) { picked = nil }
        }
    }

    private var caption: Text {
        guard let picked else { return Text("Touch a day to see how many people it had") }
        let who = picked.people > 0 ? String(localized: "\(picked.people) people") : String(localized: "nobody")
        return Text(verbatim: "\(day(picked).monthAndDay): \(who)")
    }

    private func day(_ count: LifeYear.DayCount) -> Day { Day(String(format: "%04d-%02d-%02d", page.year, count.month, count.day)) ?? Day() }

    private func messages(of count: LifeYear.DayCount) -> Route {
        var query = MessagesQuery()
        query.month = String(format: "%04d-%02d", page.year, count.month)
        return .messages(query, title: day(count).monthAndYear)
    }
}

/// Twelve lines of days, one a month.
private struct YearDrawing: View {
    let board: YearBoard
    @Binding var picked: LifeYear.DayCount?
    @State private var width: CGFloat = 0
    @ScaledMetric(relativeTo: .caption2) private var names: CGFloat = 30

    private static let line: CGFloat = 16

    var body: some View {
        HStack(alignment: .top, spacing: 0) {
            VStack(alignment: .leading, spacing: 0) {
                ForEach(1...12, id: \.self) { month in
                    Text(verbatim: Self.name(month)).font(.caption2).foregroundStyle(.secondary).lineLimit(1).frame(height: Self.line)
                }
            }
            .frame(width: names, alignment: .leading)
            Canvas { context, size in draw(context, size) }
                .frame(height: Self.line * 12)
                .onGeometryChange(for: CGFloat.self) { $0.size.width } action: { width = $0 }
                .gesture(SpatialTapGesture().onEnded { touch($0.location) })
        }
        .dynamicTypeSize(...DynamicTypeSize.xxLarge)
        .accessibilityElement()
        .accessibilityLabel("The days of \(Words.plainYear(board.year)), each with its people")
    }

    private func draw(_ context: GraphicsContext, _ size: CGSize) {
        let step = size.width / 31
        for month in 1...12 {
            for day in 1...board.length(of: month) {
                guard let level = board.level(month, day) else { continue }
                let isPicked = picked?.month == month && picked?.day == day
                let square = CGRect(x: step * CGFloat(day - 1), y: Self.line * CGFloat(month - 1), width: step - 1.5, height: Self.line - 1.5)
                let color: Color = isPicked ? .primary : level == 0 ? Color.secondary.opacity(0.15) : Color.ember.opacity(0.25 * Double(level))
                context.fill(Path(roundedRect: square, cornerRadius: 2), with: .color(color))
            }
        }
    }

    private func touch(_ place: CGPoint) {
        guard width > 0 else { return }
        let (month, day) = (Int(place.y / Self.line) + 1, Int(place.x / (width / 31)) + 1)
        guard board.level(month, day) != nil else { return }
        picked = board.count(month, day) ?? LifeYear.DayCount(month: month, day: day)
    }

    private static func name(_ month: Int) -> String {
        (Day(String(format: "2001-%02d-01", month)) ?? Day()).date.formatted(.dateTime.month(.abbreviated))
    }
}
