import CryptoKit
import Foundation
import Security
import WebKit

final class NativeLLM: NSObject, WKScriptMessageHandler, URLSessionDataDelegate {
    private static let limit = 2_000_000
    private static let reserved: Set<String> = ["host", "cookie", "connection", "content-length", "transfer-encoding",
                                                "origin", "referer"]
    weak var page: WKWebView?
    var originScheme = "https"
    var originHost = "trading.hyeroomy.com"
    private let vaultWorker = DispatchQueue(label: "trade.mobile.vault")
    private var requests: [Int: Transfer] = [:]
    private lazy var session: URLSession = {
        let configuration = URLSessionConfiguration.ephemeral
        configuration.httpShouldSetCookies = false
        configuration.httpCookieStorage = nil
        configuration.urlCredentialStorage = nil
        configuration.urlCache = nil
        return URLSession(configuration: configuration, delegate: self, delegateQueue: .main)
    }()

    private final class Transfer {
        let id: String
        let task: URLSessionDataTask
        var deadline: DispatchWorkItem?
        var status = 502
        var type = ""
        var size = 0
        init(_ id: String, _ task: URLSessionDataTask) { self.id = id; self.task = task }
    }

    private struct Unavailable: Error {}

    func userContentController(_ controller: WKUserContentController, didReceive message: WKScriptMessage) {
        let origin = message.frameInfo.securityOrigin
        guard message.frameInfo.isMainFrame, origin.protocol == originScheme, origin.host == originHost,
              origin.port == 0 || originScheme == "https" && origin.port == 443, let raw = message.body as? String,
              raw.utf8.count <= Self.limit + 100_000, let bytes = raw.data(using: .utf8),
              let input = (try? JSONSerialization.jsonObject(with: bytes)) as? [String: Any],
              let id = input["id"] as? String, UUID(uuidString: id) != nil else { return }
        switch input["operation"] as? String {
        case "vault": vaultWorker.async { self.vault(input, id: id) }
        case "request": start(input, id: id)
        case "cancel": requests.values.first(where: { $0.id == id })?.task.cancel()
        default: send(id, ["error": "Unknown device request"])
        }
    }

    private func send(_ id: String, _ fields: [String: Any]) {
        var value = fields
        value["id"] = id
        guard let json = try? JSONSerialization.data(withJSONObject: value),
              let text = String(data: json, encoding: .utf8) else { return }
        DispatchQueue.main.async { [weak self] in
            guard let self, let page = self.page, page.url?.scheme == self.originScheme, page.url?.host == self.originHost,
                  page.url?.port == nil || self.originScheme == "https" && page.url?.port == 443 else { return }
            page.callAsyncJavaScript("window.__tradeNativeLLM?.(message)", arguments: ["message": text],
                                     in: nil, in: .page, completionHandler: nil)
        }
    }

    private func vaultKey() throws -> SymmetricKey {
        let query: [String: Any] = [kSecClass as String: kSecClassGenericPassword,
                                    kSecAttrService as String: "com.tradedashboard.mobile.llm",
                                    kSecAttrAccount as String: "vault"]
        var match: CFTypeRef?
        let status = SecItemCopyMatching(query.merging([kSecReturnData as String: true]) { _, new in new } as CFDictionary, &match)
        if status == errSecSuccess, let data = match as? Data { return SymmetricKey(data: data) }
        guard status == errSecItemNotFound else { throw Unavailable() }
        let key = SymmetricKey(size: .bits256)
        let fields: [String: Any] = [kSecValueData as String: key.withUnsafeBytes { Data($0) },
                                     kSecAttrAccessible as String: kSecAttrAccessibleWhenUnlockedThisDeviceOnly]
        guard SecItemAdd(query.merging(fields) { _, new in new } as CFDictionary, nil) == errSecSuccess else { throw Unavailable() }
        return key
    }

    private func vault(_ input: [String: Any], id: String) {
        do {
            guard let owner = input["owner"] as? String, owner == "aurora-admin" ||
                owner.range(of: "^[a-f0-9]{32}$", options: .regularExpression) != nil else { throw Unavailable() }
            let manager = FileManager.default
            var folder = try manager.url(for: .applicationSupportDirectory, in: .userDomainMask,
                                         appropriateFor: nil, create: true).appendingPathComponent("AIProfiles", isDirectory: true)
            try manager.createDirectory(at: folder, withIntermediateDirectories: true)
            var values = URLResourceValues()
            values.isExcludedFromBackup = true
            try folder.setResourceValues(values)
            let file = folder.appendingPathComponent("\(owner).sealed")
            let aad = Data(owner.utf8)
            if let payload = input["payload"] as? String {
                let plaintext = Data(payload.utf8)
                guard plaintext.count <= Self.limit,
                      let bytes = try AES.GCM.seal(plaintext, using: vaultKey(), authenticating: aad).combined else { throw Unavailable() }
                try bytes.write(to: file, options: [.atomic, .completeFileProtection])
                send(id, ["done": true])
            } else if manager.fileExists(atPath: file.path) {
                let box = try AES.GCM.SealedBox(combined: Data(contentsOf: file))
                let plaintext = try AES.GCM.open(box, using: vaultKey(), authenticating: aad)
                guard let payload = String(data: plaintext, encoding: .utf8) else { throw Unavailable() }
                send(id, ["done": true, "vault": payload])
            } else {
                send(id, ["done": true])
            }
        } catch {
            send(id, ["error": "Keychain is unavailable"])
        }
    }

    private func start(_ input: [String: Any], id: String) {
        guard requests.count < 16, !requests.values.contains(where: { $0.id == id }),
              let text = input["url"] as? String, let url = URL(string: text), let host = url.host,
              url.user == nil, url.password == nil, url.fragment == nil,
              url.scheme == "https" || url.scheme == "http" && ["localhost", "127.0.0.1", "::1", "[::1]"].contains(host),
              let method = input["method"] as? String, ["GET", "POST"].contains(method),
              let headers = input["headers"] as? [String: String] else {
            send(id, ["error": "Invalid device request"]); return
        }
        let seconds = Double(max(2_000, min(90_000, input["timeout"] as? Int ?? 30_000))) / 1000
        var request = URLRequest(url: url, cachePolicy: .reloadIgnoringLocalCacheData, timeoutInterval: seconds)
        request.httpMethod = method
        for (name, value) in headers {
            let lower = name.lowercased()
            guard !Self.reserved.contains(lower), !lower.hasPrefix("proxy-"),
                  !value.contains("\r"), !value.contains("\n") else {
                send(id, ["error": "Invalid device request header"]); return
            }
            request.setValue(value, forHTTPHeaderField: name)
        }
        if let body = input["body"] as? String {
            let bytes = Data(body.utf8)
            guard bytes.count <= Self.limit else { send(id, ["error": "Request too large"]); return }
            request.httpBody = bytes
        }
        let task = session.dataTask(with: request)
        let transfer = Transfer(id, task)
        let deadline = DispatchWorkItem { [weak self] in self?.finish(task, error: "timeout"); task.cancel() }
        transfer.deadline = deadline
        requests[task.taskIdentifier] = transfer
        DispatchQueue.main.asyncAfter(deadline: .now() + seconds, execute: deadline)
        task.resume()
    }

    func urlSession(_ session: URLSession, task: URLSessionTask, willPerformHTTPRedirection response: HTTPURLResponse,
                    newRequest request: URLRequest, completionHandler: @escaping (URLRequest?) -> Void) {
        completionHandler(nil)
    }

    func urlSession(_ session: URLSession, dataTask: URLSessionDataTask, didReceive response: URLResponse,
                    completionHandler: @escaping (URLSession.ResponseDisposition) -> Void) {
        guard let transfer = requests[dataTask.taskIdentifier], let http = response as? HTTPURLResponse else {
            completionHandler(.cancel); return
        }
        transfer.status = http.statusCode
        transfer.type = http.mimeType ?? ""
        if (200..<300).contains(http.statusCode) { completionHandler(.allow) }
        else { finish(dataTask); completionHandler(.cancel) }
    }

    func urlSession(_ session: URLSession, dataTask: URLSessionDataTask, didReceive data: Data) {
        guard let transfer = requests[dataTask.taskIdentifier] else { return }
        transfer.size += data.count
        if transfer.size > Self.limit { finish(dataTask, error: "network"); dataTask.cancel(); return }
        send(transfer.id, ["status": transfer.status, "type": transfer.type, "bytes": data.base64EncodedString()])
    }

    func urlSession(_ session: URLSession, task: URLSessionTask, didCompleteWithError error: Error?) {
        let failure = error as? URLError
        finish(task, error: error == nil ? nil : failure?.code == .timedOut ? "timeout" : "network")
    }

    private func finish(_ task: URLSessionTask, error: String? = nil) {
        guard let transfer = requests.removeValue(forKey: task.taskIdentifier) else { return }
        transfer.deadline?.cancel()
        if let error { send(transfer.id, ["error": error]) }
        else { send(transfer.id, ["status": transfer.status, "type": transfer.type, "done": true]) }
    }
}
