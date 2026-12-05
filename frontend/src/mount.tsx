import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import './index.css'
import App from './App'
import { I18nProvider } from './i18n/I18nProvider'
import { ToastProvider } from './components/Toast'

if (import.meta.env.VITE_NATIVE_TARGET) {
  await import('./services/nativePlatform').then(({ installNativePlatform }) => installNativePlatform())
}

createRoot(document.getElementById('root')!).render(
  <StrictMode><I18nProvider><ToastProvider><App /></ToastProvider></I18nProvider></StrictMode>,
)

if (import.meta.env.PROD && !import.meta.env.VITE_NATIVE_TARGET && 'serviceWorker' in navigator) {
  const register = () => {
    void navigator.serviceWorker.register('/workspace-offline.js').then(() => navigator.serviceWorker.ready).then(({ active }) => {
      const assets = performance.getEntriesByType('resource').map((entry) => entry.name)
      active?.postMessage({ type: 'CACHE_WORKSPACE_SHELL', assets })
    }).catch(() => {})
  }
  if (document.readyState === 'complete') register()
  else window.addEventListener('load', register, { once: true })
}
