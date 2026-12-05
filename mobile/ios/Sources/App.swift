import UIKit
import WebKit

@main
final class App: UIResponder, UIApplicationDelegate {
    var window: UIWindow?

    func application(_ application: UIApplication, didFinishLaunchingWithOptions options: [UIApplication.LaunchOptionsKey: Any]?) -> Bool {
        let window = UIWindow(frame: UIScreen.main.bounds)
        window.rootViewController = Workbench()
        self.window = window
        window.makeKeyAndVisible()
        return true
    }
}

final class Workbench: UIViewController, WKNavigationDelegate {
    static let host = "trading.hyeroomy.com"
    private let llm = NativeLLM()

    override func viewDidLoad() {
        super.viewDidLoad()
        let config = WKWebViewConfiguration()
        config.userContentController.add(llm, name: "tradeLLM")
        let page = WKWebView(frame: .zero, configuration: config)
        llm.page = page
        page.navigationDelegate = self
        page.translatesAutoresizingMaskIntoConstraints = false
        view.addSubview(page)
        NSLayoutConstraint.activate([
            page.leadingAnchor.constraint(equalTo: view.leadingAnchor),
            page.trailingAnchor.constraint(equalTo: view.trailingAnchor),
            page.topAnchor.constraint(equalTo: view.safeAreaLayoutGuide.topAnchor),
            page.bottomAnchor.constraint(equalTo: view.safeAreaLayoutGuide.bottomAnchor)
        ])
        page.load(URLRequest(url: URL(string: "https://\(Self.host)")!))
    }

    func webView(_ webView: WKWebView, decidePolicyFor navigation: WKNavigationAction,
                 decisionHandler: @escaping (WKNavigationActionPolicy) -> Void) {
        guard let url = navigation.request.url else { decisionHandler(.cancel); return }
        let trusted = url.scheme == "https" && url.host == Self.host && (url.port == nil || url.port == 443)
        if navigation.targetFrame?.isMainFrame == false || trusted && navigation.targetFrame != nil {
            decisionHandler(.allow)
        } else {
            decisionHandler(.cancel)
            if trusted { webView.load(navigation.request) }
            else if url.scheme == "https" && navigation.navigationType == .linkActivated { UIApplication.shared.open(url) }
        }
    }
}
