import LocalAuthentication
import Observation
import SaudadeCore
import SwiftUI
import UIKit

/// Asks for Face ID, Touch ID or the passcode to open the app, and covers it in the app switcher.
///
/// The cover is a window of its own, above every sheet and alert. It goes up in the same moment iOS
/// says the app is leaving, before the picture for the app switcher is taken.
@MainActor @Observable
final class Lock {
    /// Coming back within this time does not ask again.
    static let grace = Duration.seconds(60)
    private static let key = "asksToOpen"

    private(set) var isLocked: Bool
    private(set) var isAsking = false
    /// The person wants to be asked. On until they turn it off.
    private(set) var isOn: Bool
    /// This iPhone has no passcode: there is nothing to ask for.
    private(set) var cannotAsk = false

    @ObservationIgnored private let settings: UserDefaults
    @ObservationIgnored private let now: () -> ContinuousClock.Instant
    @ObservationIgnored private let ask: @MainActor (String) async -> Answer
    @ObservationIgnored private var leftAt: ContinuousClock.Instant?
    /// Something private may be on the screen. Nothing to hide in the examples or before pairing.
    @ObservationIgnored private var isGuarding = true
    /// Asks by itself once each time the app comes to the front; after a "no" the person taps.
    @ObservationIgnored private var shouldAsk = true
    @ObservationIgnored private var window: UIWindow?

    enum Answer { case yes, no, noPasscode }

    init(settings: UserDefaults = .standard, now: @escaping () -> ContinuousClock.Instant = { .now },
         ask: @escaping @MainActor (String) async -> Answer = Lock.askOwner) {
        self.settings = settings
        self.now = now
        self.ask = ask
        let isOn = settings.object(forKey: Self.key) as? Bool ?? true
        self.isOn = isOn
        isLocked = isOn
    }

    // MARK: Coming and going

    func guards(_ guards: Bool) {
        isGuarding = guards
        if !guards { isLocked = false }
        updateWindow(covered: false)
    }

    func willResign() {
        if isGuarding, !isAsking { updateWindow(covered: true) }
    }

    func didLeave() {
        leftAt = leftAt ?? now()
        shouldAsk = true
        if isGuarding { updateWindow(covered: true) }
    }

    func didReturn() {
        if let leftAt, isGuarding, isOn, now() - leftAt > Self.grace { isLocked = true }
        leftAt = nil
        updateWindow(covered: false)
        if isLocked, shouldAsk { Task { await unlock() } }
    }

    func unlock() async {
        guard isLocked, !isAsking else { return }
        shouldAsk = false
        let answer = await asked(String(localized: "Open your map of people"))
        if answer != .no { isLocked = false }
        updateWindow(covered: false)
    }

    /// The switch in More. It moves only when the change is allowed.
    var asksToOpen: Bool {
        get { isOn }
        set { Task { await turn(on: newValue) } }
    }

    /// Turning it off is asked too, so nobody does it with a phone left open on a table.
    func turn(on: Bool) async {
        if !on, isOn, await asked(String(localized: "Stop asking to open Saudade")) == .no { return }
        isOn = on
        settings.set(on, forKey: Self.key)
    }

    private func asked(_ reason: String) async -> Answer {
        isAsking = true
        defer { isAsking = false }
        let answer = await ask(reason)
        cannotAsk = answer == .noPasscode
        return answer
    }

    static func askOwner(_ reason: String) async -> Answer {
        let context = LAContext()
        var problem: NSError?
        guard context.canEvaluatePolicy(.deviceOwnerAuthentication, error: &problem) else {
            return problem?.code == LAError.passcodeNotSet.rawValue ? .noPasscode : .no
        }
        return (try? await context.evaluatePolicy(.deviceOwnerAuthentication, localizedReason: reason)) == true ? .yes : .no
    }

    // MARK: The cover

    func attach(_ scene: UIWindowScene) {
        guard window?.windowScene !== scene else { return }
        let cover = UIWindow(windowScene: scene)
        cover.windowLevel = .alert + 1
        cover.rootViewController = UIHostingController(rootView: CoverView().environment(self).tint(.ember))
        cover.isHidden = true
        window = cover
        updateWindow(covered: false)
    }

    private func updateWindow(covered: Bool) {
        guard let window else { return }
        let shows = covered || (isLocked && isGuarding)
        if shows, window.isHidden { window.windowScene?.keyWindow?.endEditing(true) }
        window.isHidden = !shows
    }
}

/// What hides the app: its name, and the button to open it while it is locked.
private struct CoverView: View {
    @Environment(Lock.self) private var lock

    var body: some View {
        VStack(spacing: 20) {
            Rings().frame(width: 84, height: 84)
            Text(verbatim: "Saudade").font(.largeTitle.weight(.semibold)).bookish()
            if lock.isLocked {
                Button {
                    Task { await lock.unlock() }
                } label: {
                    Label("Open", systemImage: "lock.open")
                }
                .prominent()
                .controlSize(.large)
                .disabled(lock.isAsking)
            }
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .background(Color.paper)
    }
}

/// The sign of Saudade: one person, and the rings of the others around.
struct Rings: View {
    var body: some View {
        Canvas { drawing, size in
            let unit = size.width / 32
            func circle(_ x: CGFloat, _ y: CGFloat, _ radius: CGFloat) -> Path {
                Path(ellipseIn: CGRect(x: (x - radius) * unit, y: (y - radius) * unit, width: 2 * radius * unit, height: 2 * radius * unit))
            }
            var outer = Path()
            outer.addArc(center: CGPoint(x: 15.96 * unit, y: 16.04 * unit), radius: 12.2 * unit,
                         startAngle: .degrees(-26.4), endAngle: .degrees(-63.6), clockwise: false)
            drawing.stroke(outer, with: .color(Band.past.color.opacity(0.72)), style: StrokeStyle(lineWidth: 1.9 * unit, lineCap: .round))
            drawing.stroke(circle(15.5, 16.5, 7.4), with: .color(Band.present.color.opacity(0.78)), lineWidth: 1.9 * unit)
            drawing.fill(circle(15.5, 16.5, 3.4), with: .color(Band.close.color))
            drawing.fill(circle(24.6, 7.4, 2.3), with: .color(Band.past.color))
        }
        .accessibilityHidden(true)
    }
}
