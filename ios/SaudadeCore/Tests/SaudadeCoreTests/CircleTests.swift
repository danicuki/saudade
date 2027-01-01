import Foundation
import Testing
@testable import SaudadeCore

@Suite("Circles") struct CircleTests {
    private let examples = Examples(folder: Files.contract).api

    private func circles(_ text: String) throws -> [SocialCircle] { try JSONDecoder().decode(CirclesPage.self, from: Data(text.utf8)).circles }

    @Test func theExamplesHaveEveryCircleTheyList() async throws {
        let page = try await examples.circles()
        #expect(page.isBuilt && page.circles.count > 5 && page.people > 100)
        for circle in page.circles {
            let whole = try await examples.circle(circle.key)
            #expect(whole.name == circle.name && whole.members.count == circle.size && !whole.sources.isEmpty)
            #expect(whole.rhythm.count > 1 && whole.rhythm.contains { $0.count > 0 })
        }
    }

    @Test func ordersKeepTheOneOfTheComputerBetweenEquals() throws {
        let found = try circles(#"""
        {"circles": [{"key": "a", "size": 5, "first_year": 2001, "last_year": 2020}, {"key": "b", "size": 9, "first_year": 1999, "last_year": 2026},
                     {"key": "c", "size": 5, "last_year": 2026}]}
        """#)
        func keys(_ order: CircleOrder) -> String { order.sort(found).map(\.key).joined() }
        #expect(keys(.today) == "abc" && keys(.size) == "bac" && keys(.newest) == "bca" && keys(.oldest) == "bac")
    }

    @Test func searchesInNamesGroupsAndParts() throws {
        let found = try circles(#"""
        {"circles": [{"key": "a", "name": "Turma de São João", "sources": [{"kind": "domain", "title": "school.example"}]},
                     {"key": "b", "name": "Rowing", "subs": [{"key": "c", "name": "Sunday crew"}]}]}
        """#)
        #expect(found.holding("sao turma").map(\.key) == ["a"])
        #expect(found.holding("school.ex").map(\.key) == ["a"])
        #expect(found.holding("crew").map(\.key) == ["b"])
        #expect(found.holding("  ").count == 2 && found.holding("crew turma").isEmpty)
    }

    @Test func theYearsHaveNoHoles() {
        #expect(YearCount.row(["2004": 2, "2001": 7]).map(\.count) == [7, 0, 0, 2])
        #expect(YearCount.row([:]).isEmpty)
    }
}
