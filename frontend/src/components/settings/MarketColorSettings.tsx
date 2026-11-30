import { useAppearance, marketColors, MARKET_COLOR_MODES } from '../../contexts/AppearanceContext'
import { useI18n } from '../../i18n/I18nProvider'

export default function MarketColorSettings({ compact = false }: { compact?: boolean }) {
  const { t } = useI18n()
  const { mode, setMode, theme } = useAppearance()
  if (compact) return <label className="workspace-market-colors">
    <span>{t('settings.marketColors')}</span>
    <select value={mode} onChange={(event) => {
      const choice = MARKET_COLOR_MODES.find((value) => value === event.target.value)
      if (choice) setMode(choice)
    }}>
      {MARKET_COLOR_MODES.map((value) => <option key={value} value={value}>{t(`settings.palette.${value}`)}</option>)}
    </select>
  </label>

  return <fieldset className="settings-fieldset">
    <legend>{t('settings.marketColors')}</legend>
    <p>{t('settings.marketColorsHint')}</p>
    <div className="settings-palette-options">
      {MARKET_COLOR_MODES.map((value) => {
        const prices = marketColors(value, theme)
        return <label key={value} className="settings-palette-option" data-selected={mode === value}>
          <input type="radio" name="market-colors" checked={mode === value} onChange={() => setMode(value)} />
          <span>{t(`settings.palette.${value}`)}</span>
          <span className="settings-samples" aria-hidden="true">
            <b style={{ color: prices.up }}>▲ +2.4%</b><b style={{ color: prices.down }}>▼ −1.6%</b>
          </span>
        </label>
      })}
    </div>
  </fieldset>
}
