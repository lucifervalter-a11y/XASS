import XCTest
import CryptoKit
@testable import XASS

final class XAIPSTests: XCTestCase {
    func testXAIPSBrowserVector() throws {
        // Test-only scalars 1 and 2. Independently computed using Node's crypto module.
        let a = XAIPSIdentity(try P256.KeyAgreement.PrivateKey(rawRepresentation: Data(repeating: 0, count: 31) + Data([1])))
        let b = XAIPSIdentity(try P256.KeyAgreement.PrivateKey(rawRepresentation: Data(repeating: 0, count: 31) + Data([2])))
        let left = try a.pair(room: "ABCDE23456", other: b.key, creator: true)
        let right = try b.pair(room: "ABCDE23456", other: a.key, creator: false)
        XCTAssertEqual(left.verification, "8126 6807")
        XCTAssertEqual(left.verification, right.verification)
        let remembered = left.localPair()
        XCTAssertEqual(remembered, right.localPair())
        XCTAssertEqual(try XAIPSCipher.rendezvous(remembered), "zmCaSggQh_eH8QItZH41gLW1SzU8klf3iuFhmTdNJlg")
        let forward = try left.proof(remembered)
        XCTAssertEqual(forward, "EKwakeaX1nhmJHF6A80l-EhiiFx9uFmi1XfEIqqhxgc")
        XCTAssertEqual(try right.proof(remembered), "uVpkU5acjuB7M9TXS72SygBTgznzYXZ_lrHklm9x274")
        XCTAssertTrue(right.accepts(forward, key: remembered))
        XCTAssertFalse(left.accepts(forward, key: remembered))
        XCTAssertFalse(right.accepts(forward, key: Data(repeating: 0, count: 32)))
        XCTAssertFalse(right.accepts("invalid", key: remembered))
        XCTAssertThrowsError(try left.proof(Data()))
        let next = XAIPSIdentity()
        let nextRight = try next.pair(room: "ABCDE23456", other: a.key, creator: false)
        XCTAssertFalse(nextRight.accepts(forward, key: remembered))
        let packet = try left.seal(["type": "verified"])
        XCTAssertEqual(packet["box"] as? String, "jKYcmKPWOYojhlG3ZvPOs68YubX_KcRipJgwUaDziZj4o7E")
        XCTAssertThrowsError(try left.open(packet))
        XCTAssertEqual(try right.open(packet)["type"] as? String, "verified")
        XCTAssertThrowsError(try right.open(packet))
        XCTAssertThrowsError(try a.pair(room: "ABCDE23456", other: b.key, creator: true))
    }
}
