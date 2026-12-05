import type { DesktopSession, DesktopTabs } from '../features/desktop/tabs'

export {}

declare global {
  interface Window {
    electronAPI?: {
      llmVault?: (owner: string, content?: string) => Promise<string | null>
      llmRequest?: (request: { id: string; url: string; method: 'GET' | 'POST'; headers: Record<string, string>; body?: string; timeout: number })
        => Promise<{ status: number; type: string }>
      cancelLLM?: (id: string) => void
      onLLM?: (callback: (event: { id: string; status: number; type: string; chunk: string }) => void) => () => void
      platform: string
      isElectron: boolean
      openExternal: (url: string) => void
      account?: (action: 'sign-in' | 'restore' | 'refresh' | 'logout') => Promise<{ ok: boolean; error?: string }>
      version: string
      notify: (title: string, body: string) => void
      checkForUpdates: () => void
      onUpdateAvailable: (callback: (info: any) => void) => void
      onUpdateDownloaded: (callback: (info: any) => void) => void
      workbench: {
        session: () => DesktopSession | null
        save: (revision: number, state: DesktopTabs) => void
        command: (action: string, args?: unknown) => Promise<boolean | string | number>
        onSession: (callback: (session: DesktopSession) => void) => () => void
      }
    }
  }
}
