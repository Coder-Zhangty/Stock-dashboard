const { contextBridge, ipcRenderer } = require('electron')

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

  // App version
  version: process.env.npm_package_version || '1.0.0',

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
