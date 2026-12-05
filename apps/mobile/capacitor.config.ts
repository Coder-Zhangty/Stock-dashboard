import type { CapacitorConfig } from '@capacitor/cli'

const config: CapacitorConfig = {
  appId: 'com.tradedashboard.mobile',
  appName: 'Trade Dashboard',
  webDir: 'dist',
  server: {
    hostname: 'trade.localhost',
    androidScheme: 'https',
    iosScheme: 'capacitor',
    cleartext: false,
    allowNavigation: [],
  },
  android: { allowMixedContent: false, captureInput: true, webContentsDebuggingEnabled: false },
  ios: { contentInset: 'always', backgroundColor: '#0f0f12' },
  plugins: {
    StatusBar: { style: 'DARK', backgroundColor: '#0f0f12', overlaysWebView: false },
    PushNotifications: { presentationOptions: ['badge', 'sound', 'alert'] },
  },
}
export default config
