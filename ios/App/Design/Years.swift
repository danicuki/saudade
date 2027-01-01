import Charts
import SaudadeCore
import SwiftUI

extension Words {
    /// "2019", never "2,019".
    static func plainYear(_ year: Int) -> String { year.formatted(.number.grouping(.never)) }
}

extension View {
    /// The axis of years and the finger over it, the same in every chart.
    func years(_ years: [Int], picked: Binding<Int?>, height: CGFloat = 180) -> some View {
        let (first, last) = (years.min() ?? 0, years.max() ?? 0)
        return chartXScale(domain: (Double(first) - 0.5)...(Double(last) + 0.5))
            .chartXAxis {
                AxisMarks(values: .automatic(desiredCount: 5)) { mark in
                    AxisGridLine()
                    AxisValueLabel {
                        if let year = mark.as(Int.self) { Text(verbatim: Words.plainYear(year)) }
                    }
                }
            }
            .chartXSelection(value: picked)
            .frame(height: height)
            .padding(.vertical, 4)
            .sensoryFeedback(.selection, trigger: picked.wrappedValue)
    }
}
