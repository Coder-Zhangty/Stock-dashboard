import { useEffect, useState } from 'react'
import { Settings2, RotateCcw } from 'lucide-react'
import { useI18n } from '../../../i18n/I18nProvider'
import type { IndicatorInput, IndicatorPreference, IndicatorPreferences, ParamValue } from '../../../types/indicator'
import type { Timeframe } from '../chartPeriods'
import { indicatorParams, inputOptions, type useIndicators } from '../useIndicators'

const VALUE_LABELS: Record<string, string> = {
  open: '开盘价', high: '最高价', low: '最低价', close: '收盘价', volume: '成交量', hl2: '高低均价', hlc3: '高低收均价', High: '最高价',
}

const EMPTY: IndicatorPreference = { enabled: false, params: {}, colors: {} }

interface Props {
  engine: ReturnType<typeof useIndicators>
  preferences: IndicatorPreferences
  onChange: (id: string, value: IndicatorPreference) => void
  volume: boolean
  onVolume: (value: boolean) => void
  volumeVisible: boolean
}

export default function IndicatorMenu({ engine, preferences, onChange, volume, onVolume, volumeVisible }: Props) {
  const { t, locale } = useI18n()
  const [open, setOpen] = useState<string | null>(null)
  const { catalog, catalogError, retryCatalog, higher, volumeAvailable, errors, noData } = engine
  return (
    <div className="workspace-menu-content workspace-indicator-menu">
      <label className="workspace-indicator-volume">
        <input type="checkbox" checked={volume && volumeVisible} disabled={!volumeVisible} onChange={(event) => onVolume(event.target.checked)} />
        {t('dashboard.stocklist.volume')}
      </label>
      {!catalog.length && <div className="workspace-indicator-status" role="status">
        {t(catalogError ? 'indicator.catalogError' : 'indicator.loading')}
        {catalogError && <button type="button" className="workspace-tool" onClick={retryCatalog}>{t('workspace.retryDrawings')}</button>}
      </div>}
      {catalog.map((entry) => {
        const id = entry.indicator_id
        const config = preferences[id] ?? EMPTY
        const name = locale === 'zh-CN' ? entry.name : entry.name_en
        const disabled = (entry.needs_volume && !volumeAvailable) || (id === 'confirmed_mtf' && !higher.length)
        const params = indicatorParams(entry, config.params, higher)
        const setParam = (key: string, value: ParamValue) => onChange(id, { ...config, params: { ...config.params, [key]: value } })
        const status = errors.find((error) => error.entry.indicator_id === id)?.message
        const unavailable = noData.some((payload) => payload.indicator_id === id)
        return <div className="workspace-indicator-entry" key={id}>
          <div className="workspace-indicator-row">
            <label>
              <input type="checkbox" checked={Boolean(config.enabled) && !disabled} disabled={disabled}
                onChange={(event) => onChange(id, { ...config, enabled: event.target.checked })} />
              {name}
            </label>
            <span aria-hidden="true">{t(entry.overlay ? 'indicator.main' : 'indicator.sub')}</span>
            <button type="button" className="workspace-tool" aria-label={`${name} · ${t('indicator.settings')}`}
              aria-expanded={open === id} disabled={disabled} onClick={() => setOpen(open === id ? null : id)}>
              <Settings2 size={14} />
            </button>
          </div>
          {open === id && !disabled && <div className="workspace-indicator-inputs">
            {entry.inputs.map((input) => <InputField key={input.id} input={input} higher={higher}
              value={params[input.id]} onChange={(value) => setParam(input.id, value)} />)}
            <div className="workspace-indicator-colors">
              {entry.plots.map((plot) => <label key={plot.id}>
                <span>{plot.title}</span>
                <input type="color" aria-label={`${plot.title} · ${t('indicator.color')}`} value={config.colors?.[plot.id] ?? plot.color}
                  onChange={(event) => onChange(id, { ...config, colors: { ...config.colors, [plot.id]: event.target.value } })} />
              </label>)}
            </div>
            <button type="button" className="workspace-tool" onClick={() => onChange(id, { ...EMPTY, enabled: config.enabled })}>
              <RotateCcw size={13} />{t('indicator.reset')}
            </button>
          </div>}
          {disabled && <p className="workspace-indicator-status">{t(entry.needs_volume ? 'indicator.volumeUnavailable' : 'indicator.timeframeUnavailable')}</p>}
          {status && <p className="workspace-indicator-status" role="status">{status}</p>}
          {unavailable && <p className="workspace-indicator-status" role="status">{t('indicator.warmup')}</p>}
        </div>
      })}
    </div>
  )
}

function InputField({ input, higher, value, onChange }: {
  input: IndicatorInput
  higher: Timeframe[]
  value: ParamValue
  onChange: (value: ParamValue) => void
}) {
  const { locale, t } = useI18n()
  const label = locale === 'zh-CN' ? input.label : input.label_en
  const [draft, setDraft] = useState(String(value))
  useEffect(() => { setDraft(String(value)) }, [value])
  if (input.type === 'bool') {
    return <label><input type="checkbox" checked={value === true} onChange={(event) => onChange(event.target.checked)} />{label}</label>
  }
  if (input.type === 'select' || input.type === 'source') {
    const options = inputOptions(input.id, input.options, higher)
    return <label className="workspace-indicator-field">
      <span>{label}</span>
      <select aria-label={label} value={String(value)} onChange={(event) => onChange(event.target.value)}>
        {options.map((option) => <option key={option} value={option}>{locale === 'zh-CN' ? VALUE_LABELS[option] ?? option : option}</option>)}
      </select>
    </label>
  }
  const bounds = { min: input.min, max: input.max, step: input.step ?? 1 }
  return <div className="workspace-indicator-field workspace-indicator-number">
    <label>
      <span>{label}</span>
      <input type="number" {...bounds} value={draft} onBlur={() => setDraft(String(value))} onChange={(event) => {
        const control = event.currentTarget
        setDraft(control.value)
        if (control.value && control.validity.valid && Number.isFinite(control.valueAsNumber)) onChange(control.valueAsNumber)
      }} />
    </label>
    <input type="range" {...bounds} aria-label={`${label} · ${t('indicator.slider')}`} value={Number(value)}
      onChange={(event) => onChange(event.currentTarget.valueAsNumber)} />
  </div>
}
