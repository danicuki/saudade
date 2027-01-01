import Charts
import SaudadeCore
import SwiftUI

/// Closeness over the years, as the computer measured it, and the messages behind it.
struct ClosenessSection: View {
    let person: Person
    @State private var shows = Shown.closeness
    @State private var picked: Int?

    enum Shown { case closeness, messages }

    private var curve: [Person.Rhythm.Point] { person.rhythm?.curve ?? [] }

    /// Messages of a year in one channel.
    private struct Bar: Identifiable {
        let year: Int
        let channel: String
        let count: Int
        var id: String { "\(year) \(channel)" }
    }

    private var bars: [Bar] {
        person.timeline.flatMap { entry -> [Bar] in
            guard let year = entry["year"] else { return [] }
            return entry.filter { $0.key != "year" && $0.key != "words" && $0.value > 0 }
                .map { Bar(year: year, channel: $0.key, count: $0.value) }
                .sorted { $0.channel < $1.channel }
        }
    }

    var body: some View {
        let bars = bars
        if curve.count > 1 || !bars.isEmpty {
            Section {
                if curve.count > 1, !bars.isEmpty {
                    Picker("Shown", selection: $shows) {
                        Text("Closeness").tag(Shown.closeness)
                        Text("Messages").tag(Shown.messages)
                    }
                    .pickerStyle(.segmented)
                    .listRowSeparator(.hidden)
                }
                VStack(alignment: .leading, spacing: 8) {
                    if curve.count > 1, shows == .closeness || bars.isEmpty {
                        reading(closenessReading)
                        closenessChart
                    } else {
                        reading(messagesReading(bars))
                        messagesChart(bars)
                    }
                }
                facts
            } header: {
                Text("Over the years")
            }
        }
    }

    private func reading(_ text: String) -> some View {
        Text(verbatim: text).font(.subheadline).foregroundStyle(.secondary).monospacedDigit()
    }

    // MARK: Charts

    private var closenessChart: some View {
        Chart {
            ForEach(curve) { point in
                AreaMark(x: .value("Year", point.year), y: .value("Closeness", point.score))
                    .foregroundStyle(.linearGradient(colors: [person.band.color.opacity(0.35), person.band.color.opacity(0.03)], startPoint: .top, endPoint: .bottom))
                    .interpolationMethod(.monotone)
                LineMark(x: .value("Year", point.year), y: .value("Closeness", point.score))
                    .foregroundStyle(person.band.color)
                    .lineStyle(StrokeStyle(lineWidth: 2.5, lineCap: .round))
                    .interpolationMethod(.monotone)
            }
            if let point = curve.first(where: { $0.year == picked }) {
                RuleMark(x: .value("Year", point.year)).foregroundStyle(.secondary.opacity(0.4))
                PointMark(x: .value("Year", point.year), y: .value("Closeness", point.score)).foregroundStyle(person.band.color)
            }
        }
        .chartYScale(domain: 0...100)
        .chartYAxis { AxisMarks(values: [0, 50, 100]) }
        .years(curve.map(\.year), picked: $picked)
    }

    private func messagesChart(_ bars: [Bar]) -> some View {
        Chart(bars) { bar in
            BarMark(x: .value("Year", bar.year), y: .value("Messages", bar.count))
                .foregroundStyle(by: .value("Channel", Words.channel(bar.channel)))
                .opacity(picked == nil || picked == bar.year ? 1 : 0.4)
        }
        .chartLegend(position: .bottom, alignment: .leading)
        .years(bars.map(\.year), picked: $picked)
    }

    private var closenessReading: String {
        if let point = curve.first(where: { $0.year == picked }) {
            return String(localized: "\(year(point.year)): \(Int(point.score.rounded())) out of 100")
        }
        guard let today = person.closeness?.today else { return String(localized: "out of 100") }
        return String(localized: "Today: \(Int(today.rounded())) out of 100")
    }

    private func messagesReading(_ bars: [Bar]) -> String {
        if let picked {
            let count = bars.filter { $0.year == picked }.reduce(0) { $0 + $1.count }
            return "\(year(picked)): " + String(localized: "\(count) messages and calls")
        }
        let count = bars.reduce(0) { $0 + $1.count }
        return String(localized: "\(count) messages and calls in all")
    }

    private func year(_ year: Int) -> String { year.formatted(.number.grouping(.never)) }

    // MARK: In words

    @ViewBuilder private var facts: some View {
        if let closeness = person.closeness {
            if let from = closeness.peakFrom?.prefix(4), !from.isEmpty {
                let to = closeness.peakTo?.prefix(4) ?? from
                LabeledContent("Closest in") { Text(verbatim: from == to ? String(from) : "\(from)–\(to)") }
            }
            if let first = Day(closeness.firstDay) { LabeledContent("First contact") { Text(verbatim: first.long) } }
            if let last = Day(closeness.lastDay) { LabeledContent("Last contact") { Text(verbatim: last.ago()) } }
        }
        if let starts = person.rhythm?.starts, starts.total > 0 {
            LabeledContent("You start the conversation") { Text(starts.mine, format: .percent.precision(.fractionLength(0))) }
        }
        if let replies = person.rhythm?.replies {
            if let theirs = replies.theirs { LabeledContent("They usually answer in") { Text(verbatim: Words.duration(theirs)) } }
            if let mine = replies.mine { LabeledContent("You usually answer in") { Text(verbatim: Words.duration(mine)) } }
        }
    }
}

private extension View {
    /// The axis of years and the finger over it, the same in both charts.
    func years(_ years: [Int], picked: Binding<Int?>) -> some View {
        let (first, last) = (years.min() ?? 0, years.max() ?? 0)
        return chartXScale(domain: (Double(first) - 0.5)...(Double(last) + 0.5))
            .chartXAxis {
                AxisMarks(values: .automatic(desiredCount: 5)) { mark in
                    AxisGridLine()
                    AxisValueLabel {
                        if let year = mark.as(Int.self) { Text(verbatim: year.formatted(.number.grouping(.never))) }
                    }
                }
            }
            .chartXSelection(value: picked)
            .frame(height: 180)
            .padding(.vertical, 4)
            .sensoryFeedback(.selection, trigger: picked.wrappedValue)
    }
}
