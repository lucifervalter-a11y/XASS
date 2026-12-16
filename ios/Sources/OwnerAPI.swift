import Foundation

struct OwnerAPIError: LocalizedError {
    let status: Int
    let message: String
    let detail: [String: Any]?
    init(status: Int, message: String, detail: [String: Any]? = nil) { self.status = status; self.message = message; self.detail = detail }
    var errorDescription: String? { message }
    static let signedOut = OwnerAPIError(status: 401, message: "Войдите на свой сервер заново. Сохранённая музыка остаётся на iPhone.")
    static let invalidResponse = OwnerAPIError(status: 0, message: "Сервер вернул неподдерживаемый ответ. Проверьте адрес и версию XASS.")
}

protocol OwnerService: AnyObject {
    var origin: ServerOrigin { get }
    @MainActor func request(_ path: String, method: String, body: [String: Any]?) async throws -> [String: Any]
    @MainActor func artwork(trackID: Int) async throws -> Data?
    @MainActor func binary(_ path: String) async throws -> Data
    @MainActor func upload(_ path: String, data: Data, headers: [String: String]) async throws -> [String: Any]
}
extension OwnerService {
    @MainActor func artwork(trackID: Int) async throws -> Data? { nil }
    @MainActor func binary(_ path: String) async throws -> Data { throw OwnerAPIError.invalidResponse }
    @MainActor func upload(_ path: String, data: Data, headers: [String: String]) async throws -> [String: Any] { throw OwnerAPIError.invalidResponse }
}

/// Native API transport. An HttpOnly owner cookie never passes through JavaScript;
/// requests, redirects and response sizes are bounded independently of the UI.
final class OwnerAPI: NSObject, OwnerService, URLSessionDataDelegate, @unchecked Sendable {
    let origin: ServerOrigin
    static let maxResponseBytes = 4 * 1024 * 1024
    static let maxAssetBytes = 16 * 1024 * 1024
    private let configuration: URLSessionConfiguration
    private let savedSession: () -> SavedSession?
    private let saveSession: (SavedSession) -> Void
    private enum Completion {
        case json(CheckedContinuation<[String: Any], Error>)
        case artwork(CheckedContinuation<Data?, Error>)
        case binary(CheckedContinuation<Data, Error>)
        var limit: Int { switch self { case .json: return OwnerAPI.maxResponseBytes; case .artwork: return 1024 * 1024; case .binary: return OwnerAPI.maxAssetBytes } }
        func fail(_ error: Error) { switch self { case .json(let done): done.resume(throwing: error); case .artwork(let done): done.resume(throwing: error); case .binary(let done): done.resume(throwing: error) } }
    }
    private struct Transfer {
        var data = Data()
        var response: HTTPURLResponse?
        let completion: Completion
        var path = ""
        var method = "GET"
        let startedAt = ProcessInfo.processInfo.systemUptime
    }
    // URLSession delegates run on .main, like the @MainActor request entrypoint.
    private var transfers: [Int: Transfer] = [:]
    private lazy var session: URLSession = URLSession(configuration: configuration, delegate: self, delegateQueue: .main)

    init(origin: ServerOrigin, configuration: URLSessionConfiguration = .ephemeral,
         savedSession: (() -> SavedSession?)? = nil, saveSession: ((SavedSession) -> Void)? = nil) {
        self.origin = origin; self.configuration = configuration
        self.savedSession = savedSession ?? {
            guard let data = SecureStore.load("session-" + origin.namespace) else { return nil }
            return try? JSONDecoder().decode(SavedSession.self, from: data)
        }
        self.saveSession = saveSession ?? { saved in
            if let data = try? JSONEncoder().encode(saved) { try? SecureStore.save(data, name: "session-" + origin.namespace) }
        }
        configuration.httpCookieStorage = nil; configuration.httpShouldSetCookies = false
        configuration.urlCache = nil; configuration.requestCachePolicy = .reloadIgnoringLocalCacheData
        configuration.timeoutIntervalForRequest = 12; configuration.timeoutIntervalForResource = 35
        super.init()
    }

    @MainActor func request(_ path: String, method: String = "GET", body: [String: Any]? = nil) async throws -> [String: Any] {
        let nativePaths = ["/api/native/enrollment/options", "/api/native/enrollment/verify", "/api/native/actions/options", "/api/native/actions/verify"]
        let enrollment = path == "/api/native/enrollment/options" || path == "/api/native/enrollment/verify"
        guard Self.allowsJSONPath(path),
              ["GET", "POST", "PUT", "PATCH", "DELETE"].contains(method), !nativePaths.contains(path) || method == "POST" else { throw OwnerAPIError.invalidResponse }
        let saved = savedSession()
        let validSession = saved.map { $0.expires > Date() && !$0.value.isEmpty && $0.value.utf8.count < 8192 && !$0.value.contains("\r") && !$0.value.contains("\n") && !$0.value.contains(";") } ?? false
        guard validSession || enrollment else { throw OwnerAPIError.signedOut }
        var parts = URLComponents(url: origin.url.appendingPathComponent("proxy.php"), resolvingAgainstBaseURL: false)!
        parts.queryItems = [.init(name: "_p", value: path)]
        var request = URLRequest(url: parts.url!)
        // Catalog lookup has a bounded 18-second server budget. It must not be
        // cut off by the shorter control-request deadline while finding artwork.
        request.timeoutInterval = Self.jsonRequestTimeout(path: path, method: method)
        request.cachePolicy = .reloadIgnoringLocalCacheData
        request.httpMethod = method
        request.setValue("application/json", forHTTPHeaderField: "Accept")
        request.setValue("no-store", forHTTPHeaderField: "Cache-Control")
        request.setValue(origin.url.absoluteString, forHTTPHeaderField: "Origin")
        if validSession, let saved = saved { request.setValue("xass_pwa=" + saved.value, forHTTPHeaderField: "Cookie") }
        if let body = body {
            request.setValue("application/json", forHTTPHeaderField: "Content-Type")
            var outgoing = body
            if ["/api/mini/models/chat", "/api/mini/site/projects/publish"].contains(path), method == "POST" {
                guard let proof = outgoing.removeValue(forKey: "action_proof") as? String,
                      proof.hasPrefix("xna_"), proof.utf8.count <= 256,
                      proof.range(of: #"\Axna_[a-zA-Z0-9_-]+\z"#, options: .regularExpression) != nil
                else { throw OwnerAPIError.invalidResponse }
                request.setValue(proof, forHTTPHeaderField: "X-XASS-Action-Proof")
            }
            request.httpBody = try JSONSerialization.data(withJSONObject: outgoing)
        }
        try Task.checkCancellation()
        let value: [String: Any] = try await withCheckedThrowingContinuation { completion in
            let task = session.dataTask(with: request)
            transfers[task.taskIdentifier] = Transfer(completion: .json(completion), path: path, method: method)
            task.resume()
        }
        // Mutations must return their receipt even when the calling view was
        // cancelled, so callers can undo a handoff by its server-issued ID.
        if method == "GET" { try Task.checkCancellation() }
        return value
    }
    static func jsonRequestTimeout(path: String, method: String) -> TimeInterval {
        if path == "/api/mini/models/chat" && method == "POST" { return 95 }
        let pattern = method == "POST" ? #"\A/api/mini/music/tracks/[1-9][0-9]*/enrichment(?:/confirm)?\z"# :
            method == "GET" ? #"\A/api/mini/music/tracks/[1-9][0-9]*/(?:timed-)?lyrics\z"# : #"(?!)"#
        return path.range(of: pattern, options: .regularExpression) != nil ? 25 : 12
    }
    @MainActor func artwork(trackID: Int) async throws -> Data? {
        try Task.checkCancellation()
        guard trackID > 0, let saved = savedSession(), saved.expires > Date(), !saved.value.isEmpty,
              saved.value.count < 8192, !saved.value.contains("\r"), !saved.value.contains("\n"), !saved.value.contains(";") else { throw OwnerAPIError.signedOut }
        var parts = URLComponents(url: origin.url.appendingPathComponent("proxy.php"), resolvingAgainstBaseURL: false)!
        parts.queryItems = [.init(name: "_binary", value: "1"), .init(name: "_p", value: "/api/mini/music/tracks/\(trackID)/artwork")]
        var request = URLRequest(url: parts.url!)
        request.cachePolicy = .reloadIgnoringLocalCacheData
        request.setValue("image/jpeg", forHTTPHeaderField: "Accept")
        request.setValue("xass_pwa=" + saved.value, forHTTPHeaderField: "Cookie")
        request.setValue(origin.url.absoluteString, forHTTPHeaderField: "Origin")
        let value: Data? = try await withCheckedThrowingContinuation { done in
            let task = session.dataTask(with: request); transfers[task.taskIdentifier] = Transfer(completion: .artwork(done)); task.resume()
        }
        try Task.checkCancellation()
        return value
    }

    static func allowsBinaryPath(_ path: String) -> Bool {
        guard !path.contains("\\"), !path.contains(".."),
              !path.unicodeScalars.contains(where: { CharacterSet.controlCharacters.contains($0) }),
              let decoded = path.removingPercentEncoding, !decoded.contains(".."), !decoded.contains("\\"),
              !decoded.unicodeScalars.contains(where: { CharacterSet.controlCharacters.contains($0) }) else { return false }
        let allowed = #"^/api/mini/(media/[1-9][0-9]*|agents/[^/?#]+/assets/[A-Za-z0-9_-]+)$"#
        return path.range(of: allowed, options: .regularExpression) != nil && decoded.range(of: allowed, options: .regularExpression) != nil
    }

    @MainActor func binary(_ path: String) async throws -> Data {
        guard Self.allowsBinaryPath(path) else { throw OwnerAPIError.invalidResponse }
        guard let saved = savedSession(), saved.expires > Date(), !saved.value.isEmpty,
              saved.value.utf8.count < 8192, !saved.value.contains("\r"), !saved.value.contains("\n"), !saved.value.contains(";") else { throw OwnerAPIError.signedOut }
        var parts = URLComponents(url: origin.url.appendingPathComponent("proxy.php"), resolvingAgainstBaseURL: false)!
        parts.queryItems = [.init(name: "_binary", value: "1"), .init(name: "_p", value: path)]
        var request = URLRequest(url: parts.url!)
        request.cachePolicy = .reloadIgnoringLocalCacheData
        request.setValue("application/octet-stream", forHTTPHeaderField: "Accept")
        request.setValue("xass_pwa=" + saved.value, forHTTPHeaderField: "Cookie")
        request.setValue(origin.url.absoluteString, forHTTPHeaderField: "Origin")
        try Task.checkCancellation()
        let value: Data = try await withCheckedThrowingContinuation { done in
            let task = session.dataTask(with: request)
            transfers[task.taskIdentifier] = Transfer(completion: .binary(done)); task.resume()
        }
        try Task.checkCancellation()
        return value
    }

    static func allowsUploadPath(_ path: String) -> Bool {
        if isArtworkUploadPath(path) || isProjectCoverPath(path) { return true }
        guard let parts = URLComponents(string: path), parts.scheme == nil, parts.host == nil, parts.fragment == nil,
              !parts.path.contains(".."), !parts.path.contains("\\"),
              !parts.path.unicodeScalars.contains(where: { CharacterSet.controlCharacters.contains($0) }),
              parts.path.range(of: #"^/api/mini/agents/[^/?#]+/files/upload$"#, options: .regularExpression) != nil,
              let items = parts.queryItems, items.count == 3, Set(items.map(\.name)) == Set(["root", "path", "filename"]),
              items.allSatisfy({ item in
                  guard let value = item.value else { return false }
                  return value.utf8.count <= 2048 && !value.contains("\\") && !value.contains("..") &&
                      !value.unicodeScalars.contains(where: { CharacterSet.controlCharacters.contains($0) })
              }),
              let root = items.first(where: { $0.name == "root" })?.value,
              ["desktop", "downloads", "documents", "xass_files"].contains(root),
              let filename = items.first(where: { $0.name == "filename" })?.value,
              !filename.isEmpty, !filename.contains("/") else { return false }
        return true
    }

    static func isProjectCoverPath(_ path: String) -> Bool {
        path.range(of: #"\A/api/mini/site/projects/[a-z0-9_-]{1,100}/cover\z"#, options: .regularExpression) != nil
    }

    static func isArtworkUploadPath(_ path: String) -> Bool {
        guard let parts = URLComponents(string: path), parts.scheme == nil, parts.host == nil,
              parts.query == nil, parts.fragment == nil,
              !parts.path.contains(".."), !parts.path.contains("\\"),
              parts.percentEncodedPath == parts.path,
              !parts.path.unicodeScalars.contains(where: { CharacterSet.controlCharacters.contains($0) }),
              let decoded = parts.path.removingPercentEncoding, decoded == parts.path else { return false }
        return parts.path.range(of: #"^/api/mini/music/tracks/[1-9][0-9]*/artwork$"#,
                                options: .regularExpression) != nil
    }

    @MainActor func upload(_ path: String, data: Data, headers: [String: String]) async throws -> [String: Any] {
        let artworkUpload = Self.isArtworkUploadPath(path)
        let projectCover = Self.isProjectCoverPath(path)
        let maximum = (artworkUpload || projectCover) ? 8 * 1024 * 1024 : Self.maxAssetBytes
        guard Self.allowsUploadPath(path), !data.isEmpty, data.count <= maximum else { throw OwnerAPIError.invalidResponse }
        let allowedHeaders: Set<String> = ["content-type", "x-xass-cipher", "x-xass-inner-type", "x-xass-action-proof"]
        guard Set(headers.keys.map { $0.lowercased() }).count == headers.count,
              headers.allSatisfy({ key, value in allowedHeaders.contains(key.lowercased()) && !value.isEmpty && value.utf8.count <= 200 && value.unicodeScalars.allSatisfy { (32...126).contains(Int($0.value)) } }) else { throw OwnerAPIError.invalidResponse }
        let contentType = headers.first { $0.key.lowercased() == "content-type" }?.value.lowercased()
        guard !projectCover || (headers.count == 1 && contentType == "image/jpeg") else {
            throw OwnerAPIError.invalidResponse
        }
        guard !artworkUpload || (headers.count == 1 && ["image/jpeg", "image/png"].contains(contentType ?? "")) else {
            throw OwnerAPIError.invalidResponse
        }
        guard let saved = savedSession(), saved.expires > Date(), !saved.value.isEmpty,
              saved.value.utf8.count < 8192, !saved.value.contains("\r"), !saved.value.contains("\n"), !saved.value.contains(";") else { throw OwnerAPIError.signedOut }
        var parts = URLComponents(url: origin.url.appendingPathComponent("proxy.php"), resolvingAgainstBaseURL: false)!
        parts.queryItems = [.init(name: "_p", value: path)]
        var request = URLRequest(url: parts.url!)
        request.httpMethod = artworkUpload ? "PUT" : "POST"; request.httpBody = data
        request.cachePolicy = .reloadIgnoringLocalCacheData
        request.setValue("application/json", forHTTPHeaderField: "Accept")
        request.setValue(contentType ?? "application/octet-stream", forHTTPHeaderField: "Content-Type")
        for (key, value) in headers { request.setValue(value, forHTTPHeaderField: key) }
        request.setValue("xass_pwa=" + saved.value, forHTTPHeaderField: "Cookie")
        request.setValue(origin.url.absoluteString, forHTTPHeaderField: "Origin")
        try Task.checkCancellation()
        return try await withCheckedThrowingContinuation { done in
            let task = session.dataTask(with: request)
            transfers[task.taskIdentifier] = Transfer(completion: .json(done), path: path,
                                                       method: artworkUpload ? "PUT" : "POST"); task.resume()
        }
    }

    static func allowsJSONPath(_ path: String) -> Bool {
        let route = String(path.split(separator: "?", maxSplits: 1, omittingEmptySubsequences: false).first ?? "")
        let native = ["/api/native/enrollment/options", "/api/native/enrollment/verify", "/api/native/actions/options", "/api/native/actions/verify"]
        guard let decoded = route.removingPercentEncoding,
              route.hasPrefix("/api/mini/") || native.contains(route),
              !native.contains(route) || route == path,
              !decoded.contains(".."), !decoded.contains("\\"), !decoded.contains("?"), !decoded.contains("#"),
              !path.contains("#"), !path.contains("\\"),
              !path.unicodeScalars.contains(where: { CharacterSet.controlCharacters.contains($0) }),
              !decoded.unicodeScalars.contains(where: { CharacterSet.controlCharacters.contains($0) }) else { return false }
        return true
    }

    private static func unsupported(_ path: String, status: Int, html: Bool = false) -> OwnerAPIError {
        let route = String(path.split(separator: "?", maxSplits: 1).first ?? "")
        let label: String
        switch route {
        case "/api/mini/music/session": label = "Состояние плеера"
        case "/api/mini/music/players": label = "Список устройств"
        case "/api/mini/music/library": label = "Библиотека музыки"
        case "/api/mini/bootstrap": label = "Сводка сервера"
        default:
            if route.hasPrefix("/api/mini/music/transfers") { label = "Переключение устройства" }
            else if route.hasPrefix("/api/mini/music/session/") { label = "Управление плеером" }
            else if route.hasSuffix("/ticket") { label = "Доступ к аудиофайлу" }
            else { label = "Запрос XASS" }
        }
        let reason = html ? "сервер вернул веб-страницу вместо данных. Проверьте маршрутизацию proxy.php." : "не удалось разобрать ответ сервера. Повторите запрос; при повторной ошибке проверьте версию сервера."
        // Never include response bodies, query strings, source names or secrets.
        return OwnerAPIError(status: 0, message: "\(label): \(reason)", detail: ["code": "unsupported_response", "http_status": status])
    }

    static func decode(_ data: Data, status: Int, path: String = "") throws -> [String: Any] {
        guard data.count <= maxResponseBytes else { throw OwnerAPIError.invalidResponse }
        var code = status
        var payload = data
        var object = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any]
        if let envelope = object, envelope["_s"] != nil || envelope["_b"] != nil {
            guard let innerStatus = envelope["_s"] as? Int, let text = envelope["_b"] as? String,
                  let inner = text.data(using: .utf8), inner.count <= maxResponseBytes else { throw OwnerAPIError.invalidResponse }
            if (200..<300).contains(status) { code = innerStatus }
            payload = inner
            object = (try? JSONSerialization.jsonObject(with: inner)) as? [String: Any]
        }
        guard (200..<300).contains(code) else {
            if code == 401 { throw OwnerAPIError.signedOut }
            let detailObject = object?["detail"] as? [String: Any]
            let detail = ((object?["detail"] as? String) ?? (detailObject?["message"] as? String)).map { String($0.prefix(500)) }
            throw OwnerAPIError(status: code, message: detail ?? (code >= 500 ? "Сервер временно недоступен. Повторите позже." : "Сервер не разрешил действие. Обновите данные и повторите."), detail: object?["detail"] as? [String: Any])
        }
        guard let object = object, object["ok"] as? Bool == true || legacyTransferFailure(object, path: path) else {
            let sample = String(data: payload.prefix(200), encoding: .utf8)?.trimmingCharacters(in: .whitespacesAndNewlines).lowercased() ?? ""
            throw unsupported(path, status: code, html: sample.hasPrefix("<!doctype html") || sample.hasPrefix("<html"))
        }
        return object
    }

    /// Servers through 0.19 used `ok:false` for a readable, failed transfer.
    /// Keep the receipt so NativeStore can display its reason and release the
    /// operation; this is NOT a blanket acceptance of failed or malformed JSON.
    private static func legacyTransferFailure(_ object: [String: Any], path: String) -> Bool {
        let route = String(path.split(separator: "?", maxSplits: 1).first ?? "")
        guard route.range(of: #"\A/api/mini/music/transfers(?:/[a-f0-9]{32}(?:/cancel)?)?\z"#, options: .regularExpression) != nil,
              object["ok"] as? Bool == false, object["status"] as? String == "failed",
              let id = object["transfer_id"] as? String,
              id.range(of: #"\A[a-f0-9]{32}\z"#, options: .regularExpression) != nil,
              let detail = object["detail"] as? String, !detail.isEmpty, detail.utf8.count <= 4096,
              object["session"] is [String: Any] else { return false }
        if route != "/api/mini/music/transfers" {
            return route == "/api/mini/music/transfers/" + id || route == "/api/mini/music/transfers/" + id + "/cancel"
        }
        return true
    }

    static func diagnosticOperation(_ path: String) -> NativeDiagnosticOperation {
        let route = String(path.split(separator: "?", maxSplits: 1).first ?? "")
        if route.hasPrefix("/api/mini/music/transfers") { return .musicTransfer }
        if route.hasPrefix("/api/mini/music/session/") || route == "/api/mini/music/control" { return .musicControl }
        if route == "/api/mini/music/session" { return .musicSession }
        if route == "/api/mini/music/players" { return .musicPlayers }
        if route == "/api/mini/music/library" { return .musicLibrary }
        if route.hasPrefix("/api/mini/music/tracks/") && route.hasSuffix("/ticket") { return .musicTicket }
        if route.hasSuffix("/lyrics") || route.hasSuffix("/timed-lyrics") { return .musicLyrics }
        if route.contains("/enrichment") { return .musicEnrichment }
        if route.hasSuffix("/files/upload") { return .upload }
        if route.hasPrefix("/api/native/") { return .authentication }
        if route == "/api/mini/bootstrap" { return .bootstrap }
        if route.hasPrefix("/api/mini/agents/") { return .agentCommand }
        return .other
    }

    static func diagnosticError(_ error: Error) -> NativeDiagnosticError {
        if error is CancellationError { return .cancelled }
        if let value = error as? URLError {
            if value.code == .cancelled { return .cancelled }
            return value.code == .timedOut ? .timeout : .network
        }
        guard let value = error as? OwnerAPIError else { return .unknown }
        if value.detail?["code"] as? String == "unsupported_response" { return .unsupportedResponse }
        switch value.status {
        case 401: return .unauthorized
        case 403, 428: return .forbidden
        case 408: return .timeout
        case 409: return .conflict
        case 0: return .invalidJSON
        default: return .http
        }
    }

    private func record(_ transfer: Transfer, error: Error? = nil, body: [String: Any]? = nil) {
        guard case .json = transfer.completion else { return }
        let operation = Self.diagnosticOperation(transfer.path)
        // Idle five-second session polling must not bury the actual failure.
        if error == nil && transfer.method == "GET" && [.musicSession, .musicPlayers].contains(operation) { return }
        let envelope = (try? JSONSerialization.jsonObject(with: transfer.data)) as? [String: Any]
        let failed = body?["status"] as? String == "failed"
        NativeDiagnostics.shared.record(operation: operation, step: error == nil && !failed ? .completed : .failed,
            httpStatus: transfer.response?.statusCode, envelopeStatus: envelope?["_s"] as? Int,
            error: error.map(Self.diagnosticError) ?? (failed ? .invalidState : .none), byteCount: transfer.data.count,
            elapsedMilliseconds: (ProcessInfo.processInfo.systemUptime - transfer.startedAt) * 1000)
    }

    func urlSession(_ session: URLSession, task: URLSessionTask, willPerformHTTPRedirection response: HTTPURLResponse,
                    newRequest request: URLRequest, completionHandler: @escaping (URLRequest?) -> Void) {
        completionHandler(nil) // Do not forward owner credentials, including to same-origin redirects.
    }
    func urlSession(_ session: URLSession, dataTask: URLSessionDataTask, didReceive response: URLResponse,
                    completionHandler: @escaping (URLSession.ResponseDisposition) -> Void) {
        guard let http = response as? HTTPURLResponse, let url = http.url, origin.contains(url),
              let transfer = transfers[dataTask.taskIdentifier],
              response.expectedContentLength <= Int64(transfer.completion.limit) else {
            completionHandler(.cancel); finish(dataTask.taskIdentifier, error: OwnerAPIError.invalidResponse); return
        }
        transfers[dataTask.taskIdentifier]?.response = http; completionHandler(.allow)
    }
    func urlSession(_ session: URLSession, dataTask: URLSessionDataTask, didReceive data: Data) {
        guard let current = transfers[dataTask.taskIdentifier], current.data.count + data.count <= current.completion.limit else {
            dataTask.cancel(); finish(dataTask.taskIdentifier, error: OwnerAPIError.invalidResponse); return
        }
        transfers[dataTask.taskIdentifier]?.data.append(data)
    }
    func urlSession(_ session: URLSession, task: URLSessionTask, didCompleteWithError error: Error?) { finish(task.taskIdentifier, error: error) }
    private func finish(_ id: Int, error: Error?) {
        guard let transfer = transfers.removeValue(forKey: id) else { return }
        if let error = error { record(transfer, error: error); transfer.completion.fail(error); return }
        guard let status = transfer.response?.statusCode else { record(transfer, error: OwnerAPIError.invalidResponse); transfer.completion.fail(OwnerAPIError.invalidResponse); return }
        if case .binary(let done) = transfer.completion {
            guard status == 200, !transfer.data.isEmpty else {
                done.resume(throwing: status == 401 ? OwnerAPIError.signedOut : OwnerAPIError(status: status, message: "Файл недоступен. Запросите его заново.")); return
            }
            let mime = transfer.response?.mimeType?.lowercased() ?? ""
            guard mime != "application/json", mime != "text/html" else { done.resume(throwing: OwnerAPIError.invalidResponse); return }
            done.resume(returning: transfer.data); return
        }
        if case .artwork(let done) = transfer.completion {
            if status == 404 { done.resume(returning: nil); return }
            guard status == 200, transfer.response?.mimeType == "image/jpeg", transfer.data.count <= 1024 * 1024 else { done.resume(throwing: OwnerAPIError.invalidResponse); return }
            done.resume(returning: transfer.data); return
        }
        do {
            let body = try Self.decode(transfer.data, status: status, path: transfer.path)
            record(transfer, body: body)
            if let response = transfer.response, let url = response.url {
                let headers = response.allHeaderFields.reduce(into: [String: String]()) { values, item in values[String(describing: item.key)] = String(describing: item.value) }
                if let cookie = HTTPCookie.cookies(withResponseHeaderFields: headers, for: url).first(where: {
                    $0.name == "xass_pwa" && $0.isSecure && $0.isHTTPOnly && $0.path == "/" && $0.domain.trimmingCharacters(in: CharacterSet(charactersIn: ".")).lowercased() == origin.host
                }), let expires = cookie.expiresDate, expires > Date() { saveSession(SavedSession(value: cookie.value, expires: expires)) }
            }
            if case .json(let done) = transfer.completion { done.resume(returning: body) }
        }
        catch { record(transfer, error: error); transfer.completion.fail(error) }
    }
    @MainActor func invalidate() {
        session.invalidateAndCancel()
        for id in Array(transfers.keys) { finish(id, error: URLError(.cancelled)) }
    }
    static func pathComponent(_ value: String) -> String {
        value.addingPercentEncoding(withAllowedCharacters: CharacterSet.alphanumerics.union(CharacterSet(charactersIn: "-_~"))) ?? ""
    }
}
