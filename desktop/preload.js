const { contextBridge, ipcRenderer } = require('electron')

if (process.isMainFrame && process.argv.includes(`--trade-connection-page=${location.href.split('#')[0]}`)) {
  window.addEventListener('DOMContentLoaded', () => {
    const mode = location.hash.slice(1)
    const section = document.getElementById(mode)
    if (!section) return
    section.hidden = false
    if (mode === 'preview') {
      const form = section.querySelector('form')
      form.addEventListener('submit', (event) => {
        event.preventDefault()
        ipcRenderer.send('desktop:preview-submit', form.elements.username.value, form.elements.password.value)
        form.reset()
      })
    } else {
      section.querySelector('button').addEventListener('click', () => ipcRenderer.send('desktop:retry-connection'))
    }
  }, { once: true })
}

// Expose safe electron APIs to the renderer process
if (process.isMainFrame && process.argv.includes(`--trade-app-origin=${location.origin}`)) contextBridge.exposeInMainWorld('electronAPI', {
  // Platform info
  platform: process.platform,
  isElectron: true,
  workbench: {
    session: () => ipcRenderer.sendSync('desktop:session'),
    save: (revision, state) => ipcRenderer.send('desktop:save', revision, state),
    command: (action, args) => ipcRenderer.invoke('desktop:window-command', action, args),
    onSession: (callback) => {
      const listener = (_event, state) => callback(state)
      ipcRenderer.on('desktop:state-changed', listener)
      return () => ipcRenderer.removeListener('desktop:state-changed', listener)
    },
  },

  // Open external links in default browser
  openExternal: (url) => ipcRenderer.send('desktop:open-external', url),
  ...(location.protocol === 'https:' ? { account: (action) => ipcRenderer.invoke('desktop:account', action) } : {}),
  llmVault: (owner, content) => ipcRenderer.invoke('desktop:llm-vault', owner, content),
  llmRequest: (request) => ipcRenderer.invoke('desktop:llm-request', request),
  cancelLLM: (id) => ipcRenderer.send('desktop:llm-cancel', id),
  onLLM: (callback) => {
    const listener = (_event, value) => callback(value)
    ipcRenderer.on('desktop:llm-event', listener)
    return () => ipcRenderer.removeListener('desktop:llm-event', listener)
  },

  // App version
  version: process.argv.find((arg) => arg.startsWith('--trade-app-version='))?.split('=')[1] ?? '',

  // Notifications (delegated to main process)
  notify: (title, body) => {
    new Notification(title, { body })
  },

  // Check for updates
  checkForUpdates: () => {
    ipcRenderer.send('check-for-updates')
  },

  // Listen for update events
  onUpdateAvailable: (callback) => {
    ipcRenderer.on('update-available', (event, info) => callback(info))
  },

  onUpdateDownloaded: (callback) => {
    ipcRenderer.on('update-downloaded', (event, info) => callback(info))
  },
})
