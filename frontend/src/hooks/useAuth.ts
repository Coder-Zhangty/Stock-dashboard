import { useEffect, useRef, useState } from 'react'
import { fetchSession, login, logout, register } from '../services/auth'
import { acceptAccessToken, ApiError, bindApiSession, SESSION_CHANGE } from '../services/api'
import type { AuthSession } from '../types/auth'
import { platformBridge } from '../services/platformAccount'

const OFFLINE_ACCOUNT = 'trade-dashboard:offline-account'

function readOfflineAccount(): AuthSession | null {
  try { return JSON.parse(localStorage.getItem(OFFLINE_ACCOUNT) ?? 'null') } catch { return null }
}

export const useAuth = () => {
  const [session, setSession] = useState<AuthSession | null>(null)
  const [isLoading, setIsLoading] = useState(true)
  const [offline, setOffline] = useState(() => !navigator.onLine)
  const [error, setError] = useState<string | null>(null)
  const channel = useRef<BroadcastChannel | null>(null)
  const generation = useRef(0)

  function accept(next: AuthSession | null) {
    bindApiSession(next?.userId ?? null)
    setSession(next)
    try {
      if (next) localStorage.setItem(OFFLINE_ACCOUNT, JSON.stringify(next))
      else localStorage.removeItem(OFFLINE_ACCOUNT)
    } catch { /* the current session stays in memory */ }
  }

  useEffect(() => {
    const bootstrap = async () => {
      const version = ++generation.current
      try {
        const lock = await platformBridge()?.biometrics?.status()
        if (lock?.locked) {
          if (generation.current === version) { setOffline(false); setSession(null); bindApiSession(null) }
          return
        }
        const next = await fetchSession()
        if (generation.current === version) {
          setOffline(false)
          accept(next.user)
        }
      } catch (cause) {
        if (generation.current !== version) return
        const unavailable = !navigator.onLine || !(cause instanceof ApiError) || cause.status >= 500
        // Offline display identity only; the server still checks live credentials on every request.
        if (unavailable) {
          setOffline(true)
          accept(readOfflineAccount())
        } else {
          setOffline(false)
          if (cause instanceof ApiError && (cause.status === 401 || cause.status === 403)) accept(null)
        }
      } finally {
        if (generation.current === version) setIsLoading(false)
      }
    }
    const disconnected = () => setOffline(true)
    const visible = () => { if (!document.hidden) void bootstrap() }
    if (typeof BroadcastChannel !== 'undefined') {
      channel.current = new BroadcastChannel(SESSION_CHANGE)
      channel.current.onmessage = () => {
        acceptAccessToken()
        void bootstrap()
      }
    }
    window.addEventListener(SESSION_CHANGE, bootstrap)
    window.addEventListener('offline', disconnected)
    window.addEventListener('online', bootstrap)
    document.addEventListener('visibilitychange', visible)
    void bootstrap()
    return () => {
      ++generation.current
      window.removeEventListener(SESSION_CHANGE, bootstrap)
      window.removeEventListener('offline', disconnected)
      window.removeEventListener('online', bootstrap)
      document.removeEventListener('visibilitychange', visible)
      channel.current?.close()
      channel.current = null
    }
  }, [])

  useEffect(() => {
    if (!offline || !(platformBridge() || window.electronAPI?.isElectron)) return
    const timer = window.setInterval(() => {
      if (navigator.onLine && !document.hidden) window.dispatchEvent(new Event(SESSION_CHANGE))
    }, 15_000)
    return () => window.clearInterval(timer)
  }, [offline])

  function acceptLocal(next: AuthSession | null) {
    ++generation.current
    setOffline(false)
    accept(next)
    setIsLoading(false)
    setError(null)
    channel.current?.postMessage('changed')
  }

  const handleLogin = async (input: { email: string; password: string }) => {
    const next = await login(input)
    acceptLocal(next)
  }

  const handleRegister = async (input: {
    name: string
    email: string
    password: string
  }) => {
    const next = await register(input)
    acceptLocal(next)
  }

  const handleLogout = async () => {
    await logout()
    acceptLocal(null)
  }

  return {
    session,
    isLoading,
    offline,
    error,
    setError,
    login: handleLogin,
    register: handleRegister,
    logout: handleLogout,
    acceptSession: acceptLocal,
  }
}
