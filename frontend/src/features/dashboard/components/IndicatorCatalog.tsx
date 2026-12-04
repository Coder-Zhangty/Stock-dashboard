import { useEffect, useMemo, useRef, useState, type KeyboardEvent, type ReactNode } from 'react'
import { BookOpen, ChartNoAxesCombined, Code2, Search, Star, Trash2, X } from 'lucide-react'
import { useCloudWorkspace } from '../../../contexts/CloudWorkspaceContext'
import { useI18n } from '../../../i18n/I18nProvider'
import { indexIndicators, normalizeIndicatorQuery, rankedIndicators } from '../../../lib/indicators/catalogSearch'
import { requestJson, toErrorMessage, WORKSPACE_HEADERS } from '../../../services/api'
import type { IndicatorManifest, IndicatorPreference, IndicatorPreferences } from '../../../types/indicator'
import type { KnowledgeCard } from '../../knowledge/contracts'
import { requestKnowledgeCard } from '../../knowledge/knowledgeApi'
import type { Timeframe } from '../chartPeriods'
import { STUDIO_API, STUDIO_HEADERS, type GeneratedIndicator } from '../useIndicatorStudio'
import { indicatorParams, inputOptions, type useIndicators } from '../useIndicators'
import type { WorkspaceSymbol } from '../workspacePreferences'
import { InputField } from './IndicatorInputField'
import './indicatorCatalog.css'

const FAVORITES = 'trade-dashboard:guest-indicator-favorites'
const DEFAULT_POPULAR = ['tv_supertrend', 'talib_ema', 'boll', 'rsi', 'macd', 'tv_ichimoku', 'tv_squeeze_momentum',
  'chanlun_auto_structure', 'smc_order_blocks', 'smc_fvg', 'tv_wavetrend', 'tv_anchored_vwap', 'tv_pivot_standard', 'fin_pe_ttm']
const TECHNICAL = ['All', 'Trend', 'Momentum', 'Volatility', 'Volume', 'Candlesticks', 'Structure',
  'Strategies', 'Cycles', 'Statistics', 'Price', 'Math']
const FINANCIAL = ['All', 'Valuation', 'Profitability', 'Growth', 'Cash Flow', 'Balance Sheet']
const ROW_HEIGHT = 49
const INSTANCE_COLORS = ['#efa86d', '#60cdb2', '#df89a4', '#c2a2fd', '#b5cb81']

type Tab = 'Favorites' | 'Technicals' | 'Financials' | 'My Scripts' | 'Popular' | 'Macro & EDB' | 'Sentiment'
type Props = {
  engine: ReturnType<typeof useIndicators>
  preferences: IndicatorPreferences
  onChange: (id: string, value: IndicatorPreference | null) => void
  close: () => void
  pane: number
  showVolume?: boolean
  onVolume?: (value: boolean) => void
  openKnowledge?: (card: string) => void
  script?: { symbol: WorkspaceSymbol; timeframe: Timeframe; onSaved: (script: GeneratedIndicator) => void; openStudio?: () => void }
}

function readFavorites() {
  try {
    const value: unknown = JSON.parse(localStorage.getItem(FAVORITES) ?? '[]')
    return Array.isArray(value) ? value.filter((item): item is string => typeof item === 'string') : []
  } catch { return [] }
}

function highlight(label: string, query: string): ReactNode {
  const term = query.trim()
  if (!term || !normalizeIndicatorQuery(term)) return label
  const i = label.toLocaleLowerCase().indexOf(term.toLocaleLowerCase())
  if (i >= 0) return <>{label.slice(0, i)}<mark>{label.slice(i, i + term.length)}</mark>{label.slice(i + term.length)}</>
  const plain = normalizeIndicatorQuery(term)
  if (plain.length < 2) return label
  const points = new Set<number>()
  const characters = [...label]
  let tail = 0
  for (const character of plain) {
    while (tail < characters.length && normalizeIndicatorQuery(characters[tail]) !== character) tail++
    if (tail >= characters.length) return label
    points.add(tail++)
  }
  const positions = [...points]
  if (tail - positions[0] > plain.length + 5) return label
  return characters.map((character, key) => points.has(key) ? <mark key={key}>{character}</mark> : character)
}

function PlotPreview({ entry }: { entry: IndicatorManifest }) {
  const types = new Set(entry.plots.map((plot) => plot.type))
  const color = entry.plots[0]?.color ?? '#812cf0'
  return <svg viewBox="0 0 180 76" aria-hidden="true" className="catalog-style-preview">
    <path d="M0 20 H180 M0 38 H180 M0 56 H180 M30 0 V76 M70 0 V76 M110 0 V76 M150 0 V76" stroke="var(--catalog-line)" />
    {entry.overlay && [43, 31, 53, 41, 27, 40, 18, 29, 14].map((point, i) => {
      const x = 13 + i * 19
      const direction = i % 3 === 1 ? 'var(--workspace-down, #e87c8e)' : 'var(--workspace-up, #56b9aa)'
      return <g key={x} stroke={direction}>
        <line x1={x} x2={x} y1={point - 7} y2={point + 17} /><rect x={x - 3} y={point} width={6} height={9} fill={direction} />
      </g>
    })}
    {types.has('zones') && <><rect x="42" y="40" width="101" height="15" fill={`${color}38`} stroke={color} />
      <rect x="70" y="20" width="83" height="12" fill="#dd82962d" stroke="#dd8296" /></>}
    {types.has('segments') && <path d="M8 55 L36 29 66 56 95 21 127 46 159 13" stroke={color} fill="none" strokeWidth="2" />}
    {types.has('band') && <path d="M0 37 Q30 15 60 31 T120 23 T180 12 L180 37 Q150 47 120 48 T60 56 T0 62Z" fill={`${color}38`} stroke={color} />}
    {types.has('histogram') && [7, 10, -8, -20, -10, 14, 24, 16, 9, -8].map((height, i) =>
      <rect key={i} x={4 + 18 * i} y={height > 0 ? 38 - height : 38} width="10" height={Math.abs(height)}
        fill={height > 0 ? color : '#dc8196'} />)}
    {types.has('line') || types.has('area') ? <path d="M0 56 Q26 39 40 50 T83 37 T123 30 T180 17"
      stroke={color} strokeWidth="2" fill={types.has('area') ? `${color}37` : 'none'} /> : null}
    {types.has('marker') && <><path d="m53 68 5-8 5 8" fill="#57c3a8" /><path d="m136 11 5 8 5-8" fill="#d87b9b" /></>}
  </svg>
}

function CatalogExplanation({ entry, cards, higher }: {
  entry: IndicatorManifest
  cards: Map<string, KnowledgeCard>
  higher: Timeframe[]
}) {
  const { locale, t } = useI18n()
  const zh = locale.startsWith('zh')
  const id = entry.indicator_id
  const [card, setCard] = useState(() => cards.get(id))
  const spec = card?.quant_rag_spec
  const interpretation = card?.intuitive_guide.why_it_works
  const description = (zh ? entry.description : entry.description_en) || entry.description
  const defaults = indicatorParams(entry, undefined, higher)

  useEffect(() => {
    if (cards.has(id) || id.startsWith('ai_')) return
    const controller = new AbortController()
    const timer = window.setTimeout(() => {
      void requestKnowledgeCard(id, controller.signal).then((result) => {
        if (controller.signal.aborted) return
        cards.set(id, result)
        setCard(result)
      }).catch(() => { /* Manifest documentation remains available. */ })
    }, 150)
    return () => { window.clearTimeout(timer); controller.abort() }
  }, [cards, id])

  return <div className="catalog-explanation">
    {(interpretation || description) && <section>
      <h4>{zh ? '指标解读' : 'Interpretation'}</h4>
      {description && (!interpretation || !zh) && <p>{description}</p>}
      {interpretation && interpretation !== description && <p>{interpretation}</p>}
      {spec?.entry_and_stop.entry_trigger && <p>{spec.entry_and_stop.entry_trigger}</p>}
      {spec?.synergy_indicators.map((item) => <p key={item}>{item}</p>)}
    </section>}
    {spec?.formula && <section>
      <h4>{t('knowledge.rules')}</h4>
      <p>{spec.formula}</p>
    </section>}
    {entry.inputs.length > 0 && <section>
      <h4>{t('catalog.parameters')}</h4>
      <dl>{entry.inputs.map((input) => {
        const options = inputOptions(input.id, input.options, higher)
        const range = input.min != null && input.max != null ? `${input.min}–${input.max}` : undefined
        return <div key={input.id}>
          <dt>{zh ? input.label : input.label_en}</dt>
          <dd><strong>{String(defaults[input.id])}</strong>
            {range && <small>{zh ? '范围：' : 'Range: '}{range}</small>}
            {!!options.length && <small>{options.join(' / ')}</small>}
          </dd>
        </div>
      })}</dl>
    </section>}
    {spec && (spec.entry_and_stop.invalidation_stop || spec.pitfalls.length > 0) && <section>
      <h4>{t('knowledge.invalidation')}</h4>
      {spec.entry_and_stop.invalidation_stop && <p>{spec.entry_and_stop.invalidation_stop}</p>}
      {!!spec.pitfalls.length && <ul>{spec.pitfalls.map((pitfall) => <li key={pitfall}>{pitfall}</li>)}</ul>}
    </section>}
  </div>
}

export default function IndicatorCatalog({ engine, preferences, onChange, close, pane, showVolume, onVolume, script, openKnowledge }: Props) {
  const { t, locale } = useI18n()
  const zh = locale === 'zh-CN'
  const cloud = useCloudWorkspace()
  const [localFavorites, setLocalFavorites] = useState(readFavorites)
  const favorites = cloud.userId ? cloud.assets?.favorite_indicators ?? [] : localFavorites
  const [popular, setPopular] = useState<string[]>([])
  const [query, setQuery] = useState('')
  const [tab, setTab] = useState<Tab>('Technicals')
  const [group, setGroup] = useState('All')
  const [preview, setPreview] = useState<string>()
  const [editing, setEditing] = useState<string>()
  const [scrollTop, setScrollTop] = useState(0)
  const [viewport, setViewport] = useState(440)
  const [mobilePreview, setMobilePreview] = useState(false)
  const [notice, setNotice] = useState('')
  const [manual, setManual] = useState<GeneratedIndicator | 'new'>()
  const [manualError, setManualError] = useState('')
  const dialog = useRef<HTMLDialogElement>(null)
  const search = useRef<HTMLInputElement>(null)
  const scroll = useRef<HTMLDivElement>(null)
  const previewPane = useRef<HTMLElement>(null)
  const cards = useRef(new Map<string, KnowledgeCard>())

  useEffect(() => {
    const node = dialog.current
    node?.showModal()
    search.current?.focus()
    const controller = new AbortController()
    void requestJson<string[]>('/api/indicators/popular', { signal: controller.signal }).then(setPopular).catch(() => {})
    return () => { node?.close(); controller.abort() }
  }, [])
  useEffect(() => {
    if (!scroll.current) return
    const observer = new ResizeObserver(([element]) => setViewport(Math.max(200, element.contentRect.height)))
    observer.observe(scroll.current)
    return () => observer.disconnect()
  }, [])

  const index = useMemo(() => indexIndicators(engine.catalog, zh), [engine.catalog, zh])
  const order = popular.length ? popular : DEFAULT_POPULAR
  const favSet = useMemo(() => new Set(favorites), [favorites])
  const ordered = useMemo(() => {
    const active = index.entries.filter(({ entry }) => {
      const category = entry.category ?? 'Technicals'
      if (tab === 'Popular') return order.slice(0, 50).includes(entry.indicator_id)
      if (tab === 'Favorites') return favSet.has(entry.indicator_id)
      if (query.trim() && tab === 'Technicals' && group === 'All') return true
      return category === tab && (group === 'All' || group === entry.subcategory)
    })
    const curatedRank = new Map(order.map((id, i) => [id, i]))
    if (!query.trim()) active.sort((a, b) => (curatedRank.get(a.entry.indicator_id) ?? 500) - (curatedRank.get(b.entry.indicator_id) ?? 500)
      || a.name.localeCompare(b.name, locale))
    return rankedIndicators(index, query, order, active)
  }, [index, tab, favSet, order, query, group, locale])
  const activeIndex = Math.max(0, ordered.findIndex(({ entry }) => entry.indicator_id === preview))
  const current = ordered[activeIndex]?.entry
  const currentId = current?.indicator_id
  useEffect(() => {
    if (previewPane.current) previewPane.current.scrollTop = 0
  }, [currentId, manual])
  const first = Math.max(0, Math.floor(scrollTop / ROW_HEIGHT) - 4)
  const last = Math.min(ordered.length, Math.ceil((scrollTop + viewport) / ROW_HEIGHT) + 4)
  const active = useMemo(() => {
    const instances = new Map<string, [string, IndicatorPreference][]>()
    for (const pair of Object.entries(preferences)) {
      const [key, value] = pair
      if (!value.enabled) continue
      const id = value.indicatorId ?? key
      let list = instances.get(id)
      if (!list) instances.set(id, list = [])
      list.push(pair)
    }
    return instances
  }, [preferences])
  const instances = current ? active.get(current.indicator_id) ?? [] : []

  function chooseTab(next: Tab) {
    setTab(next)
    setGroup('All')
    setPreview(undefined)
    setMobilePreview(false)
    setManual(undefined)
    if (scroll.current) scroll.current.scrollTop = 0
  }

  function toggleFavorite(id: string) {
    const apply = (items: string[]) => items.includes(id) ? items.filter((item) => item !== id) : [...items, id].slice(-500)
    if (cloud.userId) cloud.editAssets((old) => ({ ...old, favorite_indicators: apply(old.favorite_indicators) }))
    else {
      const next = apply(localFavorites)
      setLocalFavorites(next)
      try { localStorage.setItem(FAVORITES, JSON.stringify(next)) } catch { /* memory fallback */ }
    }
  }

  function mount(entry: IndicatorManifest) {
    const unavailable = engine.availability(entry)
    if (unavailable) { setNotice(t(unavailable)); return }
    if (Object.keys(preferences).length >= 60 && preferences[entry.indicator_id]?.enabled !== false) {
      setNotice(t('catalog.instanceLimit'))
      return
    }
    const id = preferences[entry.indicator_id]?.enabled === false || !preferences[entry.indicator_id]
      ? entry.indicator_id : `inst_${crypto.randomUUID()}`
    const previous = preferences[id]
    const count = active.get(entry.indicator_id)?.length ?? 0
    const overrides = count ? Object.fromEntries(entry.plots.filter((plot) => plot.type !== 'marker')
      .map((plot, index) => [plot.id, INSTANCE_COLORS[(count - 1 + index) % INSTANCE_COLORS.length]])) : {}
    onChange(id, { enabled: true, indicatorId: entry.indicator_id, params: indicatorParams(entry, previous?.params, engine.higher),
      colors: previous?.colors ?? overrides })
    setPreview(entry.indicator_id)
    setEditing(id)
    setNotice(`${t('catalog.added')} · ${zh ? entry.name : entry.name_en}`)
    if (!entry.indicator_id.startsWith('ai_')) {
      void requestJson('/api/indicators/usage', {
        method: 'POST', headers: WORKSPACE_HEADERS, body: JSON.stringify({ indicator_id: entry.indicator_id }),
      }).then(() => requestJson<string[]>('/api/indicators/popular')).then(setPopular).catch(() => {})
    }
  }

  function keyboard(event: KeyboardEvent<HTMLInputElement>) {
    if (!ordered.length) return
    if (event.key === 'Enter') {
      if (current) mount(current)
      return
    }
    if (event.key !== 'ArrowDown' && event.key !== 'ArrowUp') return
    event.preventDefault()
    const next = Math.min(ordered.length - 1, Math.max(0, activeIndex + (event.key === 'ArrowDown' ? 1 : -1)))
    setPreview(ordered[next].entry.indicator_id)
    const list = scroll.current
    if (list && (next * ROW_HEIGHT < list.scrollTop || (next + 1) * ROW_HEIGHT > list.scrollTop + viewport)) {
      list.scrollTop = Math.max(0, next * ROW_HEIGHT - (viewport - ROW_HEIGHT) / 2)
    }
  }

  const title = (entry: IndicatorManifest) => zh ? entry.name : entry.name_en

  return <dialog className="indicator-catalog indicator-catalog-dialog" ref={dialog} aria-labelledby="indicator-catalog-title"
    onCancel={(event) => { event.preventDefault(); close() }} onClick={(event) => { if (event.target === dialog.current) close() }}>
    <div className="catalog-shell">
      <header className="catalog-heading">
        <div><ChartNoAxesCombined size={19} /><h2 id="indicator-catalog-title">{t('catalog.title')}</h2><kbd>#{pane + 1}</kbd></div>
        <button type="button" className="workspace-tool" onClick={close} aria-label={t('workspace.close')}><X size={19} /></button>
      </header>
      <div className="catalog-searchbar">
        <Search size={17} /><input ref={search} aria-label={t('catalog.search')} value={query} placeholder={t('catalog.search')}
          onKeyDown={keyboard} onChange={(event) => {
            setQuery(event.target.value); setPreview(undefined)
            if (scroll.current) scroll.current.scrollTop = 0
          }} />
        {query && <button className="workspace-tool" type="button" onClick={() => { setQuery(''); search.current?.focus() }} aria-label={t('catalog.clear')}><X size={15} /></button>}
        <span>{ordered.length}/{engine.catalog.length}</span>
      </div>
      <div className="catalog-main" data-preview={mobilePreview || Boolean(manual)}>
        <nav className="catalog-nav" aria-label={t('catalog.categories')}>
          {(['Favorites', 'Technicals', 'Financials', 'Macro & EDB', 'Sentiment', 'My Scripts', 'Popular'] as const)
            .filter((key) => !['Macro & EDB', 'Sentiment'].includes(key) || engine.catalog.some((entry) => entry.category === key))
            .map((key) => <button key={key} type="button"
            aria-pressed={tab === key} onClick={() => chooseTab(key)}>{t(`catalog.tab.${key}`)}</button>)}
          {(tab === 'Technicals' || tab === 'Financials') && <div className="catalog-categories">
            {(tab === 'Technicals' ? TECHNICAL : FINANCIAL).map((key) => <button type="button" key={key}
              aria-pressed={group === key} onClick={() => {
                setGroup(key); setPreview(undefined)
                if (scroll.current) scroll.current.scrollTop = 0
              }}>{t(`catalog.group.${key}`)}</button>)}
          </div>}
          {onVolume && <label><input type="checkbox" checked={showVolume} disabled={!engine.volumeAvailable}
            onChange={(event) => onVolume(event.target.checked)} />{t('dashboard.stocklist.volume')}</label>}
        </nav>
        <section className="catalog-results" aria-label={t('catalog.results')} ref={scroll}
          onScroll={(event) => setScrollTop(event.currentTarget.scrollTop)}>
          {tab === 'My Scripts' && <div className="catalog-script-tools">
            <button type="button" className="workspace-tool" disabled={!script || !cloud.userId}
              onClick={() => { setManual('new'); setManualError(''); setMobilePreview(true) }}><Code2 size={14} />{t('catalog.newScript')}</button>
            {script?.openStudio && <button className="workspace-tool" type="button" onClick={script.openStudio}>{t('catalog.aiStudio')}</button>}
          </div>}
          {tab === 'Popular' && <p className="catalog-ranking-label">
            {t(popular.length ? 'catalog.rankedUsage' : 'catalog.curated')}
          </p>}
          {!ordered.length && <p className="catalog-empty" role="status">{t(engine.catalogError ? 'indicator.catalogError'
            : !engine.catalog.length ? 'indicator.loading' : 'catalog.noResults')}{engine.catalogError &&
            <button type="button" className="workspace-tool" onClick={engine.retryCatalog}>{t('cloud.reload')}</button>}</p>}
          <div className="catalog-rows" style={{ height: ordered.length * ROW_HEIGHT }}>
            {ordered.slice(first, last).map(({ entry }, offset) => {
              const index = first + offset
              const count = active.get(entry.indicator_id)?.length ?? 0
              const liked = favSet.has(entry.indicator_id)
              const unavailable = engine.availability(entry)
              const match = normalizeIndicatorQuery(query)
              const matchedKeyword = match && [...(entry.aliases ?? []), ...(entry.tags ?? []), entry.short_name ?? '']
                .find((keyword) => normalizeIndicatorQuery(keyword).includes(match)
                  && !normalizeIndicatorQuery(`${entry.name} ${entry.name_en}`).includes(match))
              return <div className="catalog-result" key={entry.indicator_id} style={{ top: index * ROW_HEIGHT, height: ROW_HEIGHT }}
                data-selected={current?.indicator_id === entry.indicator_id}
                onMouseEnter={() => { if (!manual) setPreview(entry.indicator_id) }}
                onFocus={() => { if (!manual) setPreview(entry.indicator_id) }}>
                <button type="button" className="workspace-tool catalog-star" aria-label={`${t('cloud.favorite')} ${title(entry)}`} aria-pressed={liked}
                  disabled={!!cloud.userId && !cloud.assets} onClick={() => toggleFavorite(entry.indicator_id)}><Star size={15} fill={liked ? 'currentColor' : 'none'} /></button>
                <button type="button" className="catalog-result-main" onClick={() => mount(entry)}
                  title={unavailable ? t(unavailable) : t('catalog.add')} aria-label={`${t('catalog.add')} ${title(entry)}`}>
                  <strong>{highlight(title(entry), query)}</strong>
                  <small>{highlight(zh ? entry.name_en : entry.name, query)}
                    {matchedKeyword && <>{' · '}{highlight(matchedKeyword, query)}</>}
                    {' · '}{t(entry.overlay ? 'indicator.main' : 'indicator.sub')}
                    {entry.has_signals && ` · ${t('catalog.signals')}`}</small>
                </button>
                {!!count && <button type="button" className="catalog-count" aria-label={`${title(entry)} · ${count} ${t('catalog.instances')}`}
                  onClick={() => { setPreview(entry.indicator_id); setEditing(active.get(entry.indicator_id)?.at(-1)?.[0]); setMobilePreview(true) }}>{count}</button>}
                <button type="button" className="workspace-tool catalog-show-preview" aria-label={`${t('catalog.preview')} ${title(entry)}`}
                  onClick={() => { setPreview(entry.indicator_id); setMobilePreview(true) }}>ⓘ</button>
              </div>
            })}
          </div>
        </section>
        <aside className="catalog-preview" aria-label={t('catalog.preview')} ref={previewPane}>
          <button type="button" className="workspace-tool catalog-back" onClick={() => { setMobilePreview(false); setManual(undefined) }}>{t('catalog.results')}</button>
          {manual && script ? <ScriptEditor key={manual === 'new' ? 'new' : manual.manifest.indicator_id} initial={manual} script={script}
            complete={(saved) => {
              script.onSaved(saved)
              setManual(undefined); setMobilePreview(false); setPreview(saved.manifest.indicator_id)
              setNotice(`${t('catalog.scriptSaved')} · ${saved.manifest.name}`)
            }} /> : current ? <>
              <header className="catalog-preview-heading">
                <h3>{title(current)}</h3>
                <small>{current.provider ?? 'Workspace'}
                  {current.provider !== 'Workspace' && ` · ${current.short_name ?? current.indicator_id}`}</small>
                {openKnowledge && !current.indicator_id.startsWith('ai_') && <button type="button" className="workspace-tool catalog-open-card"
                  onClick={() => openKnowledge(current.indicator_id)}><BookOpen size={15} />{t('knowledge.openCard')}</button>}
              </header>
              <PlotPreview entry={current} />
              {engine.availability(current) && <p className="studio-error">{t(engine.availability(current)!)}</p>}
              <CatalogExplanation key={current.indicator_id} entry={current} cards={cards.current} higher={engine.higher} />
              {current.indicator_id.startsWith('ai_') && script && <button type="button" className="workspace-tool" onClick={() => {
                setManualError('')
                const cached = cloud.delta?.entities[`SCRIPT:${current.indicator_id}`]?.payload
                void (cached ? Promise.resolve(cached as unknown as GeneratedIndicator)
                  : requestJson<GeneratedIndicator>(`${STUDIO_API}/${current.indicator_id}`, { cache: 'no-store' }))
                  .then((definition) => { setManual(definition); setMobilePreview(true) }).catch((error) => setManualError(toErrorMessage(error)))
              }}><Code2 size={14} />{t('catalog.editScript')}</button>}
              {manualError && <p className="studio-error">{manualError}</p>}
              {!!instances.length && <section className="catalog-instance-list">
                <h4>{t('catalog.instances')} · {instances.length}</h4>
                {instances.map(([id, setting], index) => {
                  const parameters = indicatorParams(current, setting.params, engine.higher)
                  const payload = engine.payloads.find((item) => item.instance_id === id)
                  const issue = engine.errors.find((item) => item.id === id)?.message
                  return <article key={id} className="catalog-instance">
                    <div className="catalog-instance-toolbar">
                      <button type="button" className="workspace-tool" aria-expanded={editing === id}
                        onClick={() => setEditing(editing === id ? undefined : id)}>#{index + 1} · {t('indicator.settings')}</button>
                      <button type="button" className="workspace-tool" aria-label={`${t('cloud.remove')} #${index + 1}`}
                        onClick={() => onChange(id, null)}><Trash2 size={14} /></button>
                    </div>
                    {issue && <p role="alert" className="studio-error">{issue}</p>}
                    {payload?.source && <p>{payload.source}</p>}
                    {engine.noData.some((item) => item.instance_id === id) && <p>{t('indicator.warmup')}</p>}
                    {editing === id && <div className="catalog-parameters">
                      {current.inputs.map((input) => <InputField key={input.id} input={input} higher={engine.higher} value={parameters[input.id]}
                        onChange={(value) => onChange(id, { ...setting, params: { ...setting.params, [input.id]: value } })} />)}
                      {current.plots.map((plot) => <label className="workspace-indicator-field" key={plot.id}><span>{plot.title}</span>
                        <input type="color" aria-label={`${plot.title} · ${t('indicator.color')}`} value={setting.colors[plot.id] ?? plot.color}
                          onChange={(event) => onChange(id, { ...setting, colors: { ...setting.colors, [plot.id]: event.target.value } })} /></label>)}
                    </div>}
                  </article>
                })}
              </section>}
            </> : <p>{t('catalog.previewHint')}</p>}
        </aside>
      </div>
      <footer className="catalog-footer"><span role="status">{notice || t('catalog.shortcuts')}</span><kbd>Esc</kbd></footer>
    </div>
  </dialog>
}

const SAMPLE_CODE = `def calculate(bars, params):
    return {"average": ta.sma(bars["close"], params["length"])}
`
const SAMPLE_INPUTS = [{ id: 'length', label: '周期', label_en: 'Length', type: 'int', default: 20, min: 2, max: 150, step: 1 }]
const SAMPLE_PLOTS = [{ id: 'average', title: 'Average', type: 'line', pane: 'main', color: '#819cf5' }]

function ScriptEditor({ initial, script, complete }: {
  initial: GeneratedIndicator | 'new'
  script: NonNullable<Props['script']>
  complete: (entry: GeneratedIndicator) => void
}) {
  const { t } = useI18n()
  const { delta } = useCloudWorkspace()
  const [name, setName] = useState(initial === 'new' ? '' : initial.manifest.name)
  const [description, setDescription] = useState(initial === 'new' ? '' : initial.description)
  const [code, setCode] = useState(initial === 'new' ? SAMPLE_CODE : initial.code)
  const [overlay, setOverlay] = useState(initial === 'new' || initial.manifest.overlay)
  const [strategy, setStrategy] = useState(initial !== 'new' && initial.has_strategy)
  const [inputs, setInputs] = useState(JSON.stringify(initial === 'new' ? SAMPLE_INPUTS : initial.manifest.inputs, null, 2))
  const [plots, setPlots] = useState(JSON.stringify(initial === 'new' ? SAMPLE_PLOTS : initial.manifest.plots, null, 2))
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  return <form className="catalog-script-form" onSubmit={(event) => {
    event.preventDefault()
    setBusy(true); setError('')
    void (async () => {
      try {
        const name_en = initial === 'new' ? name : initial.manifest.name_en
        const scriptInputs = JSON.parse(inputs)
        const scriptPlots = JSON.parse(plots)
        if (!navigator.onLine && delta?.store.initialized) {
          const valid = (items: unknown) => Array.isArray(items) &&
            items.every((item) => item && typeof item.id === 'string' && typeof item.type === 'string')
          if (!valid(scriptInputs) || !valid(scriptPlots) || !scriptPlots.length) {
            throw new Error('Inputs and plots must be arrays of definitions with an ID and type.')
          }
          const id = `ai_${crypto.randomUUID().replaceAll('-', '')}`
          const saved: GeneratedIndicator = { description, code, has_strategy: strategy, provider_model: 'manual',
            manifest: { indicator_id: id, name, name_en, overlay, execution: 'server', needs_volume: false,
              inputs: scriptInputs, plots: scriptPlots } }
          await delta.enqueue([{ kind: 'SCRIPT', id, before: null, value: { ...saved }, revision: 0 }])
          complete(saved)
          return
        }
        const saved = await requestJson<GeneratedIndicator>(`${STUDIO_API}/manual`, {
          method: 'POST', headers: STUDIO_HEADERS, body: JSON.stringify({
            symbol: script.symbol.code, market: script.symbol.market, timeframe: script.timeframe,
             draft: { name, name_en, description, code, overlay, has_strategy: strategy, inputs: scriptInputs, plots: scriptPlots },
          }),
        })
        complete(saved)
      } catch (cause) { setError(toErrorMessage(cause)) } finally { setBusy(false) }
    })()
  }}>
    <h3>{t('catalog.editScript')}</h3>
    <label>{t('cloud.name')}<input required value={name} maxLength={70} onChange={(event) => setName(event.target.value)} /></label>
    <label>{t('catalog.description')}<input required value={description} minLength={1} maxLength={420} onChange={(event) => setDescription(event.target.value)} /></label>
    <label><input type="checkbox" checked={overlay} onChange={(event) => setOverlay(event.target.checked)} />{t('indicator.main')}</label>
    <label><input type="checkbox" checked={strategy} onChange={(event) => setStrategy(event.target.checked)} />{t('catalog.signals')}</label>
    <label>Python<textarea required spellCheck={false} value={code} maxLength={6000} rows={9} onChange={(event) => setCode(event.target.value)} /></label>
    <details><summary>{t('catalog.parameters')} / JSON</summary>
      <label>Inputs<textarea required spellCheck={false} value={inputs} rows={6} onChange={(event) => setInputs(event.target.value)} /></label>
      <label>Plots<textarea required spellCheck={false} value={plots} rows={6} onChange={(event) => setPlots(event.target.value)} /></label>
    </details>
    {error && <p role="alert" className="studio-error">{error}</p>}
    <button type="submit" className="workspace-tool studio-primary" disabled={busy}>{t(initial === 'new' ? 'cloud.save' : 'catalog.saveScriptVersion')}</button>
  </form>
}
