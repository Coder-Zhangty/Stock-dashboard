# Trade Dashboard mobile

The Android and iOS shells load `https://trading.hyeroomy.com` so they share the Web settings, sign-in and account sync. The credential and streaming bridge is available only to that HTTPS origin in the main frame.

- **Android:** Use Android Studio with JDK 17 and SDK 35, open `mobile/android`, then build `app`. Local vaults use Android Keystore and app-private encrypted files.
- **iOS:** On macOS, run `xcodegen generate` in `mobile/ios`, open `TradeDashboard.xcodeproj`, and build the `TradeDashboard` target. Select a signing team for a physical device. Local vaults use a device-only Keychain key and encrypted application data.

Native requests use the device network stack. The web site’s default route remains the server proxy, and each profile can select device-direct networking.
