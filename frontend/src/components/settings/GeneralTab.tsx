import { useState } from 'react'
import { useI18n } from '../../i18n/I18nProvider'
import { useAppearance } from '../../contexts/AppearanceContext'
import { TIMEFRAMES, type ChartPeriod } from '../../features/dashboard/chartPeriods'
import MarketColorSettings from './MarketColorSettings'
import { chartDefaults, saveChartDefaults, shortcuts } from './terminalPreferences'

const LOCALES = [
  { id: 'zh-CN', label: '简体中文' },
  { id: 'en-US', label: 'English' },
  { id: 'ja-JP', label: '日本語' },
  { id: 'es-ES', label: 'Español' },
] as const

export default function GeneralTab() {
  const { t, locale, setLocale } = useI18n()
  const { themePreference, setTheme } = useAppearance()
  const [chart, setChart] = useState(chartDefaults)
  const [error, setError] = useState(false)
  const zh = locale.startsWith('zh')
  function update(next: typeof chart) {
    try { saveChartDefaults(next); setChart(next); setError(false) } catch { setError(true) }
  }
  return <div className="settings-stack">
    <section className="settings-section settings-display">
      <label>{t('settings.general.theme')}<select value={themePreference} onChange={(event) => {
        const value = event.target.value
        if (value === 'system' || value === 'light' || value === 'dark') setTheme(value)
      }}>
        {(['system', 'light', 'dark'] as const).map((value) => <option key={value} value={value}>{t(`desktop.theme.${value}`)}</option>)}
      </select></label>
      <label>{t('settings.general.language')}<select value={locale} onChange={(event) => {
        const choice = LOCALES.find(({ id }) => id === event.target.value)
        if (choice) setLocale(choice.id)
      }}>{LOCALES.map(({ id, label }) => <option key={id} value={id}>{label}</option>)}</select></label>
    </section>
    <MarketColorSettings />
    <section className="settings-section settings-display">
      <h3>{zh ? '图表默认值与快捷键' : 'Chart defaults and shortcuts'}</h3>
      <label>{zh ? 'K 线默认周期' : 'Default chart interval'}<select value={chart.period} onChange={(event) =>
        update({ ...chart, period: event.target.value as ChartPeriod })}>
        {Object.entries(TIMEFRAMES).map(([period, label]) => <option value={period} key={period}>{label}</option>)}
      </select></label>
      {([['research', '个股 F10', 'Company F10'], ['institutional', '机构投研', 'Institutional research'], ['symbol', '查找标的', 'Symbol search'],
        ['indicators', '技术指标', 'Indicators'], ['settings', '打开全局设置', 'Open global settings']] as const).map(([id, cn, en]) =>
          <label key={id}>{zh ? cn : en}<select value={chart.shortcuts[id]} onChange={(event) =>
            update({ ...chart, shortcuts: { ...chart.shortcuts, [id]: event.target.value } })}>
            {shortcuts[id].map((key) => <option key={key} value={key}>{key === 'off' ? (zh ? '关闭' : 'Off')
              : key.replace('Mod', window.electronAPI?.platform === 'darwin' || /Mac/i.test(navigator.platform) ? '⌘' : 'Ctrl')}</option>)}
          </select></label>)}
      <p>{zh ? '默认周期用于新图表，已保存布局保留原周期。' : 'The default applies to new charts. Saved layouts keep their intervals.'}</p>
      {error && <p role="alert" className="settings-error">{zh ? '无法写入本机存储' : 'This device could not save the preference'}</p>}
    </section>
    <p className="settings-local-hint">{t('settings.savedLocally')}</p>
  </div>
}
