import Foundation
import Testing
@testable import SaudadeCore

@Suite("Companies") @MainActor struct CompanyTests {
    private let examples = Examples(folder: Files.contract).api

    @Test func eachCompanyOfTheExamplesHasItsPage() async throws {
        let store = SearchStore(api: examples, query: CompaniesQuery())
        await store.loadIfNeeded()
        #expect(store.failure == nil && !store.rows.isEmpty && store.total == store.rows.count)
        for row in store.rows {
            let found = try await examples.company(row.uid)
            #expect(found.company.uid == row.uid && !found.isPerson && !found.accounts.isEmpty)
            #expect(found.staff.count == row.people)
        }
    }

    @Test func theOrderSaysItsDirection() async throws {
        let transport = FakeTransport { _, _, _ in json(#"{"total": 0, "page": 1, "rows": []}"#) }
        let api = API(pauses: []) { try await transport.send($0, to: home, token: nil, language: "en") }
        var query = CompaniesQuery()
        #expect(CompaniesQuery.Sort.allCases.map(\.direction) == ["desc", "desc", "asc"])
        query.sort = .name
        #expect(try await api.companies(query, page: 1).rows.isEmpty)
        #expect(transport.asked.count == 1)
    }

    @Test func aRobotIsNeitherPersonNorCompany() throws {
        let page = try JSONDecoder().decode(CompanyPage.self, from: Data(#"{"uid": "p1", "name": "Helper", "kind": "outro", "dnc": true, "shut_reason": "blocked"}"#.utf8))
        #expect(page.isOther && !page.isPerson && page.company.keptOut && !page.saidKeepOut && page.shutReason == "blocked")
    }
}
