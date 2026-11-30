import Foundation
import XCTest
@testable import XASSMacStatus

private actor FakeTransport: Transport {
    private var responses: [Reply]
    private(set) var requests: [URLRequest] = []
    init(_ responses: [Reply]) { self.responses = responses }

    func send(_ request: URLRequest) async throws -> Reply {
        requests.append(request)
        guard !responses.isEmpty else { throw URLError(.badServerResponse) }
        return responses.removeFirst()
    }
}

private actor DelayedTransport: Transport {
    private var pending: CheckedContinuation<Reply, Never>?
    private var entered: CheckedContinuation<Void, Never>?

    func send(_ request: URLRequest) async -> Reply {
        if request.httpMethod == "HEAD" { return supported }
        return await withCheckedContinuation { continuation in
            pending = continuation
            entered?.resume()
            entered = nil
        }
    }

    func waitForRequest() async {
        if pending == nil {
            await withCheckedContinuation { entered = $0 }
        }
    }

    func finish(_ reply: Reply) {
        pending?.resume(returning: reply)
        pending = nil
    }
}

private let supported = Reply(status: 204, body: Data(), statusOnlyHeader: "1")
private let claim = Reply(status: 200, body: Data(
    #"{"ok":true,"status_only":true,"source_type":"CUSTOM","source_name":"Studio-2","agent_api_key":"ag_synthetic"}"#.utf8))
private let heartbeat = Reply(status: 200, body: Data(
    #"{"ok":true,"source_name":"Studio-2","commands":[{"command":"ignored"}]}"#.utf8))

final class StatusAgentTests: XCTestCase {
    @MainActor func testConsentPayloadsAndOptionalMetrics() async throws {
        let fake = FakeTransport([supported, claim, heartbeat, heartbeat])
        let agent = StatusAgent(transport: fake) { battery, thermal in
            Metrics(battery_percent: battery ? 48 : nil, thermal_state: thermal ? "nominal" : nil)
        }
        let server = "https://example.invalid:8443"
        XCTAssertNil(agent.pair(origin: server, label: "Studio", code: "TEST-CODE", consent: false))
        for invalid in ["http://example.invalid", "https://user@example.invalid", server + "/extra",
                        server + "?q=1", server + "#fragment"] {
            XCTAssertNil(agent.pair(origin: invalid, label: "Studio", code: "TEST-CODE", consent: true))
        }
        let before = await fake.requests
        XCTAssertTrue(before.isEmpty)
        await agent.pair(origin: server, label: "Studio", code: "TEST-CODE", consent: true)?.value
        XCTAssertEqual(agent.name, "Studio-2")
        await agent.sendStatus()?.value
        agent.shareBattery = true
        agent.shareThermal = true
        await agent.sendStatus()?.value
        let all = await fake.requests
        XCTAssertEqual(all.first?.httpMethod, "HEAD")
        XCTAssertEqual(all.first?.url?.absoluteString, server + "/agent/pair/claim")
        XCTAssertNil(all.first?.httpBody)
        XCTAssertNil(all.first?.value(forHTTPHeaderField: "X-API-Key"))
        let requests = Array(all.dropFirst())
        guard requests.count == 3 else { return XCTFail("Unexpected request count") }
        XCTAssertEqual(requests.map { $0.url?.path }, ["/agent/pair/claim", "/agent/heartbeat", "/agent/heartbeat"])
        XCTAssertTrue(requests.allSatisfy { $0.httpMethod == "POST" && $0.url?.host == "example.invalid" })
        XCTAssertNil(requests[0].value(forHTTPHeaderField: "X-API-Key"))
        let pairing = try object(requests[0])
        XCTAssertEqual(pairing["pair_code"] as? String, "TEST-CODE")
        XCTAssertEqual(pairing["source_name"] as? String, "Studio")
        XCTAssertEqual(pairing["source_type"] as? String, "CUSTOM")
        XCTAssertEqual(pairing["status_only"] as? Bool, true)
        let first = try object(requests[1])
        XCTAssertEqual(requests[1].value(forHTTPHeaderField: "X-API-Key"), "ag_synthetic")
        XCTAssertEqual(Set(first.keys), ["metrics", "source_name", "source_type", "tags", "agent_distribution"])
        XCTAssertEqual(first["source_name"] as? String, "Studio-2")
        XCTAssertEqual(first["source_type"] as? String, "CUSTOM")
        XCTAssertEqual(first["agent_distribution"] as? String, "status-only")
        XCTAssertEqual(first["tags"] as? [String], ["macos"])
        XCTAssertEqual((first["metrics"] as? [String: Any])?.count, 0)
        let second = try object(requests[2])["metrics"] as? [String: Any]
        XCTAssertEqual(second?["battery_percent"] as? Int, 48)
        XCTAssertEqual(second?["thermal_state"] as? String, "nominal")
        XCTAssertTrue(agent.message.contains("Статус принят"))
        agent.disconnect()
        XCTAssertNil(agent.sendStatus())
        XCTAssertFalse(agent.shareBattery)
    }

    @MainActor func testUnsupportedServerReceivesNoCodeOrPostRequest() async {
        let unsupported = [
            Reply(status: 405, body: Data()), Reply(status: 204, body: Data()),
            Reply(status: 204, body: Data(), statusOnlyHeader: "0"),
            Reply(status: 200, body: Data(), statusOnlyHeader: "1"),
            Reply(status: 307, body: Data(), statusOnlyHeader: "1")
        ]
        for response in unsupported {
            let fake = FakeTransport([response])
            let agent = StatusAgent(transport: fake)
            await agent.pair(origin: "https://example.invalid", label: "Studio", code: "TEST", consent: true)?.value
            let requests = await fake.requests
            XCTAssertEqual(requests.map { $0.httpMethod }, ["HEAD"])
            XCTAssertEqual(requests.first?.url?.absoluteString, "https://example.invalid/agent/pair/claim")
            XCTAssertNil(requests.first?.httpBody)
            XCTAssertTrue(requests.first?.allHTTPHeaderFields?.isEmpty ?? true)
            XCTAssertNil(agent.name)
            XCTAssertNil(agent.sendStatus())
            XCTAssertTrue(agent.message.contains("Обновите сервер"))
        }
    }

    @MainActor func testRequiresServerConfirmationOfStatusOnlyCredential() async throws {
        for confirmation: Bool? in [nil, false] {
            var legacy: [String: Any] = ["ok": true, "source_type": "CUSTOM", "source_name": "Studio-2",
                                         "agent_api_key": "ag_synthetic"]
            if let confirmation { legacy["status_only"] = confirmation }
            let body = try JSONSerialization.data(withJSONObject: legacy)
            let fake = FakeTransport([supported, Reply(status: 200, body: body)])
            let agent = StatusAgent(transport: fake)
            await agent.pair(origin: "https://example.invalid", label: "Studio", code: "TEST", consent: true)?.value
            XCTAssertNil(agent.name)
            XCTAssertNil(agent.sendStatus())
            XCTAssertTrue(agent.message.contains("отозвать"))
            let requests = await fake.requests
            XCTAssertEqual(requests.map { $0.httpMethod }, ["HEAD", "POST"])
        }
    }

    @MainActor func testRevocationForgetsKeyAndInvalidAckDoesNotReportSuccess() async {
        for status in [401, 403, 410] {
            let fake = FakeTransport([supported, claim, Reply(status: 200, body: Data(
                #"{"ok":true,"source_name":"wrong"}"#.utf8)), Reply(status: status, body: Data())])
            let agent = StatusAgent(transport: fake, sample: { _, _ in Metrics() })
            await agent.pair(origin: "https://example.invalid", label: "Studio", code: "TEST", consent: true)?.value
            await agent.sendStatus()?.value
            XCTAssertFalse(agent.message.contains("Статус принят"))
            await agent.sendStatus()?.value
            XCTAssertNil(agent.name)
            XCTAssertNil(agent.sendStatus())
        }
    }

    @MainActor func testDisconnectDiscardsLateClaim() async {
        let fake = DelayedTransport()
        let agent = StatusAgent(transport: fake)
        let task = agent.pair(origin: "https://example.invalid", label: "Studio", code: "TEST", consent: true)
        await fake.waitForRequest()
        agent.disconnect()
        await fake.finish(claim)
        await task?.value
        XCTAssertNil(agent.name)
        XCTAssertNil(agent.sendStatus())
        XCTAssertFalse(agent.busy)
    }

    private func object(_ request: URLRequest) throws -> [String: Any] {
        let data = try XCTUnwrap(request.httpBody)
        return try XCTUnwrap(JSONSerialization.jsonObject(with: data) as? [String: Any])
    }
}