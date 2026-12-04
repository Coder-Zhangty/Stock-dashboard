import type { DesktopSession, DesktopTabs } from '../features/desktop/tabs'

export {}

declare global {
  interface Window {
    electronAPI?: {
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
