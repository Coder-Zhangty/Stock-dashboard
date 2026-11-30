import { useRef } from 'react'
import { GripVertical } from 'lucide-react'
import { useI18n } from '../../i18n/I18nProvider'
import { DEFAULT_DESKTOP_PREFERENCES, type DesktopPreferences, type TitlePart } from './tabs'

export default function DesktopSettings({ preferences, change }: {
  preferences: DesktopPreferences
  change: (next: DesktopPreferences) => void
}) {
  const { t } = useI18n()
  const dragging = useRef<TitlePart['id'] | null>(null)

  function reorder(from: TitlePart['id'], to: TitlePart['id']) {
    if (from === to) return
    const title = [...preferences.title]
    const index = title.findIndex(({ id }) => from === id)
    const destination = title.findIndex(({ id }) => to === id)
    if (index < 0 || destination < 0) return
    const [part] = title.splice(index, 1)
    title.splice(destination, 0, part)
    change({ ...preferences, title })
  }

  return <div className="settings-stack">
      <section className="settings-section">
          <h3>{t('desktop.chartSettings')}</h3>
          <label><input type="checkbox" checked={preferences.crosshair}
            onChange={(event) => change({ ...preferences, crosshair: event.target.checked })} /> {t('desktop.syncCrosshair')}</label>
      </section>
      <section className="settings-section">
          <h3>{t('desktop.startup')}</h3>
          <label><input type="checkbox" checked={preferences.restoreSymbols}
            onChange={(event) => change({ ...preferences, restoreSymbols: event.target.checked })} />{t('desktop.restoreSymbols')}</label>
          <h3>{t('desktop.titleParts')}</h3>
          <ul className="desktop-title-parts">
            {preferences.title.map((part, index) => <li key={part.id} draggable
              onDragStart={(event) => {
                dragging.current = part.id
                event.dataTransfer.setData('application/x-trade-title-part', part.id)
                event.dataTransfer.effectAllowed = 'move'
              }}
              onDragEnd={() => { dragging.current = null }}
              onDragOver={(event) => { if (dragging.current) event.preventDefault() }}
              onDrop={(event) => {
                if (!dragging.current) return
                event.preventDefault()
                reorder(dragging.current, part.id)
                dragging.current = null
              }}>
              <label><input type="checkbox" checked={part.enabled}
                onChange={(event) => change({ ...preferences, title: preferences.title.map((item) => item.id === part.id
                  ? { ...item, enabled: event.target.checked } : item) })} />{t(`desktop.part.${part.id}`)}</label>
              <button type="button" title={t('desktop.moveTitlePart')} aria-label={`${t('desktop.moveTitlePart')}: ${t(`desktop.part.${part.id}`)}`}
                onKeyDown={(event) => {
                  const delta = event.key === 'ArrowUp' ? -1 : event.key === 'ArrowDown' ? 1 : 0
                  const neighbour = preferences.title[index + delta]
                  if (delta && neighbour) { event.preventDefault(); reorder(part.id, neighbour.id) }
                }}><GripVertical size={18} /></button>
            </li>)}
          </ul>
          <button type="button" className="workspace-tool" onClick={() => change({
            ...preferences, title: DEFAULT_DESKTOP_PREFERENCES.title, restoreSymbols: true,
          })}>{t('desktop.resetDefaults')}</button>
      </section>
  </div>
}
