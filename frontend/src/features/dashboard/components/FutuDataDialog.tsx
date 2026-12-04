import { useEffect, useRef, useState, type ReactNode } from 'react'
import { ArrowLeft, ChevronRight, RefreshCw, X } from 'lucide-react'
import { useI18n } from '../../../i18n/I18nProvider'
import { ApiError, requestJson } from '../../../services/api'
import { formatMarketTime } from '../../../lib/marketTime'
import type { StockQuote } from '../../../types'
import { FUTU_CODE, viewForFutu } from '../futuSymbols'
import { rememberSymbolIdentity } from '../useSymbolIdentity'
import type { WorkspaceSymbol } from '../workspacePreferences'
import { changeText, direction, priceDigits, valueText } from './workspaceQuote'
import InstrumentIcon from './InstrumentIcon'

type Fields = Record<string, unknown>
type Result = { data: unknown; pagination?: Fields }
type Text = readonly [string, string]
type Tab = 'overview' | 'quote' | 'options' | 'futures' | 'financials' | 'research' | 'events' | 'fund'
const TABS: Record<Tab, Text> = {
  overview: ['概览', 'Overview'], quote: ['盘口与成交', 'Depth & trades'], options: ['期权', 'Options'],
  futures: ['期货合约', 'Futures'], financials: ['财务', 'Financials'], events: ['事件合约', 'Event contracts'], fund: ['基金', 'Funds'],
  research: ['研究', 'Research'],
}
const SECTIONS: Record<string, Text> = {
  basics: ['基本资料', 'Instrument information'], snapshot: ['完整行情快照', 'Full market snapshot'], session: ['交易时段', 'Trading session'],
  depth: ['深度盘口', 'Order book'], trades: ['逐笔成交', 'Time & sales'], profile: ['简介', 'Profile'],
  financials: ['财务报表', 'Financial statements'], valuation: ['估值', 'Valuation'], dividends: ['分红派息', 'Dividends'],
  splits: ['拆股 / 合股', 'Splits'], buybacks: ['回购', 'Buybacks'], earnings: ['财报表现', 'Earnings history'],
  holders: ['股东持仓', 'Shareholders'], 'short-interest': ['空头持仓', 'Short interest'], sectors: ['所属板块', 'Related sectors'],
  flow: ['资金流向', 'Capital flow'], expirations: ['期权链', 'Option chain'], 'option-volatility': ['波动率', 'Volatility'],
  futures: ['关联期货合约', 'Related futures'], 'future-specs': ['合约规格', 'Contract specifications'],
  categories: ['事件分类', 'Event categories'], 'fund-holdings': ['主要持仓', 'Top holdings'], 'fund-assets': ['净资产', 'Net assets'],
  intraday: ['分时数据', 'Intraday'], executives: ['管理层', 'Executives'], 'short-volume': ['卖空成交', 'Short volume'],
  consensus: ['一致预期', 'Analyst consensus'], ratings: ['分析师评级', 'Analyst ratings'], 'fund-style': ['风格箱', 'Style box'],
  'flow-history': ['历史资金流', 'Historical flows'], distribution: ['资金分布', 'Capital distribution'],
  'chip-distribution': ['筹码分布', 'Cost distribution'],
}
const LABELS: Record<string, Text> = {
  code: ['代码', 'Symbol'], name: ['名称', 'Name'], sc_name: ['简体名称', 'Chinese name'], tc_name: ['繁体名称', 'Traditional name'],
  stock_type: ['品种', 'Asset class'], exchange: ['交易所', 'Exchange'], lot_size: ['每手数量 / 乘数', 'Lot size / multiplier'],
  state: ['状态', 'Status'], last_price: ['最新价', 'Last'], prev_close_price: ['昨收', 'Previous close'], open_price: ['开盘', 'Open'],
  high_price: ['最高', 'High'], low_price: ['最低', 'Low'], volume: ['成交量', 'Volume'], turnover: ['成交额', 'Turnover'],
  bid_price: ['买一', 'Best bid'], ask_price: ['卖一', 'Best ask'], bid_vol: ['买量', 'Bid size'], ask_vol: ['卖量', 'Ask size'],
  price: ['价格', 'Price'], direction: ['方向', 'Direction'], order_count: ['订单数', 'Orders'], time: ['时间', 'Time'],
  data_time: ['报价时间', 'Quote time'], data_time_ms: ['报价时间', 'Quote time'], listing_date: ['上市日期', 'Listing date'],
  latest_time: ['最新时间', 'Latest time'], highest52weeks_price: ['52 周最高', '52-week high'], lowest52weeks_price: ['52 周最低', '52-week low'],
  total_market_val: ['总市值', 'Market cap'], pe_ttm_ratio: ['滚动市盈率', 'P/E (TTM)'], pb_ratio: ['市净率', 'P/B'],
  option_ex_data: ['期权数据', 'Options'], future_ex_data: ['期货数据', 'Futures'], event_contract_ex_data: ['事件合约数据', 'Event contracts'],
  pre_market: ['盘前', 'Pre-market'], after_market: ['盘后', 'After-hours'], overnight: ['夜盘', 'Overnight'],
  strike_price: ['行权价', 'Strike'], implied_volatility: ['隐含波动率（%）', 'Implied volatility (%)'],
  open_interest: ['未平仓量', 'Open interest'], net_open_interest: ['净未平仓量', 'Net open interest'],
  delta: ['Delta', 'Delta'], gamma: ['Gamma', 'Gamma'], theta: ['Theta', 'Theta'], vega: ['Vega', 'Vega'], rho: ['Rho', 'Rho'],
  last_settle_price: ['上次结算价', 'Previous settlement'], position: ['持仓量', 'Open interest'], settle_result: ['结算结果', 'Outcome'],
  settle_value: ['结算值', 'Settlement value'], settle_time: ['结算时间', 'Settlement time'], liquidity: ['流动性', 'Liquidity'],
  trade_status: ['交易状态', 'Trading status'], contract_size: ['合约规模', 'Contract size'],
  stock_owner: ['对应标的', 'Underlying'], expire_date: ['到期日', 'Expiry'],
  future_last_trade_time: ['最后交易日', 'Last trading day'], title: ['标题', 'Title'], status: ['状态', 'Status'],
  ask_list: ['卖盘', 'Asks'], bid_list: ['买盘', 'Bids'], broker: ['经纪商', 'Broker'],
}
const asFields = (value: unknown): Fields => value && typeof value === 'object' && !Array.isArray(value) ? value as Fields : {}
const rows = (value: unknown): Fields[] => Array.isArray(value) ? value.map(asFields).filter((row) => Object.keys(row).length) : []
const number = (value: unknown) => typeof value === 'number' ? value : undefined
const text = (value: unknown) => typeof value === 'string' ? value : ''
const hasValue = (value: unknown) => value != null && value !== '' &&
  (!Array.isArray(value) || value.length > 0) && (typeof value !== 'object' || Object.values(value).some(hasValue))

function useDataset(dataset: string, params: Record<string, string> | null, revision = 0, interval?: number) {
  const url = params ? `/api/v1/market/futu/data/${dataset}?${new URLSearchParams(params)}` : ''
  const [state, setState] = useState<{ key: string; result?: Result; error?: string }>()
  const key = `${url}:${revision}`
  useEffect(() => {
    if (!url) return
    const controller = new AbortController()
    let timer: ReturnType<typeof setTimeout>
    async function load() {
      let delay = interval
      try {
        if (!interval || !document.hidden) {
          const result = await requestJson<Result>(url, { signal: controller.signal, cache: 'no-store' })
          if (!controller.signal.aborted) setState({ key, result })
        }
      } catch (error) {
        const status = error instanceof ApiError ? String(error.status) : 'network'
        if (!controller.signal.aborted) setState((previous) => ({
          key, error: status, result: previous?.key === key && status !== '403' && status !== '404' ? previous.result : undefined,
        }))
        if (status === '403' || status === '404' || status === '503') delay = undefined
        if (delay && status === '429') delay = 15_000
      } finally {
        if (delay && !controller.signal.aborted) timer = setTimeout(load, delay)
      }
    }
    void load()
    return () => { controller.abort(); clearTimeout(timer) }
  }, [key, url, interval])
  return state?.key === key ? state : undefined
}

export function useFutuSnapshot(code?: string) {
  const snapshot = useDataset('snapshot', code ? { symbol: code } : null)
  return rows(asFields(snapshot?.result?.data).snapshot_list)[0]
}

function useLanguage() {
  const { locale } = useI18n()
  const translate = (pair: Text) => pair[locale === 'zh-CN' ? 0 : 1]
  return { locale, tr: translate }
}

function Status({ error, empty }: { error?: string; empty?: boolean }) {
  const { tr } = useLanguage()
  const message = error === '403' ? ['当前富途账号缺少该市场或品种的行情权限。', 'This Futu account has no permission for this market or instrument.'] as const
    : error === '404' || empty ? ['富途未返回此品种的数据。', 'Futu returned no data for this instrument.'] as const
    : error === '429' ? ['富途已限频，请稍后刷新。', 'Futu rate limit reached. Refresh shortly.'] as const
    : error ? ['富途数据暂不可用。', 'Futu data is temporarily unavailable.'] as const
    : ['正在加载富途数据…', 'Loading Futu market data…'] as const
  return <p className="workspace-panel-message" role="status">{tr(message)}</p>
}

function RecordValue({ value, field, onSymbol }: { value: unknown; field: string; onSymbol: (code: string) => void }) {
  const { tr, locale } = useLanguage()
  if (!hasValue(value)) return <>—</>
  if (Array.isArray(value)) {
    if (!value.some((item) => typeof item === 'object' && item !== null)) return <>{value.join(' · ')}</>
    return <DataTable data={rows(value)} onSymbol={onSymbol} />
  }
  if (typeof value === 'object') return <RecordFields value={asFields(value)} onSymbol={onSymbol} />
  if (typeof value === 'boolean') return <>{tr(value ? ['是', 'Yes'] : ['否', 'No'])}</>
  if (typeof value === 'number') {
    if (value > 946_684_800_000 && value < 4_102_444_800_000 && /(?:time|date|timestamp)/.test(field)) {
      return <time dateTime={new Date(value).toISOString()}>{formatMarketTime(value, locale, {
        dateStyle: 'short', timeStyle: 'medium', hourCycle: 'h23',
      })}</time>
    }
    return <>{new Intl.NumberFormat(locale, { maximumFractionDigits: 10 }).format(value)}</>
  }
  if (typeof value === 'string' && FUTU_CODE.test(value) && /(?:code|symbol|owner)$/.test(field) && !/\.(SERIES|EVENT)$/.test(value)) {
    return <button className="futu-text-link" type="button" onClick={() => onSymbol(value)}>{value}</button>
  }
  return <>{String(value)}</>
}

function RecordFields({ value, onSymbol }: { value: Fields; onSymbol: (code: string) => void }) {
  const { tr } = useLanguage()
  return <dl className="futu-data-fields">{Object.entries(value).filter(([, item]) => hasValue(item)).map(([key, item]) =>
    <div key={key} data-wide={typeof item === 'object' || typeof item === 'string' && item.length > 80}>
      <dt>{LABELS[key] ? tr(LABELS[key]) : key.replaceAll('_', ' ')}</dt>
      <dd><RecordValue value={item} field={key} onSymbol={onSymbol} /></dd>
    </div>)}</dl>
}

function DataTable({ data, onSymbol }: { data: Fields[]; onSymbol: (code: string) => void }) {
  const { tr } = useLanguage()
  const [page, setPage] = useState(0)
  if (!data.length) return <Status empty />
  const size = 32
  const current = Math.min(page, Math.ceil(data.length / size) - 1)
  const visible = data.slice(current * size, (current + 1) * size)
  const keys = [...new Set(data.flatMap(Object.keys))]
  const columns = keys.filter((key) => data.some((row) => hasValue(row[key])) && !data.some((row) => typeof row[key] === 'object' && row[key] !== null))
  const nested = keys.filter((key) => data.some((row) => typeof row[key] === 'object' && hasValue(row[key])))
  return <>
    <div className="futu-table-scroll"><table className="futu-data-table">
      <thead><tr>{columns.map((key) => <th key={key} scope="col">{LABELS[key] ? tr(LABELS[key]) : key.replaceAll('_', ' ')}</th>)}
        {!!nested.length && <th scope="col">{tr(['详情', 'Details'])}</th>}
      </tr></thead>
      <tbody>{visible.map((row, index) => <tr key={current * size + index}>
        {columns.map((name) => <td key={name}><RecordValue value={row[name]} field={name} onSymbol={onSymbol} /></td>)}
        {!!nested.length && <td><details><summary>{tr(['展开', 'Expand'])}</summary>
          <RecordFields value={Object.fromEntries(nested.map((name) => [name, row[name]]))} onSymbol={onSymbol} />
        </details></td>}
      </tr>)}</tbody>
    </table></div>
    {data.length > size && <div className="futu-paging">
      <button type="button" disabled={current === 0} onClick={() => setPage(current - 1)}>{tr(['上一页', 'Previous'])}</button>
      <span>{current + 1} / {Math.ceil(data.length / size)}</span>
      <button type="button" disabled={(current + 1) * size >= data.length} onClick={() => setPage(current + 1)}>{tr(['下一页', 'Next'])}</button>
    </div>}
  </>
}

function OptionChain({ code, price, onSymbol }: { code: string; price?: number; onSymbol: (code: string) => void }) {
  const { tr } = useLanguage()
  const [expiry, setExpiry] = useState('')
  const [page, setPage] = useState<number>()
  const expirations = useDataset('expirations', { symbol: code })
  const dates = [...new Set(rows(asFields(expirations?.result?.data).expiration_list).map((row) => text(row.strike_time)))].filter(Boolean)
  const active = dates.includes(expiry) ? expiry : dates[0]
  const chain = useDataset('chain', active ? { symbol: code, expiry: active } : null)
  const paired = new Map<string, { strike: number; cycle: string; standard: string; CALL?: Fields; PUT?: Fields }>()
  for (const contract of rows(asFields(chain?.result?.data).option_chain)) {
    const strike = number(contract.strike_price), cycle = text(contract.expiration_cycle), standard = text(contract.option_standard_type)
    const side = contract.option_type
    if (strike == null || side !== 'CALL' && side !== 'PUT') continue
    const id = `${strike}:${cycle}:${standard}`
    const entry = paired.get(id) ?? { strike, cycle, standard }
    entry[side] = contract
    paired.set(id, entry)
  }
  const all = [...paired.values()].sort((left, right) => left.strike - right.strike)
  const size = 30
  const anchor = price == null ? 0 : all.reduce((nearest, row, index) =>
    Math.abs(row.strike - price) < Math.abs(all[nearest].strike - price) ? index : nearest, 0)
  const current = Math.min(page ?? Math.floor(anchor / size), Math.max(0, Math.ceil(all.length / size) - 1))
  const visible = all.slice(current * size, (current + 1) * size)
  const quoteCodes = visible.flatMap((row) => [text(row.CALL?.code), text(row.PUT?.code)]).filter((symbol) => FUTU_CODE.test(symbol)).join(',')
  const [live, setLive] = useState<{ codes: string; quotes: Record<string, StockQuote>; error?: string }>()
  useEffect(() => {
    if (!quoteCodes) return
    const controller = new AbortController()
    const query = new URLSearchParams({ codes: quoteCodes })
    let timer: ReturnType<typeof setTimeout>
    async function refresh() {
      let delay = 8000
      try {
        if (!document.hidden) {
          const { data } = await requestJson<{ data: Record<string, StockQuote> }>(`/api/v1/market/futu/quotes?${query}`, {
            signal: controller.signal,
          })
          if (!controller.signal.aborted) setLive({ codes: quoteCodes, quotes: data })
        }
      } catch (cause) {
        const error = cause instanceof ApiError ? String(cause.status) : 'network'
        if (!controller.signal.aborted) setLive((previous) => ({
          codes: quoteCodes, error,
          quotes: error !== '403' && previous?.codes === quoteCodes ? previous.quotes : {},
        }))
        if (error === '403' || error === '404' || error === '503') delay = 0
        if (error === '429') delay = 15_000
      } finally {
        if (delay && !controller.signal.aborted) timer = setTimeout(refresh, delay)
      }
    }
    void refresh()
    return () => { controller.abort(); clearTimeout(timer) }
  }, [quoteCodes])
  const currentQuotes = live?.codes === quoteCodes ? live : undefined
  const quotes = currentQuotes?.quotes ?? {}
  if (!expirations?.result || !dates.length) return <Status error={expirations?.error} empty={!!expirations?.result} />
  const cells = (contract: Fields | undefined) => {
    const symbol = text(contract?.code), quote = quotes[symbol], option = asFields(quote?.futu_fields?.option_ex_data)
    return <>
      <td>{FUTU_CODE.test(symbol) ? <button type="button" className="futu-text-link futu-contract-icon" onClick={() => {
        rememberSymbolIdentity({ market: 'FUTU', code: symbol, kind: 'DRVT', underlyingCode: code })
        onSymbol(symbol)
      }}><InstrumentIcon symbol={{ market: 'FUTU', code: symbol }} kind="DRVT" underlyingCode={code} size={17} />
        {symbol.split('.').slice(1).join('.')}</button> : '—'}</td>
      <td>{valueText(quote?.latest_price, priceDigits(quote?.latest_price))}</td>
      <td data-direction={direction(quote?.change_pct)}>{changeText(quote?.change_pct)}</td>
      <td>{valueText(number(option.implied_volatility))}</td>
      <td>{number(option.open_interest) ?? '—'}</td>
    </>
  }
  return <>
    <label className="futu-control">{tr(['到期日', 'Expiration'])}<select value={active ?? ''} onChange={(event) => {
      setExpiry(event.target.value); setPage(undefined)
    }}>{dates.map((date) => <option key={date}>{date}</option>)}</select></label>
    {!!quoteCodes && currentQuotes?.error === '403' && <p className="workspace-panel-message" role="status">{tr([
      '期权合约名单可用。当前富途账号没有期权报价权限，价格、隐含波动率和持仓量暂不显示。',
      'Option contracts are available. This Futu account lacks options quote permission, so prices, implied volatility and open interest are unavailable.',
    ])}</p>}
    {!!quoteCodes && currentQuotes?.error !== '403' && (currentQuotes?.error || !Object.keys(quotes).length) &&
      <Status error={currentQuotes?.error} empty={!!currentQuotes} />}
    {!chain?.result || !all.length ? <Status error={chain?.error} empty={!!chain?.result} /> :
      <div className="futu-table-scroll"><table className="futu-data-table futu-options-table">
        <thead><tr><th colSpan={5}>{tr(['看涨', 'Calls'])}</th><th rowSpan={2}>{tr(['行权价', 'Strike'])}</th>
          <th colSpan={5}>{tr(['看跌', 'Puts'])}</th></tr>
          <tr>{[0, 1].flatMap((side) => [['合约', 'Contract'], ['最新价', 'Last'], ['涨跌幅', 'Change'],
            ['隐含波动率 %', 'IV %'], ['未平仓量', 'Open interest']].map(([zh, en]) => <th key={`${side}:${en}`}>{tr([zh, en])}</th>))}
          </tr></thead>
        <tbody>{visible.map((row) => <tr key={`${row.strike}:${row.cycle}:${row.standard}`}>{cells(row.CALL)}
          <th scope="row">{row.strike}<small>{row.standard === 'NON_STANDARD' ? tr(['非标准', 'Non-standard']) : ''}</small></th>
          {cells(row.PUT)}</tr>)}</tbody>
      </table></div>}
    {all.length > size && <div className="futu-paging">
      <button type="button" disabled={!current} onClick={() => setPage(current - 1)}>{tr(['上一页', 'Previous'])}</button>
      <span>{current + 1} / {Math.ceil(all.length / size)}</span>
      <button type="button" disabled={(current + 1) * size >= all.length} onClick={() => setPage(current + 1)}>{tr(['下一页', 'Next'])}</button>
    </div>}
  </>
}

function Events({ onSymbol }: { onSymbol: (code: string) => void }) {
  const { tr } = useLanguage()
  const [category, setCategory] = useState('')
  const [series, setSeries] = useState('')
  const [event, setEvent] = useState('')
  const [eventIcon, setEventIcon] = useState('')
  const [cursor, setCursor] = useState('')
  const dataset = event ? 'contracts' : series ? 'events' : 'event-series'
  const options = event ? { symbol: event, cursor } : series ? { symbol: series, cursor } : category ? { category } : {}
  const categories = useDataset('categories', {})
  const payload = useDataset(dataset, options as Record<string, string>)
  const items = rows(asFields(payload?.result?.data)[event ? 'contracts' : series ? 'events' : 'series'])
  const next = text(payload?.result?.pagination?.page_flag)
  return <>
    <div className="futu-data-toolbar">
      <label className="futu-control">{tr(['分类', 'Category'])}<select value={category} onChange={(ev) => {
         setCategory(ev.target.value); setSeries(''); setEvent(''); setEventIcon(''); setCursor('')
      }}><option value="">{tr(['所有事件', 'All events'])}</option>
        {rows(asFields(categories?.result?.data).categories).filter((item) => !!item.category_id).map((item) =>
          <option key={String(item.category_id)} value={String(item.category_id)}>{text(item.category_name)}</option>)}</select></label>
      {series && <button type="button" className="workspace-tool" onClick={() => {
         if (event) { setEvent(''); setEventIcon('') } else setSeries('')
        setCursor('')
      }}><ArrowLeft size={15} />{tr(['返回', 'Back'])}</button>}
    </div>
    {series && <p className="workspace-panel-message">{series}{event ? ` · ${event}` : ''}</p>}
    {!items.length ? <Status error={payload?.error} empty={!!payload?.result} /> :
      <div className="futu-contracts">{items.map((item) => {
         const id = text(event ? item.contract_code : series ? item.event_code : item.series_code)
         if (!FUTU_CODE.test(id)) return null
         const name = text(item.title ?? item.event_name ?? item.series_name) || id
         const iconUrl = text(item.icon_url) || eventIcon
         return <button type="button" key={id} onClick={() => {
           if (event) {
             rememberSymbolIdentity({ market: 'FUTU', code: id, name, kind: 'PREDICTION', iconUrl })
             onSymbol(id)
           }
           else if (series) { setEvent(id); setEventIcon(iconUrl); setCursor('') }
           else { setSeries(id); setCursor('') }
         }}><span className="futu-contract-icon">
           <InstrumentIcon symbol={{ market: 'FUTU', code: id }} kind="PREDICTION" iconUrl={iconUrl} size={28} />
           <span><strong>{name}</strong><small>{id}</small></span></span>
          <ChevronRight size={16} /></button>
      })}</div>}
    {next && payload?.result?.pagination?.completed !== true && <div className="futu-paging">
      <button type="button" onClick={() => setCursor(next)}>{tr(['下一页', 'Next'])}</button>
    </div>}
  </>
}

function DatasetPane({ section, symbol, onSymbol }: {
  section: string; symbol: string; onSymbol: (code: string) => void
}) {
  const { tr } = useLanguage()
  const [revision, setRevision] = useState(0)
  const [statement, setStatement] = useState('1')
  const [cursor, setCursor] = useState('')
  const interval = section === 'depth' || section === 'trades' ? 3000 : section === 'intraday' ? 8000 : undefined
  const data = useDataset(section, section === 'financials' ? { symbol, statement, cursor } : { symbol }, revision, interval)
  const payload = data?.result?.data
  const fields = asFields(payload)
  const nextKey = data?.result?.pagination?.next_key
  const next = typeof nextKey === 'string' ? nextKey : ''
  let content: ReactNode
  if (!data?.result || !hasValue(payload)) content = <Status error={data?.error} empty={!!data?.result} />
  else if (section === 'profile') content = <dl className="futu-data-fields">{rows(fields.items).map((row, index) =>
    <div key={index} data-wide={text(row.value).length > 80}><dt>{text(row.name)}</dt><dd>{text(row.value) || '—'}</dd></div>)}</dl>
  else if (section === 'depth') content = <DepthBooks value={payload} onSymbol={onSymbol} />
  else if (Array.isArray(payload)) content = <DataTable key={cursor} data={rows(payload)} onSymbol={onSymbol} />
  else {
    const entries = Object.entries(fields).filter(([, value]) => hasValue(value))
    if (entries.length === 1 && Array.isArray(entries[0][1])) {
      const itemRows = rows(entries[0][1])
      content = itemRows.length === 1 && ['snapshot', 'basics', 'session', 'future-specs'].includes(section)
        ? <RecordFields value={itemRows[0]} onSymbol={onSymbol} />
        : <DataTable key={cursor} data={itemRows} onSymbol={onSymbol} />
    } else content = <RecordFields value={fields} onSymbol={onSymbol} />
  }
  return <>
    <div className="futu-data-toolbar">
      {section === 'financials' && <select aria-label={tr(['报表类型', 'Statement type'])} value={statement} onChange={(event) => {
        setStatement(event.target.value); setCursor('')
      }}>
        {([['利润表', 'Income statement'], ['资产负债表', 'Balance sheet'], ['现金流量表', 'Cash flow'], ['主要指标', 'Key ratios']] as Text[])
          .map((label, index) => <option key={index} value={index + 1}>{tr(label)}</option>)}
      </select>}
      <button className="workspace-tool" type="button" onClick={() => setRevision((value) => value + 1)}
        aria-label={tr(['刷新', 'Refresh'])}><RefreshCw size={15} /></button>
    </div>
    {data?.result && data.error && <Status error={data.error} />}
    {content}
    {next && data?.result?.pagination?.has_more !== false && <div className="futu-paging">
      <button type="button" onClick={() => setCursor(next)}>{tr(['下一页', 'Next'])}</button>
    </div>}
  </>
}

function DepthBooks({ value, onSymbol }: { value: unknown; onSymbol: (code: string) => void }) {
  const { tr, locale } = useLanguage()
  const books = rows(rows(value)[0]?.books)
  const quantities = new Intl.NumberFormat(locale, { maximumFractionDigits: 12 })
  if (!books.length) return <Status empty />
  return <div className="futu-depth">{books.map((book, index) => {
    const precision = number(book.order_volume_precision) ?? 0
    return <section key={`${text(book.exchange)}:${index}`}>
      <h3>{text(book.exchange) || tr(['盘口', 'Order book'])}</h3>
      <div className="futu-depth-books">{(['bid_list', 'ask_list'] as const).map((side) =>
        <table key={side} className="futu-data-table" data-side={side}>
          <thead><tr><th>{tr(LABELS[side])}</th><th>{tr(['数量', 'Size'])}</th><th>{tr(LABELS.order_count)}</th></tr></thead>
          <tbody>{rows(book[side]).map((row, level) => <tr key={level}>
            <td>{number(row.price) ?? '—'}</td>
            <td>{typeof row.volume === 'number' ? quantities.format(row.volume / 10 ** precision) : '—'}</td>
            <td>{number(row.order_count) ?? '—'}</td>
          </tr>)}</tbody>
        </table>)}</div>
      <details><summary>{tr(['盘口原始字段', 'Book fields'])}</summary>
        <RecordFields value={book} onSymbol={onSymbol} />
      </details>
    </section>
  })}</div>
}

export default function FutuDataDialog({ code, kind, name, quote, onOpen, onClose }: {
  code: string; kind?: string; name: string; quote: StockQuote | null; onOpen: (view: WorkspaceSymbol) => void; onClose: () => void
}) {
  const { tr } = useLanguage()
  const dialog = useRef<HTMLDialogElement>(null)
  const [tab, setTab] = useState<Tab>('overview')
  const [section, setSection] = useState('')
  const basics = useDataset('basics', { symbol: code })
  const info = rows(asFields(basics?.result?.data).basic_list)[0]
  const type = text(info?.stock_type) || kind
  const venue = code.split('.')[0]
  const panels: Partial<Record<Tab, string[]>> = {
    overview: ['basics', 'snapshot', 'session', ...(!type || ['STOCK', 'ETF'].includes(type) ? ['profile', 'sectors'] : [])],
    quote: ['depth', 'trades', 'intraday'],
    ...(venue === 'HK' || venue === 'US' || venue === 'JP' ? {
      options: type === 'DRVT' ? ['option-volatility'] : ['expirations'],
    } : {}),
    ...(!type || type === 'FUTURE' ? { futures: ['futures', 'future-specs'] } : {}),
    ...(!type || type === 'STOCK' ? {
      financials: ['financials', 'valuation', 'earnings', 'dividends', 'splits', 'buybacks', 'holders', 'executives'],
      research: ['consensus', 'ratings', 'short-interest', 'short-volume', 'flow', 'flow-history', 'distribution', 'chip-distribution'],
    } : {}),
    ...(!type || type === 'ETF' ? { fund: ['fund-holdings', 'fund-assets', 'fund-style', 'dividends', 'flow'] } : {}),
    events: ['categories'],
  }
  const selectedTab = panels[tab] ? tab : 'overview'
  const selections = panels[selectedTab]!
  const dataset = selections.includes(section) ? section : selections[0]
  const open = (symbol: string) => {
    if (!FUTU_CODE.test(symbol)) return
    onOpen(viewForFutu({ code: symbol }))
    onClose()
  }
  useEffect(() => {
    const element = dialog.current
    element?.showModal()
    return () => element?.close()
  }, [])
  return <dialog ref={dialog} className="workspace-symbol-dialog futu-data-dialog" aria-label={tr(['市场数据', 'Market data'])}
    onCancel={onClose} onClick={(event) => {
      if (event.target !== event.currentTarget) return
      const rect = event.currentTarget.getBoundingClientRect()
      if (event.clientX < rect.left || event.clientX > rect.right || event.clientY < rect.top || event.clientY > rect.bottom) onClose()
    }}>
    <header><div><h2>{name}</h2><small>{code} · {text(info?.exchange) || venue} · Futu</small></div>
      <button className="workspace-tool" type="button" aria-label={tr(['关闭', 'Close'])} onClick={onClose}><X size={19} /></button>
    </header>
    <nav className="workspace-symbol-kinds futu-data-tabs" aria-label={tr(['数据类别', 'Data type'])}>
      {(Object.keys(panels) as Tab[]).map((item) => <button type="button" key={item} aria-pressed={selectedTab === item}
        onClick={() => { setTab(item); setSection('') }}>{tr(TABS[item])}</button>)}
    </nav>
    {selections.length > 1 && <nav className="futu-data-subtabs" aria-label={tr(['数据表', 'Data series'])}>{selections.map((item) =>
      <button type="button" className="workspace-tool" key={item} aria-pressed={dataset === item} onClick={() => setSection(item)}>
        {tr(SECTIONS[item])}</button>)}</nav>}
    <div className="futu-data-content">
      {selectedTab === 'events' ? <Events onSymbol={open} /> : dataset === 'expirations'
        ? <OptionChain key={code} code={code} price={quote?.latest_price} onSymbol={open} />
        : <DatasetPane key={`${code}:${dataset}`} section={dataset} symbol={code} onSymbol={open} />}
    </div>
  </dialog>
}

export function ExtendedQuote({ quote, onSymbol }: { quote: StockQuote; onSymbol: (code: string) => void }) {
  const { tr } = useLanguage()
  const fields = quote.futu_fields ?? {}
  const applicable = Object.fromEntries(Object.entries(fields).filter(([key, value]) => {
    if (key === 'sec_status') return typeof value === 'string' && value !== 'N/A' && value !== 'NORMAL'
    if (key === 'dark_status') return typeof value === 'string' && value !== 'N/A'
    if (typeof value === 'string') return value.length > 0
    return Object.values(asFields(value)).some((item) => typeof item === 'number' && item !== 0 ||
      typeof item === 'string' && item !== '' && item !== '0' && item !== 'N/A')
  }))
  if (!Object.keys(applicable).length) return null
  return <details className="workspace-overview-section futu-extended-quote">
    <summary>{tr(['扩展行情', 'Extended quote'])}</summary>
    <RecordFields value={applicable} onSymbol={onSymbol} />
  </details>
}
