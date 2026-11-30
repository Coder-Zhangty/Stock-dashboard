import { Eye, EyeOff, ListMinus, X } from 'lucide-react'
import { useI18n } from '../../../i18n/I18nProvider'
import type { IndicatorManifest, IndicatorPreference, IndicatorPreferences } from '../../../types/indicator'
import './active-studies.css'

export default function ActiveStudies({ preferences, catalog, change, removeAll }: {
  preferences: IndicatorPreferences
  catalog: IndicatorManifest[]
  change: (id: string, value: IndicatorPreference | null) => void
  removeAll: () => void
}) {
  const { t, locale } = useI18n()
  const studies = Object.entries(preferences)
  if (!studies.length) return null
  const definitions = new Map(catalog.map((entry) => [entry.indicator_id, entry]))
  function renderStudy([id, value]: [string, IndicatorPreference]) {
    const entry = definitions.get(value.indicatorId ?? id)
    const name = (locale === 'zh-CN' ? entry?.name : entry?.name_en) ?? value.indicatorId ?? id
    const visibility = t(value.enabled ? 'workspace.hideStudy' : 'workspace.showStudy')
    return <div className="active-study" key={id} data-hidden={!value.enabled}>
      <span title={name}>{name}</span>
      <button type="button" aria-label={`${visibility}: ${name}`} title={visibility} onClick={() => change(id, { ...value, enabled: !value.enabled })}>
        {value.enabled ? <Eye size={13} /> : <EyeOff size={13} />}
      </button>
      <button type="button" title={t('workspace.removeStudy')} aria-label={`${t('workspace.removeStudy')}: ${name}`}
        onClick={() => change(id, null)}><X size={13} /></button>
    </div>
  }
  return <div className="active-studies" role="group" aria-label={t('workspace.activeStudies')}>
    {studies.slice(0, 3).map(renderStudy)}
    {studies.length > 1 && <details className="active-study-more">
      <summary title={t('workspace.activeStudies')} aria-label={t('workspace.activeStudies')}><ListMinus size={14} /> {studies.length}</summary>
      <div>
        {studies.slice(3).map(renderStudy)}
        <button type="button" className="active-study-clear" onClick={removeAll}>{t('workspace.removeAllStudies')}</button>
      </div>
    </details>}
  </div>
}
