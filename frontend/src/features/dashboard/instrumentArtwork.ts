import type { WorkspaceSymbol } from './workspacePreferences'
import { MACRO_CODE, futuCode } from './futuSymbols'

export type ArtworkHint = { kind?: string; venue?: string; iconUrl?: string; underlyingCode?: string }
type Image = { url: string; role: 'logo' | 'underlying' | 'market' | 'currency' }
type Artwork = { primary?: Image[]; fallback?: Image[]; kind: string }

const REGIONS: Record<string, string> = {
  CN: 'cn', SH: 'cn', SZ: 'cn', BJ: 'cn', HK: 'hk', US: 'us', JP: 'jp', SG: 'sg',
  CA: 'ca', AU: 'au', KR: 'kr', BMS: 'my', BMD: 'my', MY: 'my',
}
const CURRENCIES: Record<string, string> = {
  USD: 'us', EUR: 'eu', JPY: 'jp', GBP: 'gb', CHF: 'ch', CAD: 'ca', AUD: 'au', NZD: 'nz',
  HKD: 'hk', CNY: 'cn', CNH: 'cn', SGD: 'sg', KRW: 'kr', MYR: 'my', THB: 'th', IDR: 'id',
  TWD: 'tw', INR: 'in', MXN: 'mx', BRL: 'br', CLP: 'cl', COP: 'co', ARS: 'ar', ZAR: 'za',
  SEK: 'se', NOK: 'no', DKK: 'dk', PLN: 'pl', CZK: 'cz', HUF: 'hu', TRY: 'tr', ILS: 'il',
  AED: 'ae', SAR: 'sa', QAR: 'qa', EGP: 'eg', RUB: 'ru', PHP: 'ph', VND: 'vn',
  ISK: 'is', KWD: 'kw', BHD: 'bh', OMR: 'om', PKR: 'pk', RON: 'ro',
}
const VENUE_SUFFIX: Record<string, string> = {
  SH: 'SS', SZ: 'SZ', BJ: 'BJ', HK: 'HK', JP: 'T', SG: 'SI', KR: 'KS', AU: 'AX', CA: 'TO', BMS: 'KL',
}
const INDEX_LOGOS: Record<string, string> = {
  'US.GSPC': 's-and-p-500', 'US.SPX': 's-and-p-500', 'US.INX': 's-and-p-500',
  'US.IXIC': 'nasdaq-composite', 'US.NDX': 'nasdaq-100', 'US.DJI': 'dow-30',
  'US.RUT': 'russell-2000', 'HK.800000': 'hang-seng', 'HK.HSI': 'hang-seng', 'HK.800100': 'hang-seng-china-enterprises',
  'JP.N225': 'nikkei-225', 'JP.NI225': 'nikkei-225', 'GI.GDAXI': 'dax',
}
const FUTURES_LOGOS: Record<string, string> = {
  'HK.HSI': 'indices/hang-seng', 'HK.MHI': 'indices/hang-seng', 'HK.HHI': 'indices/hang-seng-china-enterprises',
  'US.ES': 'indices/s-and-p-500', 'US.MES': 'indices/s-and-p-500', 'US.NQ': 'indices/nasdaq-100',
  'US.MNQ': 'indices/nasdaq-100', 'US.YM': 'indices/dow-30', 'US.MYM': 'indices/dow-30', 'US.RTY': 'indices/russell-2000',
  'US.GC': 'metal/gold', 'US.MGC': 'metal/gold', 'US.SI': 'metal/silver', 'US.NG': 'natural-gas',
  'US.CL': 'crude-oil', 'US.MCL': 'crude-oil', 'US.RB': 'gasoline', 'US.HG': 'metal/copper',
  'US.PL': 'metal/platinum', 'US.PA': 'metal/palladium', 'US.ZC': 'corn', 'US.ZW': 'wheat', 'US.ZS': 'soybean',
  'US.KC': 'coffee', 'US.CC': 'cocoa', 'US.SB': 'sugar', 'US.CT': 'cotton', 'US.LE': 'live-cattle',
}
const SPECIAL_KINDS: Record<string, string> = {
  FX: 'FOREX', CC: 'CRYPTO', CRYPTO: 'CRYPTO', GI: 'IDX', BD: 'BOND', KS: 'PREDICTION', EC: 'PREDICTION',
  FD: 'ETF', FT: 'ETF', FTSN: 'OTC_STRUCT_NOTES', FTSP: 'SECURITY_PORTFOLIO', TFD: 'ETF',
}
const STANDALONE_STABLECOINS = new Set(['USDT', 'USDC', 'PYUSD', 'FDUSD', 'TUSD', 'BUSD', 'GUSD', 'USDP', 'USDD', 'USDE'])

function flag(country: string, role: Image['role']): Image {
  // The bundled Flagcdn images also work when third-party images are blocked.
  return { url: `/market-flags/${country}.png`, role }
}

function exchangeLogo(path: string, role: Image['role'] = 'logo'): Image[] {
  return [{ url: `https://s3-symbol-logo.tradingview.com/${path}.svg`, role }]
}

function listingLogo(venue: string, ticker: string, role: Image['role'] = 'logo'): Image[] | undefined {
  if (!/^[A-Z0-9][A-Z0-9.-]{0,19}$/.test(ticker)) return undefined
  const suffix = VENUE_SUFFIX[venue]
  if (venue !== 'US' && !suffix) return undefined
  const listing = venue === 'HK' && /^\d{5}$/.test(ticker) ? ticker.replace(/^0(?=\d{4}$)/, '') : ticker.replaceAll('.', '-')
  return [{ url: `https://financialmodelingprep.com/image-stock/${listing}${suffix ? `.${suffix}` : ''}.png`, role }]
}

function eventArtwork(url?: string): Image[] | undefined {
  const asset = url && /^https:\/\/foss-quote-hk\.futustatic\.com(\/\d{1,12}\/prod\/event_contract\/event\/image_url\/[A-Za-z0-9_-]{1,120}\.(?:webp|png|jpe?g)(?:\?t=\d{1,20})?)$/.exec(url)?.[1]
  return asset ? [{ url: `/api/v1/market/futu/event-image?${new URLSearchParams({ asset })}`, role: 'logo' }] : undefined
}

export function instrumentArtwork(symbol: WorkspaceSymbol, hint: ArtworkHint = {}): Artwork {
  if (symbol.expression) return { kind: 'EXPRESSION' }
  const qualified = futuCode(symbol)
  const prefix = qualified?.split('.')[0]
  const venue = symbol.market === 'CN' && /^(?:SH|SZ|BJ)$/.test(hint.venue ?? '') ? hint.venue! : prefix ?? symbol.market
  const ticker = (prefix ? qualified!.slice(prefix.length + 1) : symbol.code).toUpperCase()
  const indexTicker = ticker.replace(/^[.^]/, '')
  const macro = MACRO_CODE.test(symbol.code)
  const region = macro ? symbol.code.split('.')[1] : REGIONS[hint.venue ?? ''] ? hint.venue! : venue
  const fallback = REGIONS[region] ? [flag(REGIONS[region], 'market')] : undefined
  const option = venue === 'US' ? /^([A-Z][A-Z0-9.]{0,7})\d{6}[CP]\d{1,9}$/.exec(ticker) : null
  const future = symbol.market === 'FUTU' && /^(?:US|HK|JP|SG|BMD)$/.test(venue)
    ? /^((?:[A-Z]|[0-9][A-Z])[A-Z0-9]*?)(?:MAIN|CONT|NEXT|CURRENT|\d{4}|[FGHJKMNQUVXZ]\d{1,2})$/.exec(ticker) : null
  const index = INDEX_LOGOS[`${venue}.${indexTicker}`]
  const type = macro ? 'EC' : SPECIAL_KINDS[venue] || hint.kind ||
    (option ? 'DRVT' : future ? 'FUTURE' : index || /^[.^]/.test(ticker) ? 'IDX' : 'STOCK')

  switch (type) {
    case 'EC':
      return { primary: fallback, kind: type }
    case 'PREDICTION':
      return { primary: eventArtwork(hint.iconUrl), fallback, kind: type }
    case 'FOREX': {
      const pair = ticker.replace(/[/_-]/g, '')
      const left = CURRENCIES[pair.slice(0, 3)], right = CURRENCIES[pair.slice(3)]
      const metal = { XAU: 'metal/gold', XAG: 'metal/silver' }[pair.slice(0, 3) as 'XAU' | 'XAG']
      if (left && right) return { primary: [flag(left, 'currency'), flag(right, 'currency')], kind: type }
      if (metal && right) return { primary: [...exchangeLogo(metal, 'underlying'), flag(right, 'currency')], kind: type }
      return { fallback, kind: type }
    }
    case 'CRYPTO': {
      const parts = ticker.split(/[-_/]/)
      const token = parts.length === 1 && !STANDALONE_STABLECOINS.has(ticker)
        ? ticker.replace(/(?<=.{2})(?:USDT|USDC|USD|EUR|GBP|HKD)$/, '') : parts[0]
      return { primary: /^[A-Z0-9]{2,16}$/.test(token) ? exchangeLogo(`crypto/XTVC${token}`) : undefined, kind: type }
    }
    case 'IDX': {
      return { primary: index ? exchangeLogo(`indices/${index}`) : undefined, fallback, kind: type }
    }
    case 'FUTURE': {
      const root = future?.[1] ?? ticker
      const logo = FUTURES_LOGOS[`${venue}.${root}`]
      const currency = { M6E: 'eu', '6E': 'eu', '6J': 'jp', '6B': 'gb', '6A': 'au', '6C': 'ca', '6S': 'ch' }[root]
      const primary = logo ? exchangeLogo(logo, 'underlying')
        : currency && venue === 'US' ? [flag(currency, 'currency'), flag('us', 'currency')] : undefined
      return { primary, fallback, kind: type }
    }
    case 'DRVT':
    case 'WARRANT': {
      const owner = /^([A-Z]{2,3})\.([A-Z0-9.-]+)$/.exec(hint.underlyingCode ?? '')
      const ownerVenue = owner?.[1] ?? venue
      const ownerTicker = owner?.[2] ?? option?.[1] ?? ''
      const indexLogo = INDEX_LOGOS[`${ownerVenue}.${ownerTicker.replace(/^\./, '')}`]
      return { primary: indexLogo ? exchangeLogo(`indices/${indexLogo}`, 'underlying')
        : listingLogo(ownerVenue, ownerTicker, 'underlying'), fallback, kind: type }
    }
    case 'STOCK':
    case 'ETF':
    case 'TOKENIZED_FUND':
    case 'WEALTH_MANAGE': {
      const listingMarket = venue === 'CA' && hint.venue === 'TSXV' ? 'TSXV' : venue
      return { primary: listingMarket === 'TSXV' && /^[A-Z0-9][A-Z0-9-]{0,19}$/.test(ticker)
        ? [{ url: `https://financialmodelingprep.com/image-stock/${ticker}.V.png`, role: 'logo' }]
        : listingLogo(venue, ticker), fallback, kind: type }
    }
    default:
      return { fallback, kind: type }
  }
}
