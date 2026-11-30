const { app, BrowserWindow, Menu, Tray, clipboard, dialog, ipcMain, nativeImage, nativeTheme, screen, shell } = require('electron')
const { spawn } = require('node:child_process')
const { once } = require('node:events')
const { existsSync, readFileSync } = require('node:fs')
const http = require('node:http')
const path = require('node:path')
const { setTimeout: delay } = require('node:timers/promises')
const { Workbench, inBounds } = require('./workbench')

const dev = process.argv.includes('--dev')
const backendOrigin = `http://127.0.0.1:${Number(process.env.TRADE_DESKTOP_PORT || (dev ? 8021 : 8032))}`
const appOrigin = dev ? 'http://localhost:5174' : backendOrigin
const backendDir = path.join(app.isPackaged ? process.resourcesPath : path.join(__dirname, '..'), 'backend')
const frontendDir = app.isPackaged ? path.join(process.resourcesPath, 'frontend') : path.join(__dirname, '../frontend/dist')
const oauthOrigins = new Set(['https://accounts.google.com', 'https://github.com', 'https://appleid.apple.com'])

const windows = new Map()
let workbench
let dragging
const transferredOut = new Set()
let tray = null
let backend = null
let updater
let quitting = false
let restarting = false

function probe(url, accept) {
  return new Promise((resolve) => {
    const request = http.get(url, { timeout: 1200 }, (response) => {
      let data = ''
      response.setEncoding('utf8')
      response.on('data', (chunk) => { if (data.length < 16000) data += chunk })
      response.on('error', () => resolve(false))
      response.on('end', () => resolve(response.statusCode === 200 && accept(data)))
    })
    request.on('error', () => resolve(false))
    request.on('timeout', () => request.destroy())
  })
}

const backendReady = () => probe(`${backendOrigin}/api/health`, (data) => {
  try { return JSON.parse(data).service === 'trade-dashboard' } catch { return false }
})
const frontendReady = () => probe(appOrigin, (data) => data.includes('<div id="root">') && data.includes('Trade Dashboard'))

async function ensureBackend() {
  if (await backendReady()) return
  if (!dev && !existsSync(path.join(frontendDir, 'index.html'))) {
    throw new Error('Frontend build not found. Run npm run build in frontend/ first.')
  }
  const pythonPaths = process.platform === 'win32' ? ['Scripts', 'python.exe'] : ['bin', 'python']
  const venv = ['.venv', 'venv'].map((name) => path.join(backendDir, name, ...pythonPaths)).find(existsSync)
  const python = process.env.TRADE_DESKTOP_PYTHON || venv || (process.platform === 'win32' ? 'python' : 'python3')
  const env = { ...process.env }
  if (!dev) env.FRONTEND_DIST_DIR = frontendDir
  const dataDir = path.join(app.getPath('userData'), 'backend')
  if (app.isPackaged) {
    env.DATABASE_URL ||= path.join(dataDir, 'app.db')
    env.UPLOAD_DIR ||= path.join(dataDir, 'uploads')
    env.RUNTIME_STORAGE_DIR ||= dataDir
    env.PYTHONDONTWRITEBYTECODE ||= '1'
  }
  const envFile = process.env.TRADE_DESKTOP_ENV_FILE || (app.isPackaged ? path.join(dataDir, '.env') : '')
  const envArgs = envFile && (process.env.TRADE_DESKTOP_ENV_FILE || existsSync(envFile)) ? ['--env-file', envFile] : []
  const child = spawn(python, ['-m', 'uvicorn', 'app.main:app', '--host', '127.0.0.1', '--port', new URL(backendOrigin).port, ...envArgs], {
    cwd: backendDir, stdio: ['ignore', 'ignore', 'pipe'], windowsHide: true, env,
  })
  backend = child
  let failure = ''
  let output = ''
  child.stderr.setEncoding('utf8')
  child.stderr.on('data', (chunk) => { output = (output + chunk).slice(-1800) })
  child.on('error', (error) => {
    failure = error.message
    if (backend === child) backend = null
  })
  child.on('exit', (code) => {
    failure = output.trim() || `Backend exited with code ${code}`
    if (backend === child) backend = null
  })
  for (let attempt = 0; attempt < 60; attempt++) {
    if (quitting) return
    if (await backendReady()) return
    if (failure) throw new Error(failure)
    await delay(350)
  }
  throw new Error('Trade Dashboard backend did not respond on ' + backendOrigin)
}

function openExternal(value) {
  if (typeof value !== 'string') return
  try {
    const url = new URL(value)
    if (url.protocol === 'http:' || url.protocol === 'https:') void shell.openExternal(url.href).catch(() => {})
  } catch { /* Invalid URLs cannot be launched. */ }
}

function titleBarOverlay() {
  const theme = workbench.preferences.theme
  const dark = theme === 'dark' || theme === 'system' && nativeTheme.shouldUseDarkColors
  return { color: dark ? '#2c2c2c' : '#f6f6f6', symbolColor: dark ? '#dedede' : '#151515', height: 34 }
}

function refreshChrome() {
  if (process.platform === 'darwin') return
  for (const win of windows.values()) win.setTitleBarOverlay(titleBarOverlay())
}

function createWindow(id, near) {
  const chrome = process.platform === 'darwin' ? {} : { titleBarOverlay: titleBarOverlay() }
  const saved = workbench.windows.get(id)?.bounds
  const visible = saved && screen.getAllDisplays().some(({ workArea }) =>
    inBounds({ x: saved.x + 60, y: saved.y + 20 }, workArea))
  const at = near && screen.getDisplayNearestPoint(near).workArea
  const placement = visible ? saved : at ? {
    x: Math.max(at.x, Math.min(near.x - 90, at.x + at.width - 780)),
    y: Math.max(at.y, Math.min(near.y - 16, at.y + at.height - 560)),
  } : {}
  const main = new BrowserWindow({
    width: 1440, height: 930, minWidth: 760, minHeight: 540,
    ...placement,
    title: 'Trade Dashboard', titleBarStyle: 'hidden', ...chrome,
    backgroundColor: '#131313', show: false, icon: appIcon(),
    webPreferences: {
      preload: path.join(__dirname, 'preload.js'), contextIsolation: true, sandbox: true,
      additionalArguments: [`--trade-app-origin=${appOrigin}`],
    },
  })
  windows.set(id, main)
  let boundsTimer
  function rememberBounds() {
    if (main.isDestroyed() || main.isMinimized()) return
    workbench.setBounds(id, { ...main.getNormalBounds(), maximized: main.isMaximized() })
    workbench.persist()
  }
  const boundsChanged = () => {
    clearTimeout(boundsTimer)
    boundsTimer = setTimeout(rememberBounds, 200)
  }
  for (const event of ['move', 'resize', 'maximize', 'unmaximize']) main.on(event, boundsChanged)
  main.on('focus', () => {
    if (workbench.focused !== id) { workbench.focused = id; workbench.persist() }
  })
  main.once('ready-to-show', () => {
    if (visible && saved.maximized) main.maximize()
    main.show()
  })
  main.webContents.on('did-finish-load', () => main.webContents.setZoomFactor(workbench.zoom))
  main.webContents.setWindowOpenHandler(({ url }) => {
    openExternal(url)
    return { action: 'deny' }
  })
  const allowNavigation = (event, url) => {
    const origin = new URL(url).origin
    if (origin !== appOrigin && !oauthOrigins.has(origin)) event.preventDefault()
  }
  main.webContents.on('will-navigate', allowNavigation)
  main.webContents.on('will-redirect', allowNavigation)
  main.on('close', (event) => {
    rememberBounds()
    if (tray && !quitting && windows.size === 1) { event.preventDefault(); main.hide() }
  })
  main.on('closed', () => {
    clearTimeout(boundsTimer)
    windows.delete(id)
    if (dragging?.source === id) dragging = undefined
    if (!quitting) {
      workbench.remove(id, !transferredOut.delete(id))
      notify(...windows.keys())
    }
  })
  return main.loadURL(`${appOrigin}/`)
}

function appIcon() {
  return nativeImage.createFromPath(path.join(__dirname, 'assets', 'icon.png'))
}

function showWindow(id) {
  const target = windows.get(id) ?? windows.get(workbench?.focused) ?? windows.values().next().value
  if (!target) return
  if (target.isMinimized()) target.restore()
  target.show()
  target.focus()
}

async function restartBackend() {
  if (restarting || quitting) return
  restarting = true
  try {
    if (backend) {
      const stopped = once(backend, 'exit', { signal: AbortSignal.timeout(5000) })
      backend.kill()
      await stopped
    }
    if (quitting) return
    await ensureBackend()
    for (const target of windows.values()) target.webContents.reload()
  } catch (error) {
    if (!quitting) dialog.showErrorBox('Trade Dashboard', error.message)
  } finally {
    restarting = false
  }
}

function createTray() {
  try { tray = new Tray(appIcon().resize({ width: 20, height: 20 })) } catch { return }
  tray.setToolTip('Trade Dashboard')
  tray.setContextMenu(Menu.buildFromTemplate([
    { label: 'Open Trade Dashboard', click: showWindow },
    { label: 'New Window', click: () => openNewWindow() },
    { label: 'Open in Browser', click: () => openExternal(`${appOrigin}/?desktop=1`) },
    { label: 'Restart Local Backend', enabled: !!backend, click: restartBackend },
    { type: 'separator' },
    { label: 'Quit', click: () => app.quit() },
  ]))
  tray.on('double-click', showWindow)
}

function desktopWindow(event) {
  if (!event.senderFrame || event.senderFrame !== event.sender.mainFrame || !event.senderFrame.url.startsWith(`${appOrigin}/`)) return null
  for (const [id, target] of windows) if (event.sender === target.webContents) return id
  return null
}

function configuredUpdates() {
  if (!app.isPackaged) return false
  try {
    const metadata = readFileSync(path.join(process.resourcesPath, 'app-update.yml'), 'utf8')
    return !/^owner:\s*user\s*$/m.test(metadata)
  } catch { return false }
}

function notify(...ids) {
  for (const id of ids) {
    const target = windows.get(id)
    if (target && !target.isDestroyed() && !target.webContents.isLoadingMainFrame()) {
      target.webContents.send('desktop:state-changed', workbench.session(id))
    }
  }
}

function openNewWindow(source, tab, near) {
  const before = source && workbench.session(source)?.state
  const id = workbench.add()
  if (!id) return false
  if (tab && !workbench.transfer(source, id, tab, { fresh: true })) {
    workbench.remove(id)
    return false
  }
  workbench.persist()
  void createWindow(id, near).then(() => {
    if (source) completeTransfer(source, id, before?.items.length === 1)
  }).catch((error) => {
    if (source && before && workbench.windows.has(source)) {
      const original = workbench.windows.get(source)
      original.state = before
      original.revision++
      notify(source)
    }
    transferredOut.add(id)
    windows.get(id)?.destroy()
    dialog.showErrorBox('Trade Dashboard', error.message)
  })
  return true
}

function completeTransfer(source, target, empty) {
  if (empty && windows.has(source) && windows.size > 1) {
    transferredOut.add(source)
    windows.get(source).close()
  } else notify(source)
  notify(target)
  showWindow(target)
}

function registerDesktopIpc() {
  ipcMain.on('desktop:open-external', (event, url) => { if (desktopWindow(event)) openExternal(url) })
  ipcMain.on('check-for-updates', (event) => {
    if (desktopWindow(event)) updater?.checkForUpdatesAndNotify().catch(() => {})
  })
  ipcMain.on('desktop:session', (event) => {
    const id = desktopWindow(event)
    event.returnValue = id ? workbench.session(id) : null
  })
  ipcMain.on('desktop:save', (event, revision, state) => {
    const id = desktopWindow(event)
    if (id) notify(...workbench.save(id, revision, state))
  })
  ipcMain.handle('desktop:window-command', (event, action, args) => {
    const id = desktopWindow(event)
    if (!id || quitting) return false
    switch (action) {
      case 'new': return openNewWindow()
      case 'detach': return typeof args?.tab === 'string' && openNewWindow(id, args.tab, screen.getCursorScreenPoint())
      case 'close-tabs':
        if (!workbench.closeTabs(id, args?.ids)) return false
        notify(...windows.keys())
        return true
      case 'reopen': {
        const reopened = workbench.reopen(id)
        if (!reopened) return false
        if (reopened.window) void createWindow(reopened.id).catch((error) => dialog.showErrorBox('Trade Dashboard', error.message))
        else showWindow(reopened.id)
        notify(...windows.keys())
        return true
      }
      case 'link-tab':
        if (!workbench.link(id, args?.tab, args?.group)) return false
        notify(id)
        return true
      case 'primary': {
        const target = workbench.primary()
        if (!target || target === id) return false
        const record = workbench.windows.get(target)
        record.state.active = record.state.items.find((tab) => tab.primary).id
        record.revision++
        workbench.persist()
        notify(target)
        showWindow(target)
        return true
      }
      case 'begin-drag':
        if (!workbench.windows.get(id)?.state?.items.some((tab) => tab.id === args?.tab)) return false
        dragging = { source: id, tab: args.tab }
        return true
      case 'drop': {
        if (!dragging || dragging.tab !== args?.tab) return false
        const { source, tab } = dragging
        const empty = workbench.session(source)?.state?.items.length === 1
        if (!workbench.transfer(source, id, tab, { anchor: args.anchor, after: args.after === true })) return false
        dragging = undefined
        completeTransfer(source, id, empty)
        return true
      }
      case 'end-drag': {
        if (dragging?.source !== id || dragging.tab !== args?.tab) return false
        if (!args.detach) {
          const ended = dragging
          setTimeout(() => { if (dragging === ended) dragging = undefined }, 350)
          return false
        }
        const { tab } = dragging
        dragging = undefined
        if (windows.get(id)?.isFullScreen()) return false
        const point = screen.getCursorScreenPoint()
        const destination = [...windows].find(([, candidate]) => candidate.isVisible() && !candidate.isMinimized() &&
          inBounds(point, candidate.getBounds()))
        if (!destination) return openNewWindow(id, tab, point)
        const [other, target] = destination
        const bounds = target.getBounds()
        const empty = workbench.session(id)?.state?.items.length === 1
        if (other === id || point.y >= bounds.y + 42 || !workbench.transfer(id, other, tab)) return false
        completeTransfer(id, other, empty)
        return true
      }
      case 'zoom': {
        if (!['in', 'out', 'reset'].includes(args?.direction)) return false
        const zoom = workbench.zoomBy(args.direction)
        for (const target of windows.values()) target.webContents.setZoomFactor(zoom)
        notify(...windows.keys())
        return zoom
      }
      case 'preferences':
        workbench.setPreferences(args)
        refreshChrome()
        notify(...windows.keys())
        return true
      case 'read-link': return clipboard.readText().slice(0, 4096)
      case 'copy-link':
        if (typeof args?.text !== 'string' || args.text.length > 4096 || !args.text.startsWith(`${appOrigin}/`)) return false
        clipboard.writeText(args.text)
        return true
      case 'quit': app.quit(); return true
      default: return false
    }
  })
}

if (!app.requestSingleInstanceLock()) {
  app.quit()
} else {
  app.on('second-instance', showWindow)
  app.whenReady().then(async () => {
    Menu.setApplicationMenu(Menu.buildFromTemplate([
      ...(process.platform === 'darwin' ? [{ role: 'appMenu' }] : []),
      { role: 'editMenu' }, {
        label: 'View', submenu: [{ role: 'toggleDevTools' }, { role: 'togglefullscreen' }],
      },
    ]))
    workbench = new Workbench(path.join(app.getPath('userData'), 'desktop-workbench.json'))
    registerDesktopIpc()
    nativeTheme.on('updated', refreshChrome)
    await ensureBackend()
    if (quitting) return
    if (!await frontendReady()) throw new Error(dev ? 'Start the Vite dev server on port 5174 first.' :
      `The backend at ${backendOrigin} is not serving the frontend build.`)
    createTray()
    const restoreFocus = workbench.focused
    await Promise.all([...workbench.windows.keys()].map((id) => createWindow(id)))
    if (restoreFocus) showWindow(restoreFocus)
    if (configuredUpdates()) {
      updater = require('electron-updater').autoUpdater
      updater.on('update-available', (info) => { for (const target of windows.values()) target.webContents.send('update-available', info) })
      updater.on('update-downloaded', (info) => { for (const target of windows.values()) target.webContents.send('update-downloaded', info) })
      updater.checkForUpdatesAndNotify().catch(() => {})
    }
  }).catch((error) => {
    dialog.showErrorBox('Trade Dashboard', error.message)
    app.quit()
  })

  app.on('before-quit', () => {
    quitting = true
    backend?.kill()
    tray?.destroy()
    tray = null
  })
  app.on('activate', showWindow)
  app.on('window-all-closed', () => { if (!tray) app.quit() })
}
