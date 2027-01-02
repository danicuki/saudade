import Foundation
import Testing
@testable import SaudadeCore

@Suite("Rewind") struct RewindTests {
    private let examples = Examples(folder: Files.contract).api

    @Test func theExamplesTellTheWholeLife() async throws {
        let life = try await examples.life()
        #expect(life.years.count == life.last - life.first + 1 && life.years.contains { $0.new > 0 && $0.back > 0 && $0.known > 0 })
        #expect(life.eras.lanes.count > 3 && life.eras.lanes.contains { $0.firstPlaces > 0 } && life.eras.most > 0)
        #expect(life.eras.lanes.allSatisfy { $0.years.contains { $0.rank != nil } && $0.from <= $0.to })
    }

    @Test func theExamplesTellAYear() async throws {
        let life = try await examples.life(), which = life.last - 4
        let year = try await examples.lifeYear(which)
        #expect(year.year == which && year.previous == which - 1 && year.next == which + 1 && !year.isPartial && !year.isEmpty)
        #expect((year.totals?.daysInAll ?? 0) >= 365 && year.days.count == year.totals?.days && year.days.allSatisfy { $0.people > 0 && $0.messages > 0 })
        #expect(year.busiest?.day != nil && year.streak.map { $0.days > 1 && $0.from != nil } == true)
        #expect(year.people.map(\.rank) == Array(1...year.people.count) && year.people.contains { if case .up(let places) = $0.move { places > 0 } else { false } })
        #expect(year.new.allSatisfy { $0.day?.year == which } && year.back.allSatisfy { $0.yearsOfSilence >= 2 })
        #expect(!year.missed.isEmpty && year.missedTotal >= year.missed.count)
        #expect(try await examples.lifeYear(life.last).isPartial)
        await #expect(throws: Failure.refused(text: "", code: Examples.leftOut)) { try await examples.lifeYear(life.first) }
    }

    @Test func theBoardKnowsItsDays() throws {
        func page(_ year: Int, lastDay: Int) throws -> LifeYear {
            try JSONDecoder().decode(LifeYear.self, from: Data(#"{"year": \#(year), "totals": {"days_total": \#(lastDay)}, "days": [["01-02", 1, 3], ["02-28", 8, 20], ["03-01", 3, 4], ["13-01", 1, 1], ["x", 1, 1], ["04-01"]]}"#.utf8))
        }
        let board = YearBoard(try page(2020, lastDay: 366))
        #expect(board.count(2, 28)?.messages == 20 && board.count(1, 1) == nil)
        #expect(board.level(1, 1) == 0 && board.level(1, 2) == 1 && board.level(3, 1) == 2 && board.level(2, 28) == 4)
        #expect(board.level(2, 29) == 0 && board.level(2, 30) == nil && board.level(4, 31) == nil && board.level(12, 31) == 0 && board.level(0, 1) == nil && board.level(13, 1) == nil)
        #expect(YearBoard(try page(2100, lastDay: 365)).length(of: 2) == 28)
        let partial = YearBoard(try page(2023, lastDay: 60))
        #expect(partial.level(3, 1) == 2 && partial.level(3, 2) == nil)
    }
}
