import Foundation

struct Reply {
    let status: Int
    let body: Data
    var statusOnlyHeader: String? = nil
}

protocol Transport {
    func send(_ request: URLRequest) async throws -> Reply
}

private final class NoRedirects: NSObject, URLSessionTaskDelegate {
    func urlSession(
        _ session: URLSession, task: URLSessionTask,
        willPerformHTTPRedirection response: HTTPURLResponse, newRequest request: URLRequest,
        completionHandler: @escaping (URLRequest?) -> Void
    ) {
        completionHandler(nil)
    }
}

struct HTTPSClient: Transport {
    func send(_ request: URLRequest) async throws -> Reply {
        try Task.checkCancellation()
        let config = URLSessionConfiguration.ephemeral
        config.httpShouldSetCookies = false
        config.httpCookieStorage = nil
        config.urlCache = nil
        config.urlCredentialStorage = nil
        config.timeoutIntervalForResource = 20
        let session = URLSession(configuration: config, delegate: NoRedirects(), delegateQueue: nil)
        defer { session.invalidateAndCancel() }
        let (bytes, response) = try await session.bytes(for: request)
        guard let http = response as? HTTPURLResponse else { throw URLError(.badServerResponse) }
        if request.httpMethod == "HEAD" {
            return Reply(status: http.statusCode, body: Data(),
                         statusOnlyHeader: http.value(forHTTPHeaderField: "X-XASS-Status-Only"))
        }
        guard (200..<300).contains(http.statusCode) else {
            return Reply(status: http.statusCode, body: Data())
        }
        let limit = 64 * 1024
        guard response.expectedContentLength <= Int64(limit) else { throw URLError(.dataLengthExceedsMaximum) }
        var body = Data()
        for try await byte in bytes {
            guard body.count < limit else { throw URLError(.dataLengthExceedsMaximum) }
            body.append(byte)
        }
        return Reply(status: http.statusCode, body: body)
    }
}

func httpsOrigin(_ input: String) -> URL? {
    let value = input.trimmingCharacters(in: .whitespacesAndNewlines)
    guard !value.contains("\\"), !value.contains("%"),
          value.rangeOfCharacter(from: .whitespacesAndNewlines) == nil,
          value.rangeOfCharacter(from: .controlCharacters) == nil,
          let parts = URLComponents(string: value), parts.scheme?.lowercased() == "https",
          let host = parts.host, !host.isEmpty, parts.user == nil, parts.password == nil,
          parts.path == "" || parts.path == "/", parts.query == nil, parts.fragment == nil,
          parts.port.map({ (1...65535).contains($0) }) ?? true else { return nil }
    return parts.url
}