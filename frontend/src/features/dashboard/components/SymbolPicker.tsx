import { useEffect, useRef, useState } from 'react'
import { Search, X } from 'lucide-react'
import { useI18n } from '../../../i18n/I18nProvider'
import { searchStocks } from '../../../services/api'
import type { WatchlistItem } from '../../../types'
import { parseWorkspaceSymbol, toWorkspaceMarket, type WorkspaceSymbol } from '../workspacePreferences'

const MARKETS = ['CN', 'HK', 'US', 'CRYPTO'] as const

interface Props {
  symbol: WorkspaceSymbol
  watchlist: WatchlistItem[]
  onSelect: (symbol: WorkspaceSymbol) => void
  onClose: () => void
}

export default function SymbolPicker({ symbol, watchlist, onSelect, onClose }: Props) {
  const { t } = useI18n()
  const dialog = useRef<HTMLDialogElement>(null)
  const input = useRef<HTMLInputElement>(null)
  const [market, setMarket] = useState(symbol.market)
  const [query, setQuery] = useState('')
  const [remote, setRemote] = useState<{ query: string; rows: { code: string; name: string; market: string }[] }>()
  const term = query.trim().toUpperCase()
  const direct = parseWorkspaceSymbol(term, market)
  const local = watchlist.filter((item) => toWorkspaceMarket(item.market) === market &&
    (!term || item.code.toUpperCase().includes(term) || item.name.toUpperCase().includes(term)))
  const hits = market === 'CN' && remote?.query === term ? remote.rows : []
  const rows = [...new Map([...local, ...hits].map((item) => [item.code, item])).values()]
  if (direct && !rows.some((item) => item.code === direct.code)) {
    rows.push({ code: direct.code, market: direct.market, name: t('workspace.openTicker') })
  }

  useEffect(() => {
    dialog.current?.showModal()
    input.current?.focus()
  }, [])

  useEffect(() => {
    if (market !== 'CN' || !term || direct?.expression || term.includes(':')) return
    let active = true
    const timer = setTimeout(async () => {
      const rows = await searchStocks(term).catch(() => [])
      if (active) setRemote({ query: term, rows })
    }, 230)
    return () => { active = false; clearTimeout(timer) }
  }, [market, term, direct?.expression])

  const choose = (selected: WorkspaceSymbol) => {
    onSelect(selected)
    onClose()
  }

  return (
    <dialog ref={dialog} className="workspace-symbol-dialog" onCancel={onClose} onClick={(event) => {
      if (event.target === event.currentTarget) {
        const box = event.currentTarget.getBoundingClientRect()
        if (event.clientX < box.left || event.clientX > box.right || event.clientY < box.top || event.clientY > box.bottom) onClose()
      }
    }} aria-labelledby="workspace-search-title">
      <header>
        <h2 id="workspace-search-title">{t('workspace.symbolSearch')}</h2>
        <button type="button" className="workspace-tool" aria-label={t('workspace.close')} onClick={onClose}><X size={19} /></button>
      </header>
      <form onSubmit={(event) => {
        event.preventDefault()
        const selected = direct ?? (rows.length === 1 ? { market, code: rows[0].code } : null)
        if (selected) choose(selected)
      }}>
        <Search size={18} aria-hidden="true" />
        <input ref={input} value={query} onChange={(event) => setQuery(event.target.value)} autoComplete="off"
          aria-label={t('workspace.symbolSearch')} placeholder={t('workspace.searchPlaceholder')} />
      </form>
      <div className="workspace-dialog-markets">
        <div className="terminal-segmented">
          {MARKETS.map((item) => <button key={item} type="button" aria-pressed={market === item}
            onClick={() => setMarket(item)}>{t(`workspace.market.${item}`)}</button>)}
        </div>
      </div>
      <p className="workspace-symbol-hint">{t('workspace.seriesHint')}</p>
      <div className="workspace-symbol-results">
        {rows.map((row) => (
          <button key={row.code} type="button" onClick={() => choose(direct?.code === row.code ? direct : { market, code: row.code })}>
            <strong>{row.code}</strong><span>{row.name}</span><small>{row.market}</small>
          </button>
        ))}
        {!rows.length && <p>{t(market === 'CN' ? 'workspace.searchHint' : 'workspace.foreignSearchHint')}</p>}
      </div>
    </dialog>
  )
}
