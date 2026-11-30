import { useI18n } from '../../i18n/I18nProvider'
import { useAppearance } from '../../contexts/AppearanceContext'
import MarketColorSettings from './MarketColorSettings'

const LOCALES = [
  { id: 'zh-CN', label: '简体中文' },
  { id: 'en-US', label: 'English' },
  { id: 'ja-JP', label: '日本語' },
  { id: 'es-ES', label: 'Español' },
] as const

export default function GeneralTab() {
  const { t, locale, setLocale } = useI18n()
  const { themePreference, setTheme } = useAppearance()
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
    <p className="settings-local-hint">{t('settings.savedLocally')}</p>
  </div>
}
