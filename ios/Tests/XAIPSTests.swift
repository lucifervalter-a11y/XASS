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
        let packet = try left.seal(["type": "verified"])
        XCTAssertEqual(packet["box"] as? String, "jKYcmKPWOYojhlG3ZvPOs68YubX_KcRipJgwUaDziZj4o7E")
        XCTAssertThrowsError(try left.open(packet))
        XCTAssertEqual(try right.open(packet)["type"] as? String, "verified")
        XCTAssertThrowsError(try right.open(packet))
        XCTAssertThrowsError(try a.pair(room: "ABCDE23456", other: b.key, creator: true))
    }
}
