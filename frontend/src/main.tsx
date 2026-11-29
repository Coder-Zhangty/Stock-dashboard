import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import './index.css'
import App from './App'
import { I18nProvider } from './i18n/I18nProvider'
import { ToastProvider } from './components/Toast'

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <I18nProvider>
      <ToastProvider>
        <App />
      </ToastProvider>
    </I18nProvider>
  </StrictMode>,
)

if (import.meta.env.PROD && 'serviceWorker' in navigator) {
  window.addEventListener('load', () => {
    void navigator.serviceWorker.register('/workspace-offline.js').then(() => navigator.serviceWorker.ready).then((registration) => {
      const assets = performance.getEntriesByType('resource').map((entry) => entry.name)
      registration.active?.postMessage({ type: 'CACHE_WORKSPACE_SHELL', assets })
    }).catch(() => {})
  }, { once: true })
}
