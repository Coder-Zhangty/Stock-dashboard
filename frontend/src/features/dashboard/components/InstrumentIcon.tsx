import { useState } from 'react'
import { Activity, Banknote, Building2, Calculator, ChartCandlestick, CircleDollarSign, Coins, Globe2, Layers3, Ticket } from 'lucide-react'
import { useI18n } from '../../../i18n/I18nProvider'
import { instrumentArtwork, type ArtworkHint } from '../instrumentArtwork'
import type { WorkspaceSymbol } from '../workspacePreferences'
import './instrument-icon.css'

const GLYPHS = {
  CRYPTO: Coins, FOREX: Globe2, IDX: Activity, EC: Activity, DRVT: ChartCandlestick, FUTURE: ChartCandlestick,
  EXPRESSION: Calculator, PREDICTION: Ticket, BOND: Banknote, ETF: Layers3, OTC_STRUCT_NOTES: Banknote, STOCK: Building2,
}
const failedImages = new Map<string, number>()

export default function InstrumentIcon({ symbol, kind, venue, iconUrl, underlyingCode, size = 24, eager = false }: ArtworkHint & {
  symbol: WorkspaceSymbol; size?: number; eager?: boolean
}) {
  const { t } = useI18n()
  const [failure, setFailure] = useState<string>()
  const { primary, fallback, kind: assetKind } = instrumentArtwork(symbol, { kind, venue, iconUrl, underlyingCode })
  const images = [primary, fallback].find((candidate) => candidate?.every(({ url }) => url !== failure && (failedImages.get(url) ?? 0) <= Date.now()))
  const Glyph = GLYPHS[assetKind as keyof typeof GLYPHS] ?? CircleDollarSign
  const role = images?.[0].role ?? 'category'
  return <span className="instrument-icon" aria-hidden="true" data-artwork={role} data-pair={images?.length === 2}
    title={role === 'logo' || role === 'currency' ? undefined : t(`workspace.artwork.${role}`)}
    style={{ width: size, height: size }}>
    <Glyph size={Math.round(size * .62)} strokeWidth={1.65} />
    {images?.map(({ url }) => <img key={url} src={url} alt="" draggable={false} crossOrigin="anonymous"
      referrerPolicy="no-referrer" loading={eager ? 'eager' : 'lazy'} decoding="async"
      onLoad={(event) => { event.currentTarget.dataset.loaded = 'true' }}
      onError={() => {
        failedImages.set(url, Date.now() + 300_000)
        if (failedImages.size > 512) failedImages.delete(failedImages.keys().next().value!)
        setFailure(url)
      }} />)}
  </span>
}
