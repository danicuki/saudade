import XCTest

/// Goes through every screen with the invented people and keeps a picture of each. The workflow runs
/// it on a small and a large phone and hands the pictures over (.github/workflows/ios.yml).
final class ScreensTests: XCTestCase {
    private var app: XCUIApplication!
    private var look = ""

    override func setUp() { continueAfterFailure = true }

    @MainActor func testLight() { tour("light", .light) }
    @MainActor func testDark() { tour("dark", .dark) }

    /// The same screens in Portuguese: a sentence left in English shows in the pictures.
    @MainActor func testPortuguese() {
        open("pt", .light, ["-AppleLanguages", "(pt)", "-AppleLocale", "pt_BR"])
        XCTAssertTrue(app.navigationBars["Início"].waitForExistence(timeout: 20))
        mainScreens()
    }

    /// The largest letters of the accessibility settings: nothing may be cut or overlap.
    @MainActor func testLargestLetters() {
        open("large-text", .light, ["-UIPreferredContentSizeCategoryName", "UICTContentSizeCategoryAccessibilityXXXL"])
        mainScreens()
    }

    /// The system's own check of what VoiceOver says and of the size of what is tapped. A button
    /// without a name fails; the rest is printed in the log, to be looked at.
    @MainActor func testAccessibility() throws {
        open("audit", .light)
        XCTAssertTrue(screen("home").waitForExistence(timeout: 20))
        for (tab, name) in [(0, "home"), (1, "people"), (2, "more")] {
            app.tabBars.buttons.element(boundBy: tab).tap()
            _ = screen(name).waitForExistence(timeout: 10)
            try app.performAccessibilityAudit(for: [.sufficientElementDescription, .hitRegion, .elementDetection]) { issue in
                print("AUDIT \(name): \(issue.compactDescription) \(issue.element?.debugDescription.prefix(160) ?? "")")
                return issue.auditType != .sufficientElementDescription
            }
        }
    }

    // MARK: The tour

    @MainActor private func tour(_ look: String, _ appearance: XCUIDevice.Appearance) {
        open(look, appearance)
        mainScreens()

        // Home and what it opens
        app.tabBars.buttons.element(boundBy: 0).tap()
        if tapText("See the whole day") {
            shot("05-this-day", when: screen("this-day"))
            back()
        }
        if tapText("uncertain role") {
            shot("06-uncertain-roles", when: app.navigationBars["Uncertain roles"])
            back()
        }

        // The list, searched and filtered
        app.tabBars.buttons.element(boundBy: 1).tap()
        app.buttons["filters"].tap()
        shot("07-filters", when: app.buttons["show"])
        app.buttons["show"].tap()
        let search = app.searchFields.firstMatch
        if search.waitForExistence(timeout: 5) {
            search.tap()
            search.typeText("zzz")
            shot("08-nobody-found", when: app.staticTexts.containing(NSPredicate(format: "label CONTAINS 'zzz'")).firstMatch)
        } else {
            XCTFail("no search field")
        }

        // Without a computer
        app.terminate()
        app.launch()
        XCTAssertTrue(screen("home").waitForExistence(timeout: 20))
        app.tabBars.buttons.element(boundBy: 2).tap()
        app.buttons["leave-examples"].tap()
        shot("09-welcome", when: app.buttons["examples"])
        app.buttons["examples"].tap()
        XCTAssertTrue(screen("home").waitForExistence(timeout: 20))
    }

    /// Home, the list, a person from top to bottom, the form and More.
    @MainActor private func mainScreens() {
        shot("01-home", when: screen("home"))
        app.swipeUp()
        shot("01-home-2")

        app.tabBars.buttons.element(boundBy: 1).tap()
        shot("02-people", when: row)

        row.tap()
        shot("03-person", when: screen("person"))
        app.buttons["edit"].tap()
        shot("03-person-edit", when: app.textFields["name"])
        app.navigationBars.buttons.element(boundBy: 0).tap()
        XCTAssertTrue(app.textFields["name"].waitForNonExistence(timeout: 5))
        for part in 2...6 {
            app.swipeUp()
            shot("03-person-\(part)")
        }
        back()

        app.tabBars.buttons.element(boundBy: 2).tap()
        shot("04-more", when: screen("more"))
    }

    // MARK: Hands and eyes

    @MainActor private func open(_ look: String, _ appearance: XCUIDevice.Appearance, _ arguments: [String] = []) {
        self.look = look
        XCUIDevice.shared.appearance = appearance
        app = XCUIApplication()
        app.launchArguments = ["-demo"] + arguments
        app.launch()
    }

    @MainActor private func screen(_ name: String) -> XCUIElement { app.descendants(matching: .any).matching(identifier: name).firstMatch }
    @MainActor private var row: XCUIElement { screen("person-row") }
    @MainActor private func back() { app.navigationBars.buttons.element(boundBy: 0).tap() }

    /// Taps a line by part of its text, going down the list to find it.
    @MainActor private func tapText(_ text: String) -> Bool {
        let line = app.descendants(matching: .any).matching(NSPredicate(format: "label CONTAINS %@", text)).firstMatch
        for _ in 0..<8 {
            if line.exists, line.isHittable {
                line.tap()
                return true
            }
            app.swipeUp()
        }
        XCTFail("no “\(text)” on the screen")
        return false
    }

    /// Keeps a picture, once what it must show is there.
    @MainActor private func shot(_ name: String, when element: XCUIElement? = nil) {
        if let element { XCTAssertTrue(element.waitForExistence(timeout: 20), "\(look): \(name) did not open") }
        let picture = XCTAttachment(screenshot: XCUIScreen.main.screenshot())
        picture.name = "\(look)_\(name)"
        picture.lifetime = .keepAlways
        add(picture)
    }
}
