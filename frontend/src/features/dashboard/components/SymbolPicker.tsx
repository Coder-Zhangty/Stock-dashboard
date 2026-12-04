import { useEffect, useId, useRef, useState, type KeyboardEvent } from 'react'
import { ChevronDown, Globe2, Search, X } from 'lucide-react'
import { useI18n } from '../../../i18n/I18nProvider'
import { requestJson } from '../../../services/api'
import type { WatchlistItem } from '../../../types'
import { parseWorkspaceSymbol, toWorkspaceMarket, workspaceSymbolKey, type WorkspaceSymbol } from '../workspacePreferences'
import { FUTU_CODE, FUTU_TYPES, FUTU_VENUES, MACRO_CODE, searchKindMatches, viewForFutu, type FutuSearchRow } from '../futuSymbols'
import type { ArtworkHint } from '../instrumentArtwork'
import { rememberSymbolIdentity } from '../useSymbolIdentity'
import InstrumentIcon from './InstrumentIcon'

const MARKETS = ['CN', ...FUTU_VENUES, 'MY', 'CRYPTO'] as const
const TYPES = ['ALL', 'STOCK', 'ETF', 'FUTURE', 'FOREX', 'CRYPTO', 'IDX', 'BOND', 'EC', 'DRVT', 'PREDICTION', 'OTHER'] as const
const VENUE_LABELS: Record<string, [string, string]> = {
  CN: ['中国大陆', 'Mainland China'], HK: ['中国香港', 'Hong Kong'], US: ['美国', 'United States'],
  SH: ['上海证券交易所', 'Shanghai'], SZ: ['深圳证券交易所', 'Shenzhen'], BJ: ['北京证券交易所', 'Beijing'],
  SG: ['新加坡', 'Singapore'], JP: ['日本', 'Japan'], KR: ['韩国', 'South Korea'],
  AU: ['澳大利亚', 'Australia'], CA: ['加拿大', 'Canada'], BMS: ['马来西亚证券', 'Malaysia securities'],
  BMD: ['马来西亚衍生品', 'Malaysia derivatives'], FX: FUTU_TYPES.FOREX, GI: ['全球指数', 'Global indices'],
  CC: ['加密货币（富途）', 'Crypto (Futu)'], CRYPTO: ['加密货币（交易所）', 'Crypto (exchanges)'],
  KS: FUTU_TYPES.PREDICTION, EC: FUTU_TYPES.PREDICTION, BD: FUTU_TYPES.BOND, MY: ['马来西亚', 'Malaysia'],
  FD: ['场外基金', 'Mutual funds'], FT: ['理财产品', 'Wealth products'], FTSN: FUTU_TYPES.OTC_STRUCT_NOTES,
  FTSP: FUTU_TYPES.SECURITY_PORTFOLIO, TFD: FUTU_TYPES.TOKENIZED_FUND,
}
type SearchMarket = 'ALL' | 'CN' | 'HK' | 'US' | 'CRYPTO'
type SearchRow = WorkspaceSymbol & ArtworkHint & { name: string; exchange?: string | null; aliases?: string[] }
const LIMIT = 24
const cache = new Map<string, { rows: SearchRow[]; at: number }>()
const upstreamCache = new Map<string, { rows: FutuSearchRow[]; at: number }>()
const TTL = 60_000

const copy = {
  'zh-CN': { all: '全部', searching: '正在搜索…', empty: '未找到匹配的品种。', unavailable: '品种目录暂不可用。' },
  'en-US': { all: 'All', searching: 'Searching…', empty: 'No matching symbols.', unavailable: 'Symbol catalog unavailable.' },
  'ja-JP': { all: 'すべて', searching: '検索中…', empty: '一致する銘柄がありません。', unavailable: '銘柄カタログを利用できません。' },
  'es-ES': { all: 'Todos', searching: 'Buscando…', empty: 'No se encontraron símbolos.', unavailable: 'Catálogo de símbolos no disponible.' },
}

const normalize = (text: string) => text.normalize('NFKC').trim().replace(/\s+/g, ' ').toLowerCase()
const compact = (value: string) => value.replace(/[\s/_-]+/g, '')
const BASE_MARKETS = ['CN', 'HK', 'US', 'CRYPTO']

function matchRank(row: SearchRow, term: string) {
  const code = row.code.toLowerCase()
  const shortCode = row.market === 'FUTU' ? code.slice(code.indexOf('.') + 1) : code
  const short = row.market === 'HK' ? shortCode.replace(/^0+/, '') : shortCode
  const tickers = [code, short, shortCode].map(compact)
  const ticker = compact(row.market === 'US' ? term.replaceAll('-', '.') : term)
  const components = term.split(/\s+/)
  const names = [row.name, ...(row.aliases ?? [])].map(normalize)
  if (ticker && tickers.includes(ticker)) return 0
  if (names.includes(term)) return 1
  if (ticker && tickers.some((value) => value.startsWith(ticker))) return 2
  if (names.some((name) => name.startsWith(term))) return 3
  if (ticker && tickers.some((value) => value.includes(ticker))) return 4
  if (components.every((part) => names.some((name) => name.includes(part)) || tickers.some((value) => value.includes(part)))) return 5
  return 6
}

function directSymbol(term: string, market: SearchMarket, currentMarket: WorkspaceSymbol['market']) {
  const dot = term.indexOf('.')
  const qualified = dot < 0 ? '' : term.slice(0, dot).toUpperCase() + term.slice(dot)
  if (FUTU_CODE.test(qualified) || MACRO_CODE.test(term.toUpperCase())) return parseWorkspaceSymbol(
    MACRO_CODE.test(term.toUpperCase()) ? term.toUpperCase() : qualified, 'FUTU',
  )
  if (market !== 'ALL') return parseWorkspaceSymbol(term, market)
  const markets = [currentMarket === 'FUTU' ? 'US' : currentMarket, 'CRYPTO', 'CN', 'HK', 'US'] as const
  const parsed = markets.map((candidate) => parseWorkspaceSymbol(term, candidate))
  return parsed.find((candidate) => candidate && !candidate.expression) ?? parsed[0]
}

type Props = {
  symbol: WorkspaceSymbol
  watchlist: WatchlistItem[]
  onClose: () => void
} & ({ onSelect: (symbol: WorkspaceSymbol) => void; onAdd?: never } |
     { onAdd: (row: SearchRow) => void; onSelect?: never })

export default function SymbolPicker({ symbol, watchlist, onSelect, onAdd, onClose }: Props) {
  const { locale, t } = useI18n()
  const text = copy[locale]
  const id = useId()
  const dialog = useRef<HTMLDialogElement>(null)
  const input = useRef<HTMLInputElement>(null)
  const [market, setMarket] = useState('ALL')
  const [kind, setKind] = useState<typeof TYPES[number]>('ALL')
  const [query, setQuery] = useState(onAdd ? '' : symbol.code)
  const [highlighted, setHighlighted] = useState<string>()
  const [response, setResponse] = useState<{ key: string; failed: boolean }>()
  const [upstream, setUpstream] = useState<{ key: string; failed: boolean; status?: number }>()
  const normalized = normalize(query)
  const venuePrefix = /^([a-z]+):([^:()+*]*)$/.exec(normalized)
  const qualified = venuePrefix && MARKETS.some((venue) => venue === venuePrefix[1].toUpperCase()) &&
    (!venuePrefix[2].includes('/') || /^[a-z0-9]{2,12}\/[a-z0-9]{2,8}$/.test(venuePrefix[2])) ? venuePrefix : null
  const selectedVenue = qualified ? qualified[1].toUpperCase() : market
  const searchMarket = (BASE_MARKETS.includes(selectedVenue) ? selectedVenue : 'ALL') as SearchMarket
  const term = qualified ? qualified[2].trim() : normalized
  const pair = /^[a-z0-9]{2,12}\/[a-z0-9]{2,8}$/.test(term)
  const isMarketPair = pair && (['FX', 'CC', 'CRYPTO'].includes(selectedVenue) ||
    /\/(?:usd[ct]?|eur|jpy|gbp|chf|cad|aud|nzd|hkd|cnh|cny|btc|eth)$/.test(term))
  const wantsDirectory = term.length > 0 && term.length <= 80 && !/[()+*]/.test(term) && (!term.includes('/') || pair)
  const specialized = ['DRVT', 'EC', 'PREDICTION'].includes(kind) ? kind : 'ALL'
  const upstreamVenue = specialized === 'ALL' ? 'ALL' : selectedVenue
  const upstreamKey = `${specialized}:${upstreamVenue}:${term}`
  const label = (name: string) => (FUTU_TYPES[name] ?? [name, name])[locale === 'zh-CN' ? 0 : 1]
  const key = `${searchMarket}:${term}`
  const exact = cache.get(key)
  const upstreamExact = upstreamCache.get(upstreamKey)
  const localPending = response?.key !== key && (!exact || Date.now() - exact.at > TTL)
  const upstreamPending = wantsDirectory && upstream?.key !== upstreamKey && (!upstreamExact || Date.now() - upstreamExact.at > TTL)
  const pending = localPending || upstreamPending
  const direct = isMarketPair ? null : directSymbol(query.trim().includes('.') && !qualified ? query.trim() : term, searchMarket, symbol.market)
  const local = watchlist.flatMap((item): SearchRow[] => {
    const itemMarket = item.market === 'CRYPTO' ? 'CRYPTO' : toWorkspaceMarket(item.market)
    const parsed = parseWorkspaceSymbol(item.code, itemMarket)
    return parsed && !parsed.expression ? [{ ...parsed, name: item.name, exchange: item.market,
       venue: parsed.market === 'FUTU' ? parsed.code.split('.')[MACRO_CODE.test(parsed.code) ? 1 : 0] : item.market,
       kind: item.instrument_type, iconUrl: item.icon_url, underlyingCode: item.underlying_code }] : []
  })
  const previouslySeen = term ? [...cache.values()].flatMap((entry) => entry.rows) : cache.get('ALL:')?.rows ?? []
  const matches = new Map<string, { rank: number; row: SearchRow }>()
  const fromFutu = (rows: FutuSearchRow[]) => rows.filter((row) => FUTU_CODE.test(row.code) || MACRO_CODE.test(row.code))
    .map((row): SearchRow => ({
       ...viewForFutu(row), name: (locale === 'zh-CN' ? row.sc_name : row.name) || row.name || row.sc_name || row.code,
       aliases: [row.code, row.name ?? '', row.sc_name ?? '', row.tc_name ?? ''], kind: row.sec_type, venue: row.market ?? row.code.split('.')[0],
       iconUrl: row.icon_url, underlyingCode: row.underlying_code,
    }))
  const remote = fromFutu(upstreamExact?.rows ?? [])
  const cachedRemote = term ? fromFutu([...upstreamCache.values()].flatMap((entry) => entry.rows)) : []
  const providerInfo = new Map([...cachedRemote, ...remote].map((row) => [workspaceSymbolKey(row), row]))
  const collect = (row: SearchRow, upstreamMatch = false) => {
    const venue = row.venue ?? (row.market === 'CN' ? row.exchange : row.market)
    if (selectedVenue !== 'ALL' && selectedVenue !== venue && selectedVenue !== row.market &&
        !(selectedVenue === 'CN' && ['SH', 'SZ', 'BJ'].includes(venue ?? '')) &&
        !(selectedVenue === 'MY' && ['BMS', 'BMD'].includes(venue ?? ''))) return
    const rowKey = workspaceSymbolKey(row)
    const provider = providerInfo.get(rowKey)
    const rowType = provider?.kind || row.kind || (row.market === 'CRYPTO' ? 'CRYPTO' : row.market === 'FUTU' ? 'OTHER' : 'STOCK')
    if (!searchKindMatches(kind, rowType)) return
    const rank = term ? matchRank(row, term) : 0
    const previous = matches.get(rowKey)
    if (rank >= 6 && !upstreamMatch) return
    if (!previous || rank < previous.rank || !previous.row.kind && row.kind) {
      matches.set(rowKey, { row: { ...row, kind: provider?.kind ?? row.kind ?? previous?.row.kind, exchange: row.exchange ?? previous?.row.exchange,
        iconUrl: row.iconUrl ?? provider?.iconUrl, underlyingCode: row.underlyingCode ?? provider?.underlyingCode }, rank })
    } else if (!previous.row.exchange && row.exchange) {
      previous.row.exchange = row.exchange
    }
  }
  remote.forEach((row) => collect(row, true))
  for (const row of [...(term ? exact?.rows ?? [] : local), ...(term ? local : exact?.rows ?? []), ...previouslySeen, ...cachedRemote]) collect(row)
  const suggestions = [...matches.values()].sort((a, b) => a.rank - b.rank).map(({ row }) => row)
    .slice(0, LIMIT)
  const rows = [...suggestions]
  const showDirect = direct && kind === 'ALL' && (direct.expression || qualified || (!suggestions.length && !pending))
  if (!onAdd && showDirect && !rows.some((row) => workspaceSymbolKey(row) === workspaceSymbolKey(direct))) {
    rows.push({ ...direct, name: t('workspace.openTicker') })
  }
  const active = rows.findIndex((row) => workspaceSymbolKey(row) === highlighted)
  const activeIndex = active >= 0 ? active : term && rows.length ? 0 : -1

  useEffect(() => {
    const node = dialog.current
    node?.showModal()
    input.current?.focus()
    input.current?.select()
    return () => node?.close()
  }, [])

  useEffect(() => {
    const cached = cache.get(key)
    if (cached && Date.now() - cached.at <= TTL) return
    const controller = new AbortController()
    const params = new URLSearchParams({ q: term, market: searchMarket, limit: String(LIMIT) })
    let timer: ReturnType<typeof setTimeout>
    const search = async (retry = false) => {
      try {
        const found = await requestJson<SearchRow[]>(`/api/market/symbols?${params}`, {
          signal: controller.signal, cache: 'no-store',
        })
        if (controller.signal.aborted) return
        if (found.length) {
          cache.delete(key)
          cache.set(key, { rows: found, at: Date.now() })
          if (cache.size > 48) cache.delete(cache.keys().next().value!)
        } else if (term && !retry) {
          // A cold upstream catalog can still be loading after the first response.
          timer = setTimeout(() => { void search(true) }, 1_500)
        }
        setResponse({ key, failed: false })
      } catch {
        if (!controller.signal.aborted) setResponse({ key, failed: true })
      }
    }
    timer = setTimeout(() => { void search() }, term ? 80 : 0)
    return () => { controller.abort(); clearTimeout(timer) }
  }, [key, searchMarket, term])

  useEffect(() => {
    if (!wantsDirectory) return
    if (upstreamExact && Date.now() - upstreamExact.at <= TTL) return
    const controller = new AbortController()
    const query = new URLSearchParams({ q: term })
    if (specialized !== 'ALL') {
      query.set('kind', specialized)
      query.set('venue', upstreamVenue)
    }
    const timer = setTimeout(() => {
      void requestJson<FutuSearchRow[]>(`/api/v1/market/futu/search?${query}`, { signal: controller.signal, cache: 'no-store' })
        .then((rows) => {
          if (controller.signal.aborted) return
          upstreamCache.delete(upstreamKey)
          upstreamCache.set(upstreamKey, { rows, at: Date.now() })
          if (upstreamCache.size > 24) upstreamCache.delete(upstreamCache.keys().next().value!)
          setUpstream({ key: upstreamKey, failed: false })
        })
        .catch((cause: { status?: number } | undefined) => {
          if (!controller.signal.aborted) setUpstream({ key: upstreamKey, failed: true, status: cause?.status })
        })
    }, 220)
    return () => { clearTimeout(timer); controller.abort() }
  }, [upstreamKey, specialized, upstreamVenue, term, wantsDirectory])

  useEffect(() => {
    if (activeIndex >= 0) document.getElementById(`${id}-option-${activeIndex}`)?.scrollIntoView?.({ block: 'nearest' })
  }, [activeIndex, id])

  const choose = (row: SearchRow) => {
    const { code, market, expression } = row
    if (!expression && (row.iconUrl || row.underlyingCode)) rememberSymbolIdentity({
      ...row, exchange: row.exchange ?? row.venue,
    })
    if (onAdd) onAdd(row)
    else onSelect?.(expression ? { code, market, expression } : { code, market })
    onClose()
  }

  const onInputKeyDown = (event: KeyboardEvent<HTMLInputElement>) => {
    if (event.nativeEvent.isComposing || event.keyCode === 229) return
    if (event.key === 'Enter' && activeIndex >= 0) {
      event.preventDefault()
      choose(rows[activeIndex])
    }
    if ((event.key === 'ArrowDown' || event.key === 'ArrowUp') && rows.length) {
      event.preventDefault()
      const direction = event.key === 'ArrowDown' ? 1 : -1
      const next = activeIndex < 0 ? (direction > 0 ? 0 : rows.length - 1) : (activeIndex + direction + rows.length) % rows.length
      setHighlighted(workspaceSymbolKey(rows[next]))
    }
  }

  return (
    <dialog ref={dialog} className="workspace-symbol-dialog" onCancel={onClose} onClick={(event) => {
      if (event.target === event.currentTarget) {
        const box = event.currentTarget.getBoundingClientRect()
        if (event.clientX < box.left || event.clientX > box.right || event.clientY < box.top || event.clientY > box.bottom) onClose()
      }
    }} aria-labelledby={`${id}-title`}>
      <h2 className="sr-only" id={`${id}-title`}>{t(onAdd ? 'workspace.watchlistAddSymbol' : 'workspace.symbolSearch')}</h2>
      <form onSubmit={(event) => event.preventDefault()}>
        <Search size={18} aria-hidden="true" />
        <input ref={input} value={query} maxLength={160} autoComplete="off" role="combobox" aria-autocomplete="list"
          aria-expanded={Boolean(rows.length)} aria-controls={`${id}-results`}
          aria-activedescendant={activeIndex >= 0 ? `${id}-option-${activeIndex}` : undefined}
          onKeyDown={onInputKeyDown} onChange={(event) => {
            setQuery(event.target.value)
            setHighlighted(undefined)
          }}
          aria-label={t('workspace.symbolSearch')} placeholder={t('workspace.searchPlaceholder')} />
        {query && <button type="button" className="workspace-tool" onClick={() => {
          setQuery(''); setHighlighted(undefined); input.current?.focus()
        }}>{locale === 'zh-CN' ? '清除' : 'Clear'}</button>}
        <button type="button" className="workspace-tool" aria-label={t('workspace.close')} onClick={onClose}><X size={18} /></button>
      </form>
      <div className="workspace-dialog-markets">
        <div className="workspace-symbol-filters">
        {kind === 'ALL' ? <>
          <div className="workspace-symbol-kinds">
            {TYPES.slice(0, 7).map((item) => <button key={item} type="button" aria-pressed={kind === item}
              onClick={() => { setKind(item); setHighlighted(undefined); input.current?.focus() }}>{label(item)}</button>)}
          </div>
          <details className="workspace-menu workspace-symbol-more">
            <summary className="workspace-tool">{locale === 'zh-CN' ? '更多' : 'More'} <ChevronDown size={13} /></summary>
            <div className="workspace-menu-content">
              {TYPES.slice(7).map((item) => <button key={item} className="workspace-tool" type="button" onClick={() => {
                setKind(item); setHighlighted(undefined); input.current?.focus()
              }}>{label(item)}</button>)}
            </div>
          </details>
        </> : <button type="button" className="workspace-symbol-active-kind" onClick={() => {
          setKind('ALL'); setMarket('ALL'); setHighlighted(undefined); input.current?.focus()
        }} aria-label={`${label(kind)} · ${label('ALL')}`}>{label(kind)} <X size={13} /></button>}
        {kind !== 'ALL' &&
          <label className="workspace-symbol-venue">
            <Globe2 size={15} aria-hidden="true" />
            <select aria-label={locale === 'zh-CN' ? '行情来源' : 'Source'} value={selectedVenue} onChange={(event) => {
              setMarket(event.target.value)
              if (qualified) setQuery(qualified[2].trim())
              setHighlighted(undefined)
            }}>
              <option value="ALL">{locale === 'zh-CN' ? '所有国家/地区' : 'All countries / regions'}</option>
              {MARKETS.map((item) =>
                <option key={item} value={item}>{(VENUE_LABELS[item] ?? FUTU_TYPES[item] ?? [item, item])[locale === 'zh-CN' ? 0 : 1]}</option>)}
            </select>
          </label>}
        </div>
        {kind === 'ALL' && selectedVenue !== 'ALL' && <button className="workspace-symbol-active-kind" type="button" onClick={() => {
          setMarket('ALL')
          if (qualified) setQuery(qualified[2].trim())
        }}>{(VENUE_LABELS[selectedVenue] ?? [selectedVenue, selectedVenue])[locale === 'zh-CN' ? 0 : 1]} <X size={13} /></button>}
      </div>
      {!onAdd && <p className="workspace-symbol-hint">{t('workspace.seriesHint')}</p>}
      {!suggestions.length && !direct?.expression && <p className="workspace-symbol-hint" role="status">
        {pending ? text.searching : upstream?.key === upstreamKey && upstream.status === 403
          ? (locale === 'zh-CN' ? '富途未授权该品种目录。' : 'Futu has not granted access to this instrument catalog.')
          : response?.key === key && response.failed || upstream?.key === upstreamKey && upstream.failed ? text.unavailable : text.empty}
      </p>}
      <div className="workspace-symbol-results" id={`${id}-results`} role="listbox" aria-label={t('workspace.symbolSearch')}>
        {rows.map((row, index) => (
          <button key={workspaceSymbolKey(row)} id={`${id}-option-${index}`} type="button" role="option"
            tabIndex={-1} aria-selected={index === activeIndex}
             aria-label={`${row.code} ${row.name} ${row.exchange || row.venue || row.market}`} onClick={() => choose(row)}
            onPointerMove={() => setHighlighted(workspaceSymbolKey(row))}
            style={index === activeIndex ? { background: 'rgb(var(--db-accent) / 0.2)' } : undefined}>
              <InstrumentIcon symbol={row} kind={row.kind} venue={row.venue ?? row.exchange ?? undefined}
                iconUrl={row.iconUrl} underlyingCode={row.underlyingCode} size={34} eager={index < 8} />
             <span className="workspace-symbol-name"><strong>{row.market === 'FUTU' ? row.code.slice(row.code.indexOf('.') + 1) : row.code}</strong>
               <span>{row.name}{row.kind && <b>{label(row.kind)}</b>}</span></span>
             <small>{row.exchange || row.venue || row.market}</small>
          </button>
        ))}
      </div>
    </dialog>
  )
}
