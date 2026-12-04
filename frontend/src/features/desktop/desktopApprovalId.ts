export const DESKTOP_APPROVAL_KEY = 'trade-dashboard:desktop-authorization'

export function desktopApprovalId() {
  if (window.electronAPI?.isElectron) return null
  const request = new URLSearchParams(location.search).get('desktop_auth')
  if (request && /^[A-Za-z0-9_-]{43}$/.test(request)) return request
  try { return sessionStorage.getItem(DESKTOP_APPROVAL_KEY) } catch { return null }
}
