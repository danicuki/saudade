import Foundation
import Testing
@testable import Saudade

@MainActor @Suite("The lock", .timeLimit(.minutes(1)))
struct LockTests {
    /// A clock and an owner that do what the test says.
    @MainActor final class World {
        var now = ContinuousClock.now
        var answer = Lock.Answer.yes
        var asked = 0
        let settings: UserDefaults

        init() {
            let name = "lock-\(UUID().uuidString)"
            settings = UserDefaults(suiteName: name)!
            settings.removePersistentDomain(forName: name)
        }

        func lock() -> Lock {
            Lock(settings: settings, now: { self.now }, ask: { _ in
                self.asked += 1
                return self.answer
            })
        }
    }

    @Test func asksAtTheStartAndAfterAMinuteAway() async {
        let world = World()
        let lock = world.lock()
        #expect(lock.isLocked && lock.isOn)
        await lock.unlock()
        #expect(!lock.isLocked)
        for (away, locks) in [(30, false), (61, true)] {
            lock.willResign()
            lock.didLeave()
            world.now += .seconds(away)
            lock.didReturn()
            #expect(lock.isLocked == locks)
        }
    }

    @Test func aNoKeepsItLockedUntilTheNextTap() async {
        let world = World()
        world.answer = .no
        let lock = world.lock()
        await lock.unlock()
        #expect(lock.isLocked)
        world.answer = .yes
        await lock.unlock()
        #expect(!lock.isLocked && world.asked == 2)
    }

    @Test func aPhoneWithoutPasscodeOpens() async {
        let world = World()
        world.answer = .noPasscode
        let lock = world.lock()
        await lock.unlock()
        #expect(!lock.isLocked && lock.cannotAsk)
    }

    @Test func turningItOffIsAskedAndRemembered() async {
        let world = World()
        let lock = world.lock()
        await lock.unlock()
        world.answer = .no
        await lock.turn(on: false)
        #expect(lock.isOn)
        world.answer = .yes
        await lock.turn(on: false)
        #expect(!lock.isOn && !world.lock().isLocked)
    }

    @Test func nothingToGuardNothingToAsk() {
        let world = World()
        let lock = world.lock()
        lock.guards(false)
        lock.didLeave()
        world.now += .seconds(3_600)
        lock.didReturn()
        #expect(!lock.isLocked && world.asked == 0)
    }
}
