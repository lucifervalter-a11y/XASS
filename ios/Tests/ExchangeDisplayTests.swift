import XCTest
@testable import XASS

final class ExchangeDisplayTests: XCTestCase {
    let code = String(repeating: "A", count: 22)
    let offer = "v=0\r\nm=video 9 UDP/TLS/RTP/SAVPF 96\r\na=fingerprint:sha-256 AB:CD\r\na=sendonly\r\na=candidate:1 1 UDP 1 127.0.0.1 5555 typ host\r\n"

    func testMiniPlayerRetainsSpaceForTabsDuringTransition() {
        XCTAssertEqual(PlayerLayout.clearance(measured: 0, previous: 72, minimum: 66), 66)
        XCTAssertEqual(PlayerLayout.clearance(measured: 84, previous: 72, minimum: 66), 84)
        XCTAssertEqual(PlayerLayout.clearance(measured: 380, previous: 72, minimum: 66), 72)
        XCTAssertEqual(PlayerLayout.clearance(measured: -32, previous: 72, minimum: 66), 72)
        XCTAssertEqual(PlayerLayout.clearance(measured: 0, previous: 72, minimum: 0), 0)
    }

    func testTabScrollRangeKeepsTheLastControlAboveTheFloatingPlayer() {
        XCTAssertEqual(PlayerLayout.miniFootprint(height: 70, host: 800, tab: 751, clearance: 66), 87)
        XCTAssertEqual(PlayerLayout.miniFootprint(height: 92, host: 800, tab: 734, clearance: 66), 92)
        XCTAssertEqual(PlayerLayout.miniFootprint(height: 70, host: 800, tab: 800, clearance: 0), 70)
        XCTAssertEqual(PlayerLayout.miniFootprint(height: 70, host: 800, tab: 0, clearance: 66), 70)
        XCTAssertEqual(PlayerLayout.miniFootprint(height: 70, host: nil, tab: nil, clearance: 66), 70)
    }

    func testDeclinesAnythingOtherThanUnidirectionalVideo() {
        let answer = offer.replacingOccurrences(of: "a=sendonly", with: "a=recvonly")
        XCTAssertTrue(ExchangeDisplay.valid(offer, offer: true))
        XCTAssertTrue(ExchangeDisplay.valid(answer, offer: false))
        XCTAssertFalse(ExchangeDisplay.valid(answer, offer: true))
        for bad in [offer + "m=audio 9 UDP/TLS/RTP/SAVPF 96\r\n",
                    offer + "m=application 9 DTLS/SCTP webrtc-datachannel\r\n",
                    offer.replacingOccurrences(of: "sendonly", with: "sendrecv"),
                    offer.replacingOccurrences(of: "video", with: "audio"),
                    offer.replacingOccurrences(of: "fingerprint", with: "invalid"),
                    offer + "\0", offer + String(repeating: "x",count: 24_001)] {
            XCTAssertFalse(ExchangeDisplay.valid(bad, offer: true))
        }
    }

    func testPairScopedToEnrolledAccountAndOrigin() throws {
        let a = try ServerOrigin("https://a.example.org")
        let b = try ServerOrigin("https://b.example.org")
        let k = try XCTUnwrap(ExchangePair.identity(origin: a, owner: 10, enrollment: "one"))
        XCTAssertNil(ExchangePair.identity(origin: a, owner: 0, enrollment: "one"))
        XCTAssertNil(ExchangePair.identity(origin: a, owner: 10, enrollment: ""))
        XCTAssertNotEqual(k, ExchangePair.identity(origin: a, owner: 11, enrollment: "one"))
        XCTAssertNotEqual(k, ExchangePair.identity(origin: a, owner: 10, enrollment: "two"))
        XCTAssertNotEqual(k, ExchangePair.identity(origin: b, owner: 10, enrollment: "one"))
    }

    @MainActor func testInviteCannotActivateDisplayUntilWatchAndStopsOnBackground() {
        let v = ExchangeDisplay()
        var sent = [String]()
        v.foreground = { true }
        v.send = { kind, _ in sent.append(kind) }
        v.capability(true)
        v.receive("screen-request", id: code, sdp: nil)
        XCTAssertEqual(v.phase, .requested)
        XCTAssertTrue(sent.isEmpty)
        v.beginFrames()
        v.watch()
        XCTAssertTrue(sent.isEmpty)
        XCTAssertNil(v.surface)
        v.stop()
        XCTAssertEqual(sent, ["screen-end"])
        v.receive("screen-invite", id: code, sdp: nil)
        XCTAssertEqual(v.phase, .invited)
        v.receive("screen-offer", id: code, sdp: offer)
        XCTAssertEqual(v.phase, .idle)
        XCTAssertNil(v.surface)
        v.receive("screen-invite", id: code, sdp: nil)
        v.watch()
        XCTAssertEqual(sent.last, "screen-watch")
        v.inactive(background: true)
        XCTAssertEqual(v.phase, .idle)
        XCTAssertEqual(sent.last, "screen-end")
        XCTAssertNil(v.surface)
        v.foreground = { false }
        let count = sent.count
        v.offer()
        v.request()
        XCTAssertEqual(sent.count, count)
        v.receive("screen-invite", id: code, sdp: nil)
        XCTAssertEqual(sent.count, count + 1)
        XCTAssertEqual(v.phase, .idle)
    }

    @MainActor func testRefusalAndTimeoutCannotStartCapture() async throws {
        let v = ExchangeDisplay(timeout: .milliseconds(5))
        v.foreground = { true }
        var packets = [(String,String)]()
        v.send = { kind, body in packets.append((kind, body["id"] as? String ?? "")) }
        v.request()
        XCTAssertTrue(packets.isEmpty)
        v.capability(true)
        v.request()
        let id = try XCTUnwrap(packets.first?.1)
        XCTAssertEqual(packets.first?.0, "screen-request")
        v.receive("screen-end", id: id, sdp: nil)
        XCTAssertEqual(v.phase, .idle)
        v.offer()
        let pending = try XCTUnwrap(packets.last?.1)
        XCTAssertEqual(packets.last?.0, "screen-invite")
        XCTAssertNotEqual(id, pending)
        v.receive("screen-watch", id: id, sdp: nil)
        XCTAssertEqual(v.phase, .waiting)
        for _ in 0..<100 {
            if v.phase == .idle { break }
            try await Task.sleep(for: .milliseconds(10))
        }
        XCTAssertEqual(v.phase, .idle)
        XCTAssertEqual(packets.last?.0, "screen-end")
        XCTAssertEqual(packets.last?.1, pending)
        v.receive("screen-watch", id: pending, sdp: nil)
        XCTAssertEqual(v.phase, .idle)
        XCTAssertNil(v.surface)
    }
}
