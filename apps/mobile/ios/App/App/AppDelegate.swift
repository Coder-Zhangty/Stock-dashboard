import UIKit
import Capacitor
import CryptoKit
import LocalAuthentication
import Security
import SQLite3

@UIApplicationMain
class AppDelegate: UIResponder, UIApplicationDelegate {

    var window: UIWindow?

    func application(_ application: UIApplication, didRegisterForRemoteNotificationsWithDeviceToken token: Data) {
        NotificationCenter.default.post(name: .capacitorDidRegisterForRemoteNotifications, object: token)
    }

    func application(_ application: UIApplication, didFailToRegisterForRemoteNotificationsWithError error: Error) {
        NotificationCenter.default.post(name: .capacitorDidFailToRegisterForRemoteNotifications, object: error)
    }

    func application(_ application: UIApplication, didFinishLaunchingWithOptions launchOptions: [UIApplication.LaunchOptionsKey: Any]?) -> Bool {
        // Override point for customization after application launch.
        return true
    }

    func applicationWillResignActive(_ application: UIApplication) {
        // Sent when the application is about to move from active to inactive state. This can occur for certain types of temporary interruptions (such as an incoming phone call or SMS message) or when the user quits the application and it begins the transition to the background state.
        // Use this method to pause ongoing tasks, disable timers, and invalidate graphics rendering callbacks. Games should use this method to pause the game.
    }

    func applicationDidEnterBackground(_ application: UIApplication) {
        // Use this method to release shared resources, save user data, invalidate timers, and store enough application state information to restore your application to its current state in case it is terminated later.
        // If your application supports background execution, this method is called instead of applicationWillTerminate: when the user quits.
    }

    func applicationWillEnterForeground(_ application: UIApplication) {
        // Called as part of the transition from the background to the active state; here you can undo many of the changes made on entering the background.
    }

    func applicationDidBecomeActive(_ application: UIApplication) {
        // Restart any tasks that were paused (or not yet started) while the application was inactive. If the application was previously in the background, optionally refresh the user interface.
    }

    func applicationWillTerminate(_ application: UIApplication) {
        // Called when the application is about to terminate. Save data if appropriate. See also applicationDidEnterBackground:.
    }

    func application(_ app: UIApplication, open url: URL, options: [UIApplication.OpenURLOptionsKey: Any] = [:]) -> Bool {
        // Called when the app was launched with a url. Feel free to add additional processing here,
        // but if you want the App API to support tracking app url opens, make sure to keep this call
        return ApplicationDelegateProxy.shared.application(app, open: url, options: options)
    }

    func application(_ application: UIApplication, continue userActivity: NSUserActivity, restorationHandler: @escaping ([UIUserActivityRestoring]?) -> Void) -> Bool {
        // Called when the app was launched with an activity, including Universal Links.
        // Feel free to add additional processing here, but if you want the App API to support
        // tracking app url opens, make sure to keep this call
        return ApplicationDelegateProxy.shared.application(application, continue: userActivity, restorationHandler: restorationHandler)
    }

}

class WorkbenchViewController: CAPBridgeViewController {
    private let llm = NativeLLM()

    override func capacitorDidLoad() {
        bridge?.registerPluginInstance(TradePlatform())
        llm.originScheme = "capacitor"
        llm.originHost = "trade.localhost"
        llm.page = webView
        webView?.configuration.userContentController.add(llm, name: "tradeLLM")
    }
}

@objc(TradePlatform)
class TradePlatform: CAPPlugin, CAPBridgedPlugin {
    let identifier = "TradePlatform"
    let jsName = "TradePlatform"
    let pluginMethods = ["secretGet", "secretSet", "localRead", "localCompareAndSet", "browser", "biometricStatus", "biometricAuthenticate"]
        .map { CAPPluginMethod(name: $0, returnType: CAPPluginReturnPromise) }
    private let worker = DispatchQueue(label: "trade.platform.vault")
    private var db: OpaquePointer?
    private var unlocked = false
    private let biometricPreference = "trade.biometric-lock"
    private let transient = unsafeBitCast(-1, to: sqlite3_destructor_type.self)
    private struct Unavailable: Error {}

    deinit { sqlite3_close(db) }

    private func task(_ call: CAPPluginCall, _ work: @escaping () throws -> Void) {
        worker.async {
            do { try work() }
            catch { call.reject("Native storage operation failed") }
        }
    }

    private func root() throws -> URL {
        var path = try FileManager.default.url(for: .applicationSupportDirectory, in: .userDomainMask,
                                                appropriateFor: nil, create: true).appendingPathComponent("Workbench")
        try FileManager.default.createDirectory(at: path, withIntermediateDirectories: true)
        var flags = URLResourceValues()
        flags.isExcludedFromBackup = true
        try path.setResourceValues(flags)
        return path
    }

    private func statement(_ sql: String) throws -> OpaquePointer {
        if db == nil {
            let path = try root().appendingPathComponent("workspace.sqlite")
            guard sqlite3_open(path.path, &db) == SQLITE_OK else {
                sqlite3_close(db); db = nil; throw Unavailable()
            }
            sqlite3_busy_timeout(db, 4000)
            let setup = "PRAGMA journal_mode=WAL; CREATE TABLE IF NOT EXISTS local_data " +
                "(space TEXT NOT NULL, item TEXT NOT NULL, revision INTEGER NOT NULL, value TEXT NOT NULL, PRIMARY KEY(space,item));"
            guard sqlite3_exec(db, setup, nil, nil, nil) == SQLITE_OK else {
                sqlite3_close(db); db = nil; throw Unavailable()
            }
        }
        var stmt: OpaquePointer?
        guard sqlite3_prepare_v2(db, sql, -1, &stmt, nil) == SQLITE_OK, let stmt else { throw Unavailable() }
        return stmt
    }

    private func address(_ call: CAPPluginCall) throws -> (String, String) {
        guard let space = call.getString("namespace"), ["workspace", "cache", "outbox"].contains(space),
              let key = call.getString("key"), !key.isEmpty, key.count <= 512 else { throw Unavailable() }
        return (space, key)
    }

    @objc func localRead(_ call: CAPPluginCall) {
        task(call) {
            let (space, key) = try self.address(call)
            let stmt = try self.statement("SELECT revision,value FROM local_data WHERE space=? AND item=?")
            defer { sqlite3_finalize(stmt) }
            sqlite3_bind_text(stmt, 1, space, -1, self.transient)
            sqlite3_bind_text(stmt, 2, key, -1, self.transient)
            let step = sqlite3_step(stmt)
            if step == SQLITE_ROW, let text = sqlite3_column_text(stmt, 1) {
                call.resolve(["revision": sqlite3_column_int64(stmt, 0), "value": String(cString: text)])
            } else if step == SQLITE_DONE {
                call.resolve(["revision": 0, "value": NSNull()])
            } else { throw Unavailable() }
        }
    }

    @objc func localCompareAndSet(_ call: CAPPluginCall) {
        task(call) {
            let (space, key) = try self.address(call)
            guard let revision = call.getInt("revision"), revision >= 0,
                  let value = call.getString("value"), value.utf8.count <= 24_000_000 else { throw Unavailable() }
            let sql = revision == 0 ? "INSERT OR IGNORE INTO local_data VALUES(?,?,1,?)"
                : "UPDATE local_data SET value=?3,revision=revision+1 WHERE space=?1 AND item=?2 AND revision=?4"
            let stmt = try self.statement(sql)
            defer { sqlite3_finalize(stmt) }
            sqlite3_bind_text(stmt, 1, space, -1, self.transient)
            sqlite3_bind_text(stmt, 2, key, -1, self.transient)
            sqlite3_bind_text(stmt, 3, value, -1, self.transient)
            if revision != 0 { sqlite3_bind_int64(stmt, 4, Int64(revision)) }
            guard sqlite3_step(stmt) == SQLITE_DONE else { throw Unavailable() }
            call.resolve(["swapped": sqlite3_changes(self.db) == 1])
        }
    }

    private func secretFile(_ call: CAPPluginCall) throws -> (URL, String) {
        guard let key = call.getString("key"), key.range(of: "^[A-Za-z0-9-]{1,120}$", options: .regularExpression) != nil
        else { throw Unavailable() }
        return (try root().appendingPathComponent("\(key).sealed"), key)
    }

    private func wrappingKey() throws -> SymmetricKey {
        let query: [String: Any] = [kSecClass as String: kSecClassGenericPassword,
                                    kSecAttrService as String: "com.tradedashboard.mobile.vault",
                                    kSecAttrAccount as String: "wrap"]
        var result: CFTypeRef?
        let status = SecItemCopyMatching(query.merging([kSecReturnData as String: true]) { _, new in new } as CFDictionary, &result)
        if status == errSecSuccess, let bytes = result as? Data { return SymmetricKey(data: bytes) }
        guard status == errSecItemNotFound else { throw Unavailable() }
        let key = SymmetricKey(size: .bits256)
        let fields: [String: Any] = [kSecValueData as String: key.withUnsafeBytes { Data($0) },
                                     kSecAttrAccessible as String: kSecAttrAccessibleAfterFirstUnlockThisDeviceOnly]
        guard SecItemAdd(query.merging(fields) { _, new in new } as CFDictionary, nil) == errSecSuccess else { throw Unavailable() }
        return key
    }

    @objc func secretGet(_ call: CAPPluginCall) {
        task(call) {
            let (file, name) = try self.secretFile(call)
            if name == "session-refresh", UserDefaults.standard.bool(forKey: self.biometricPreference), !self.unlocked {
                call.resolve(["value": NSNull()])
                return
            }
            guard FileManager.default.fileExists(atPath: file.path) else { call.resolve(["value": NSNull()]); return }
            let box = try AES.GCM.SealedBox(combined: Data(contentsOf: file))
            let bytes = try AES.GCM.open(box, using: self.wrappingKey(), authenticating: Data(name.utf8))
            guard let value = String(data: bytes, encoding: .utf8) else { throw Unavailable() }
            call.resolve(["value": value])
        }
    }

    @objc func secretSet(_ call: CAPPluginCall) {
        task(call) {
            let (file, name) = try self.secretFile(call)
            if let value = call.getString("value") {
                let bytes = Data(value.utf8)
                guard bytes.count <= 4_000_000,
                      let encrypted = try AES.GCM.seal(bytes, using: self.wrappingKey(), authenticating: Data(name.utf8)).combined
                else { throw Unavailable() }
                try encrypted.write(to: file, options: [.atomic, .completeFileProtectionUntilFirstUserAuthentication])
                if name == "session-refresh" { self.unlocked = true }
            } else if FileManager.default.fileExists(atPath: file.path) {
                try FileManager.default.removeItem(at: file)
            }
            call.resolve()
        }
    }

    @objc func biometricStatus(_ call: CAPPluginCall) {
        task(call) {
            let enabled = UserDefaults.standard.bool(forKey: self.biometricPreference)
            let file = try self.root().appendingPathComponent("session-refresh.sealed")
            call.resolve(["enabled": enabled, "locked": enabled && !self.unlocked && FileManager.default.fileExists(atPath: file.path)])
        }
    }

    @objc func biometricAuthenticate(_ call: CAPPluginCall) {
        let context = LAContext()
        guard context.canEvaluatePolicy(.deviceOwnerAuthenticationWithBiometrics, error: nil) else {
            call.reject("No supported biometrics are enrolled on this device.")
            return
        }
        context.evaluatePolicy(.deviceOwnerAuthenticationWithBiometrics, localizedReason: "Unlock Trade Dashboard") { success, error in
            guard success else { call.reject(error?.localizedDescription ?? "Authentication was cancelled."); return }
            self.task(call) {
                if let enabled = call.getBool("enabled") { UserDefaults.standard.set(enabled, forKey: self.biometricPreference) }
                self.unlocked = true
                call.resolve()
            }
        }
    }

    @objc func browser(_ call: CAPPluginCall) {
        let gateway = Bundle.main.object(forInfoDictionaryKey: "TradeGatewayOrigin") as? String ?? "https://trading.hyeroomy.com"
        guard let host = URL(string: gateway), let text = call.getString("url"), let url = URL(string: text),
              url.scheme == "https", url.host == host.host, url.port == host.port, url.path == "/",
              url.user == nil, url.password == nil,
              URLComponents(url: url, resolvingAgainstBaseURL: false)?.queryItems?.contains(where: { $0.name == "desktop_auth" }) == true
        else { call.reject("Untrusted sign-in URL"); return }
        DispatchQueue.main.async {
            UIApplication.shared.open(url) { success in
                if success { call.resolve() } else { call.reject("Cannot open the system browser") }
            }
        }
    }
}
