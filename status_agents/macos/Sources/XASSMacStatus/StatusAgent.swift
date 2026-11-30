import Foundation
import Combine

private struct Claim: Encodable {
    let status_only = true
    let pair_code: String
    let source_name: String
    let source_type = "CUSTOM"
}

private struct ClaimReply: Decodable {
    let ok: Bool
    let status_only: Bool?
    let source_name: String
    let source_type: String
    let agent_api_key: String
}

private struct Heartbeat: Encodable {
    let source_name: String
    let metrics: Metrics
    let source_type = "CUSTOM"
    let tags = ["macos"]
    let agent_distribution = "status-only"
}

private struct Acknowledgement: Decodable {
    let ok: Bool
    let source_name: String
}

private struct Connection {
    let origin: URL
    let name: String
    let key: String
}

private func post<T: Encodable>(_ url: URL, body: T, key: String? = nil) throws -> URLRequest {
    var request = URLRequest(url: url)
    request.httpMethod = "POST"
    request.setValue("application/json", forHTTPHeaderField: "Content-Type")
    if let key { request.setValue(key, forHTTPHeaderField: "X-API-Key") }
    request.httpBody = try JSONEncoder().encode(body)
    return request
}

@MainActor
final class StatusAgent: ObservableObject {
    @Published private(set) var name: String?
    @Published private(set) var busy = false
    @Published private(set) var message = "Отключено"
    @Published var shareBattery = false
    @Published var shareThermal = false

    private let transport: Transport
    private let sample: (Bool, Bool) -> Metrics
    private var connection: Connection?
    private var operation: Task<Void, Never>?
    private var generation = UUID()

    init(transport: Transport = HTTPSClient(), sample: @escaping (Bool, Bool) -> Metrics = Metrics.sample) {
        self.transport = transport
        self.sample = sample
    }

    @discardableResult
    func pair(origin: String, label: String, code: String, consent: Bool) -> Task<Void, Never>? {
        guard !busy, connection == nil else { return nil }
        let cleanName = label.trimmingCharacters(in: .whitespacesAndNewlines)
        let cleanCode = code.trimmingCharacters(in: .whitespacesAndNewlines)
        guard consent, let server = httpsOrigin(origin),
              (1...128).contains(cleanName.unicodeScalars.count),
              cleanName.rangeOfCharacter(from: .controlCharacters) == nil,
              (4...64).contains(cleanCode.unicodeScalars.count) else {
            message = "Проверьте адрес HTTPS, имя, код и согласие."
            return nil
        }
        let claim = Claim(pair_code: cleanCode, source_name: cleanName)
        return start("Подключение…", failure: "Привязку подтвердить не удалось. Код мог быть использован. Проверьте привязку у владельца перед повтором.") { [self] ticket in
            let endpoint = server.appendingPathComponent("agent/pair/claim")
            var probe = URLRequest(url: endpoint)
            probe.httpMethod = "HEAD"
            let support: Reply
            do {
                support = try await transport.send(probe)
            } catch {
                if ticket == generation { message = "Не удалось проверить версию сервера. Код не отправлен." }
                return
            }
            guard ticket == generation else { return }
            guard support.status == 204, support.statusOnlyHeader == "1" else {
                message = "Обновите сервер XASS для привязки агента статуса. Код не отправлен."
                return
            }
            try Task.checkCancellation()
            let request = try post(endpoint, body: claim)
            let reply = try await transport.send(request)
            guard ticket == generation else { return }
            guard (200..<300).contains(reply.status) else {
                message = "Сервер отклонил привязку (HTTP \(reply.status))."
                return
            }
            let data = try JSONDecoder().decode(ClaimReply.self, from: reply.body)
            guard data.status_only == true else {
                message = "Сервер не подтвердил ограничение ключа. Попросите владельца отозвать эту привязку перед повтором."
                return
            }
            let validKey = CharacterSet(charactersIn: "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-")
            guard data.ok, data.source_type == "CUSTOM", !data.source_name.isEmpty,
                  data.source_name.unicodeScalars.count <= 128,
                  data.source_name.rangeOfCharacter(from: .controlCharacters) == nil,
                  data.agent_api_key.hasPrefix("ag_"), (4...256).contains(data.agent_api_key.count),
                  data.agent_api_key.unicodeScalars.allSatisfy(validKey.contains)
            else { throw URLError(.cannotParseResponse) }
            connection = Connection(origin: server, name: data.source_name, key: data.agent_api_key)
            name = data.source_name
            message = "Подключено. Статус отправляется кнопкой."
        }
    }

    @discardableResult
    func sendStatus() -> Task<Void, Never>? {
        guard !busy, let connection else { return nil }
        let heartbeat = Heartbeat(source_name: connection.name, metrics: sample(shareBattery, shareThermal))
        return start("Отправка статуса…") { [self] ticket in
            let request = try post(connection.origin.appendingPathComponent("agent/heartbeat"),
                                   body: heartbeat, key: connection.key)
            let reply = try await transport.send(request)
            guard ticket == generation else { return }
            if [401, 403, 410].contains(reply.status) {
                disconnect()
                message = "Доступ прекращён. Для подключения нужен новый код владельца."
                return
            }
            guard (200..<300).contains(reply.status) else {
                message = "Сервер отклонил статус (HTTP \(reply.status))."
                return
            }
            let ack = try JSONDecoder().decode(Acknowledgement.self, from: reply.body)
            guard ack.ok, ack.source_name == connection.name else { throw URLError(.cannotParseResponse) }
            message = "Статус принят в \(Date().formatted(date: .omitted, time: .standard))."
        }
    }

    private func start(_ progress: String, failure: String = "Не удалось подтвердить ответ сервера.", action: @escaping @MainActor (UUID) async throws -> Void) -> Task<Void, Never> {
        let ticket = UUID()
        generation = ticket
        busy = true
        message = progress
        let task = Task { @MainActor in
            do {
                try Task.checkCancellation()
                try await action(ticket)
            } catch {
                if generation == ticket { message = failure }
            }
            if generation == ticket {
                busy = false
                operation = nil
            }
        }
        operation = task
        return task
    }

    func disconnect() {
        generation = UUID()
        operation?.cancel()
        operation = nil
        connection = nil
        name = nil
        shareBattery = false
        shareThermal = false
        busy = false
        message = "Отключено. Ключ забыт на этом Mac."
    }
}