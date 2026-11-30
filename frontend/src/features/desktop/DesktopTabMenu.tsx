import { useEffect, useRef, type CSSProperties } from 'react'
import { Check, Copy, ExternalLink, Link, Pin, PinOff, RefreshCw, Settings2 } from 'lucide-react'
import { useI18n } from '../../i18n/I18nProvider'
import { GROUP_COLORS, type DesktopTab, type LinkOptions } from './tabs'

export type TabCommand = 'duplicate' | 'reload' | 'copy' | 'pin' | 'detach' | 'title' | 'close' | 'others' | 'right'

export default function DesktopTabMenu({ tab, left, top, native, canDuplicate, canCloseOthers, canCloseRight,
  close, command, link, channels, setChannel }: {
  tab: DesktopTab
  left: number
  top: number
  native: boolean
  canDuplicate: boolean
  canCloseOthers: boolean
  canCloseRight: boolean
  close: () => void
  command: (action: TabCommand) => void
  link: (group: number) => void
  channels?: LinkOptions
  setChannel: (channel: keyof LinkOptions, enabled: boolean) => void
}) {
  const { t } = useI18n()
  const root = useRef<HTMLDivElement>(null)
  const mod = window.electronAPI?.platform === 'darwin' ? '⌘' : 'Ctrl'

  useEffect(() => {
    root.current?.querySelector<HTMLElement>('button:not(:disabled)')?.focus({ preventScroll: true })
    const dismiss = (event: PointerEvent) => {
      if (!root.current?.contains(event.target as Node)) close()
    }
    document.addEventListener('pointerdown', dismiss, true)
    return () => document.removeEventListener('pointerdown', dismiss, true)
  }, [])

  return <div className="desktop-tab-context" ref={root} role="menu" aria-label={t('desktop.tabMenu')}
    style={{ left: Math.max(4, Math.min(left, innerWidth - 290)), top }}
    onKeyDown={(event) => {
      if (event.key === 'Escape') { event.stopPropagation(); close(); return }
      if (event.key !== 'ArrowDown' && event.key !== 'ArrowUp') return
      event.preventDefault()
      const buttons = [...event.currentTarget.querySelectorAll<HTMLButtonElement>('button:not(:disabled)')]
      const active = buttons.indexOf(document.activeElement as HTMLButtonElement)
      buttons[(active + (event.key === 'ArrowDown' ? 1 : -1) + buttons.length) % buttons.length]?.focus()
    }}>
    <button type="button" role="menuitem" disabled={!canDuplicate} onClick={() => command('duplicate')}>
      <Copy size={18} />{t('desktop.duplicateTab')}<kbd>{mod} + U</kbd>
    </button>
    <button type="button" role="menuitem" onClick={() => command('reload')}>
      <RefreshCw size={18} />{t('desktop.reloadTab')}<kbd>{mod} + R</kbd>
    </button>
    <button type="button" role="menuitem" onClick={() => command('copy')}><Link size={18} />{t('desktop.copyLink')}</button>
    <button type="button" role="menuitem" onClick={() => command('pin')}>
      {tab.pinned ? <PinOff size={18} /> : <Pin size={18} />}{t(tab.pinned ? 'desktop.unpinTab' : 'desktop.pinTab')}
    </button>
    {native && <button type="button" role="menuitem" onClick={() => command('detach')}><ExternalLink size={18} />{t('desktop.detachTab')}</button>}
    <hr />
    <button type="button" role="menuitem" onClick={() => command('title')}><Settings2 size={18} />{t('desktop.customTitle')}</button>
    <hr />
    <button type="button" role="menuitem" onClick={() => command('close')}>{t('workspace.close')}<kbd>{mod} + W</kbd></button>
    {canCloseOthers && <button type="button" role="menuitem" onClick={() => command('others')}>{t('desktop.closeOthers')}</button>}
    {canCloseRight && <button type="button" role="menuitem" onClick={() => command('right')}>{t('desktop.closeRight')}</button>}
    {tab.page?.view === 'chart' && <>
      <hr />
      <span className="desktop-link-caption">{t('desktop.tabLinking')}</span>
      <div className="desktop-link-colors">
        {GROUP_COLORS.map((color, group) => <button key={color} type="button" role="menuitemcheckbox"
          aria-label={`${t('desktop.tabLinking')} ${group + 1}`} aria-checked={tab.group === group}
          style={{ '--desktop-group': color } as CSSProperties} onClick={() => link(group)}>
          {tab.group === group && <Check size={14} />}
        </button>)}
      </div>
      {channels && <div className="desktop-link-channels">
        {(['symbol', 'interval'] as const).map((key) => <label key={key}>
          <input type="checkbox" checked={channels[key]} onChange={(event) => setChannel(key, event.target.checked)} />
          {t(key === 'symbol' ? 'workspace.syncSymbol' : 'workspace.interval')}
        </label>)}
      </div>}
    </>}
  </div>
}
