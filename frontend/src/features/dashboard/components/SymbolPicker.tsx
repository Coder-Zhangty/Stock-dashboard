import { useEffect, useId, useRef, useState, type KeyboardEvent } from 'react'
import { Search, X } from 'lucide-react'
import { useI18n } from '../../../i18n/I18nProvider'
import { requestJson } from '../../../services/api'
import type { WatchlistItem } from '../../../types'
import { parseWorkspaceSymbol, toWorkspaceMarket, workspaceSymbolKey, type WorkspaceSymbol } from '../workspacePreferences'

const MARKETS = ['ALL', 'CN', 'HK', 'US', 'CRYPTO'] as const
type SearchMarket = typeof MARKETS[number]
type SearchRow = WorkspaceSymbol & { name: string; exchange?: string | null; aliases?: string[] }
const LIMIT = 24
const cache = new Map<string, { rows: SearchRow[]; at: number }>()

const copy = {
  'zh-CN': { all: '全部', searching: '正在搜索…', empty: '未找到匹配的品种。', unavailable: '品种目录暂不可用。' },
  'en-US': { all: 'All', searching: 'Searching…', empty: 'No matching symbols.', unavailable: 'Symbol catalog unavailable.' },
  'ja-JP': { all: 'すべて', searching: '検索中…', empty: '一致する銘柄がありません。', unavailable: '銘柄カタログを利用できません。' },
  'es-ES': { all: 'Todos', searching: 'Buscando…', empty: 'No se encontraron símbolos.', unavailable: 'Catálogo de símbolos no disponible.' },
}

const normalize = (text: string) => text.normalize('NFKC').trim().replace(/\s+/g, ' ').toLowerCase()

function matchRank(row: SearchRow, term: string) {
  let code = row.code.toLowerCase()
  let ticker = term
  if (row.market === 'US') ticker = term.replaceAll('-', '.')
  if (row.market === 'CRYPTO') {
    code = code.replaceAll('-', '')
    ticker = term.replace(/[-/]/g, '') || term
  }
  const unpadded = row.market === 'HK' ? code.replace(/^0+/, '') : code
  const names = [row.name, ...(row.aliases ?? [])].map(normalize)
  if (code === ticker || unpadded === ticker) return 0
  if (names.includes(term)) return 1
  if (code.startsWith(ticker) || unpadded.startsWith(ticker)) return 2
  if (names.some((name) => name.startsWith(term))) return 3
  if (code.includes(ticker)) return 4
  if (names.some((name) => name.includes(term))) return 5
  return 6
}

function directSymbol(term: string, market: SearchMarket, currentMarket: WorkspaceSymbol['market']) {
  if (market !== 'ALL') return parseWorkspaceSymbol(term, market)
  const markets = [currentMarket, 'CRYPTO', 'CN', 'HK', 'US'] as const
  const parsed = markets.map((candidate) => parseWorkspaceSymbol(term, candidate))
  return parsed.find((candidate) => candidate && !candidate.expression) ?? parsed[0]
}

interface Props {
  symbol: WorkspaceSymbol
  watchlist: WatchlistItem[]
  onSelect: (symbol: WorkspaceSymbol) => void
  onClose: () => void
}

export default function SymbolPicker({ symbol, watchlist, onSelect, onClose }: Props) {
  const { locale, t } = useI18n()
  const text = copy[locale]
  const id = useId()
  const dialog = useRef<HTMLDialogElement>(null)
  const input = useRef<HTMLInputElement>(null)
  const [market, setMarket] = useState<SearchMarket>('ALL')
  const [query, setQuery] = useState('')
  const [highlighted, setHighlighted] = useState<string>()
  const [response, setResponse] = useState<{ key: string; failed: boolean }>()
  const normalized = normalize(query)
  const qualified = /^(cn|hk|us|crypto):([^:()+*/]*)$/.exec(normalized)
  const searchMarket = qualified ? qualified[1].toUpperCase() as WorkspaceSymbol['market'] : market
  const term = qualified ? qualified[2].trim() : normalized
  const key = `${searchMarket}:${term}`
  const exact = cache.get(key)
  const pending = response?.key !== key && (!exact || Date.now() - exact.at > 60_000)
  const direct = directSymbol(term, searchMarket, symbol.market)
  const local = watchlist.flatMap((item): SearchRow[] => {
    const itemMarket = item.market === 'CRYPTO' ? 'CRYPTO' : toWorkspaceMarket(item.market)
    const parsed = parseWorkspaceSymbol(item.code, itemMarket)
    return parsed && !parsed.expression ? [{ ...parsed, name: item.name, exchange: item.market }] : []
  })
  const previouslySeen = term ? [...cache.values()].flatMap((entry) => entry.rows) : cache.get('ALL:')?.rows ?? []
  const matches = new Map<string, { rank: number; row: SearchRow }>()
  for (const row of [...(term ? exact?.rows ?? [] : local), ...(term ? local : exact?.rows ?? []), ...previouslySeen]) {
    if (searchMarket !== 'ALL' && row.market !== searchMarket) continue
    const rank = term ? matchRank(row, term) : 0
    const rowKey = workspaceSymbolKey(row)
    if (rank < 6 && rank < (matches.get(rowKey)?.rank ?? 6)) matches.set(rowKey, { row, rank })
  }
  const suggestions = [...matches.values()].sort((a, b) => a.rank - b.rank).slice(0, LIMIT).map(({ row }) => row)
  const rows = [...suggestions]
  const showDirect = direct && (direct.expression || qualified || (!suggestions.length && !pending))
  if (showDirect && !rows.some((row) => workspaceSymbolKey(row) === workspaceSymbolKey(direct))) {
    rows.push({ ...direct, name: t('workspace.openTicker') })
  }
  const active = rows.findIndex((row) => workspaceSymbolKey(row) === highlighted)
  const activeIndex = active >= 0 ? active : term && rows.length ? 0 : -1

  useEffect(() => {
    const node = dialog.current
    node?.showModal()
    input.current?.focus()
    return () => node?.close()
  }, [])

  useEffect(() => {
    const cached = cache.get(key)
    if (cached && Date.now() - cached.at <= 60_000) return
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
    if (activeIndex >= 0) document.getElementById(`${id}-option-${activeIndex}`)?.scrollIntoView?.({ block: 'nearest' })
  }, [activeIndex, id])

  const choose = ({ code, market, expression }: WorkspaceSymbol) => {
    onSelect(expression ? { code, market, expression } : { code, market })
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
      <header>
        <h2 id={`${id}-title`}>{t('workspace.symbolSearch')}</h2>
        <button type="button" className="workspace-tool" aria-label={t('workspace.close')} onClick={onClose}><X size={19} /></button>
      </header>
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
      </form>
      <div className="workspace-dialog-markets">
        <div className="terminal-segmented">
          {MARKETS.map((item) => <button key={item} type="button" aria-pressed={searchMarket === item}
            onClick={() => {
              setMarket(item)
              if (qualified) setQuery(qualified[2].trim())
              setHighlighted(undefined)
              input.current?.focus()
            }}>{item === 'ALL' ? text.all : t(`workspace.market.${item}`)}</button>)}
        </div>
      </div>
      <p className="workspace-symbol-hint">{t('workspace.seriesHint')}</p>
      {!suggestions.length && !direct?.expression && <p className="workspace-symbol-hint" role="status">
        {pending ? text.searching : response?.key === key && response.failed ? text.unavailable : text.empty}
      </p>}
      <div className="workspace-symbol-results" id={`${id}-results`} role="listbox" aria-label={t('workspace.symbolSearch')}>
        {rows.map((row, index) => (
          <button key={workspaceSymbolKey(row)} id={`${id}-option-${index}`} type="button" role="option"
            tabIndex={-1} aria-selected={index === activeIndex}
            aria-label={`${row.code} ${row.name} ${row.exchange || row.market}`} onClick={() => choose(row)}
            onPointerMove={() => setHighlighted(workspaceSymbolKey(row))}
            style={index === activeIndex ? { background: 'rgb(var(--db-accent) / 0.2)' } : undefined}>
            <strong>{row.code}</strong><span>{row.name}</span><small>{row.exchange || row.market}</small>
          </button>
        ))}
      </div>
    </dialog>
  )
}
