import { useEffect, useState } from 'react'
import { useI18n } from '../../../i18n/I18nProvider'
import type { IndicatorInput, ParamValue } from '../../../types/indicator'
import type { Timeframe } from '../chartPeriods'
import { inputOptions } from '../useIndicators'

const VALUE_LABELS: Record<string, string> = {
  open: '开盘价', high: '最高价', low: '最低价', close: '收盘价', volume: '成交量', hl2: '高低均价',
  hlc3: '高低收均价', ohlc4: 'OHLC 均价', High: '最高价', range_position: '标准化区间位置', log_return: '对数收益',
}

export function InputField({ input, higher, value, onChange }: {
  input: IndicatorInput
  higher: Timeframe[]
  value: ParamValue
  onChange: (value: ParamValue) => void
}) {
  const { locale, t } = useI18n()
  const label = locale === 'zh-CN' ? input.label : input.label_en
  const [draft, setDraft] = useState(String(value))
  useEffect(() => { setDraft(String(value)) }, [value])
  if (input.id === 'anchor_seconds') {
    const timestamp = Number(value)
    return <label className="workspace-indicator-field">
      <span>{t('catalog.anchorDate')}</span>
      <input type="datetime-local" value={timestamp ? new Date(timestamp * 1000).toISOString().slice(0, 16) : ''}
        onChange={(event) => {
          const raw = event.currentTarget.value
          if (!raw) onChange(0)
          else {
            const time = Math.floor(Date.parse(`${raw}Z`) / 1000)
            if (Number.isFinite(time) && time >= (input.min ?? 0) && time <= (input.max ?? Infinity)) onChange(time)
          }
        }} />
    </label>
  }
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
