import { useEffect, useImperativeHandle, useRef, useState, forwardRef } from 'react'

import type { AuthSecurityConfig } from '../../types/auth'
import { useI18n } from '../../i18n/I18nProvider'

declare global {
  interface Window {
    turnstile?: {
      render: (
        container: HTMLElement,
        options: {
          sitekey: string
          action?: string
          callback?: (token: string) => void
          'error-callback'?: () => void
          'expired-callback'?: () => void
          theme?: 'light' | 'dark' | 'auto'
          size?: 'normal' | 'compact' | 'flexible'
        },
      ) => string
      remove?: (widgetId: string) => void
      reset?: (widgetId?: string) => void
    }
  }
}

interface HumanVerificationFieldProps {
  config: AuthSecurityConfig
  value: string
  onChange: (token: string) => void
  label: string
  action?: string
}

export interface HumanVerificationFieldHandle {
  reset: () => void
}

let turnstileLoader: Promise<void> | null = null

const loadTurnstile = () => {
  if (turnstileLoader) return turnstileLoader
  turnstileLoader = new Promise((resolve, reject) => {
    if (window.turnstile) {
      resolve()
      return
    }
    const script = document.createElement('script')
    script.src = 'https://challenges.cloudflare.com/turnstile/v0/api.js?render=explicit'
    script.async = true
    script.defer = true
    script.onload = () => resolve()
    script.onerror = () => {
      script.remove()
      turnstileLoader = null
      reject(new Error('Failed to load Turnstile.'))
    }
    document.head.appendChild(script)
  })
  return turnstileLoader
}

export const HumanVerificationField = forwardRef<
  HumanVerificationFieldHandle,
  HumanVerificationFieldProps
>(({ config, value, onChange, label, action }, ref) => {
  const { t } = useI18n()
  const siteKey = config.siteKey ?? null
  const containerRef = useRef<HTMLDivElement | null>(null)
  const widgetIdRef = useRef<string | null>(null)
  const [failed, setFailed] = useState(false)
  const [attempt, setAttempt] = useState(0)

  useImperativeHandle(
    ref,
    () => ({
      reset: () => {
        onChange('')
        setFailed(false)
        if (config.provider === 'turnstile' && widgetIdRef.current && window.turnstile?.reset) {
          window.turnstile.reset(widgetIdRef.current)
        }
      },
    }),
    [config.provider, onChange],
  )

  useEffect(() => {
    if (config.provider !== 'turnstile' || !siteKey || !containerRef.current) {
      return
    }

    let disposed = false

    void loadTurnstile()
      .then(() => {
        if (disposed || !containerRef.current) return
        if (!window.turnstile) throw new Error('Turnstile is unavailable.')
        containerRef.current.innerHTML = ''
        widgetIdRef.current = window.turnstile.render(containerRef.current, {
          sitekey: siteKey,
          action,
          theme: document.documentElement.dataset.theme === 'light' ? 'light' : 'dark',
          size: containerRef.current.clientWidth < 300 ? 'compact' : 'flexible',
          callback: (token) => {
            if (disposed) return
            setFailed(false)
            onChange(token)
          },
          'error-callback': () => {
            if (disposed) return
            setFailed(true)
            onChange('')
          },
          'expired-callback': () => { if (!disposed) onChange('') },
        })
      })
      .catch(() => {
        if (!disposed) {
          onChange('')
          setFailed(true)
        }
      })

    return () => {
      disposed = true
      if (widgetIdRef.current && window.turnstile?.remove) {
        window.turnstile.remove(widgetIdRef.current)
      }
      widgetIdRef.current = null
    }
  }, [action, attempt, config.provider, onChange, siteKey])

  if (config.provider === 'turnstile' && siteKey) {
    return (
      <div>
        <p className="account-note">{label}</p>
        <div ref={containerRef} data-turnstile="" />
        {failed && <>
          <p className="account-message" role="alert">{t('account.challengeUnavailable')}</p>
          <button type="button" className="account-link" onClick={() => {
            setFailed(false)
            setAttempt((value) => value + 1)
          }}>{t('account.retryChallenge')}</button>
        </>}
      </div>
    )
  }

  return (
    <div className="space-y-2">
      <p className="text-xs font-medium text-subtle">{label}</p>
      <input
        value={value}
        onChange={(event) => onChange(event.target.value)}
        placeholder={config.mockTokenHint ?? 'human-pass'}
        className="h-11 w-full rounded-full border border-black/6 bg-white/85 px-4 text-sm text-ink outline-none transition duration-200 focus:border-indigo-500/60 focus:shadow-[0_0_0_3px_rgba(99,102,241,0.15)]"
      />
      <p className="text-[11px] text-muted">
        {config.mockTokenHint
          ? `Mock token: ${config.mockTokenHint}`
          : 'Enter the verification token.'}
      </p>
    </div>
  )
})

HumanVerificationField.displayName = 'HumanVerificationField'
