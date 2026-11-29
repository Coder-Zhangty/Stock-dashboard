import { useEffect, useMemo, useState } from 'react'
import { ShieldCheck } from 'lucide-react'
import { useChatContext } from '../../../contexts/ChatContext'
import { useCloudWorkspace } from '../../../contexts/CloudWorkspaceContext'
import { useI18n } from '../../../i18n/I18nProvider'
import type { Drawing } from '../../../lib/chartDrawings'
import { requestJson, toErrorMessage } from '../../../services/api'
import type { ChartOrder, CorrelationMatrix, OrderType, RiskCheck, Side, TradePreview } from '../../../types/trading'
import { STUDIO_HEADERS } from '../useIndicatorStudio'
import { ACTIVE_ORDERS, TRADE, tradePost, type useTrading } from '../useTrading'
import type { WorkspaceSymbol } from '../workspacePreferences'

export default function TradingPanel({ trade, symbol, marks, drawing, signIn }: {
  trade: ReturnType<typeof useTrading>; symbol: WorkspaceSymbol; marks?: number; drawing?: Drawing; signIn: () => void
}) {
  const { isLoggedIn } = useChatContext()
  const { assets, editAssets } = useCloudWorkspace()
  const { t, locale } = useI18n()
  const [side, setSide] = useState<Side>('BUY')
  const [kind, setKind] = useState<OrderType>('LIMIT')
  const [reduce, setReduce] = useState(false)
  const [quantity, setQuantity] = useState('')
  const [entry, setEntry] = useState('')
  const [stop, setStop] = useState('')
  const [target, setTarget] = useState('')
  const riskPercent = assets?.trading.risk_percent ?? 1
  const [budget, setBudget] = useState(String(riskPercent))
  useEffect(() => { setBudget(String(riskPercent)) }, [riskPercent])
  const [risk, setRisk] = useState<{ key: string; result?: RiskCheck; error?: string }>()
  const [preview, setPreview] = useState<{ key: string; result: TradePreview }>()
  const [confirmLive, setConfirmLive] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [method, setMethod] = useState<'pearson' | 'spearman'>('pearson')
  const [matrix, setMatrix] = useState<{ key: string; data: CorrelationMatrix }>()
  const [editPrice, setEditPrice] = useState('')
  const number = new Intl.NumberFormat(locale, { maximumFractionDigits: 6 })
  const percent = new Intl.NumberFormat(locale, { style: 'percent', maximumFractionDigits: 2 })
  const context = { market: symbol.market, symbol: symbol.code, broker: trade.broker }
  const position = trade.current?.account?.positions.find((item) => item.market === symbol.market && item.symbol === symbol.code)
  const denom = symbol.market === 'CN' ? 'CNY' : symbol.market === 'HK' ? 'HKD' : symbol.market === 'CRYPTO'
    ? symbol.code.split('-').at(-1) ?? 'USD' : 'USD'
  const balance = trade.current?.account?.balances.find((item) => item.currency === denom)
  const orders = trade.current?.orders?.filter((item) => item.symbol === symbol.code && item.market === symbol.market) ?? []
  const reference = kind === 'MARKET' ? marks ?? 0 : Number(entry)
  const riskInput = { ...context, side, entry_price: reference, stop_loss_price: Number(stop),
    take_profit_price: target ? Number(target) : null, risk_per_trade_pct: Number(budget) / 100 }
  const riskKey = JSON.stringify(riskInput)
  const riskNow = risk?.key === riskKey ? risk.result : undefined
  const riskError = risk?.key === riskKey ? risk.error : undefined
  const orderKey = JSON.stringify([context, side, kind, reduce, entry, stop, target, budget, quantity])
  const review = preview?.key === orderKey ? preview.result : undefined
  const matrixKey = `${trade.broker}:${symbol.market}:${symbol.code}:${method}`
  const heatmap = matrix?.key === matrixKey ? matrix.data : undefined
  const positionKey = JSON.stringify(trade.current?.account?.positions.map(({ market, symbol, quantity }) => [market, symbol, quantity]))

  useEffect(() => {
    if (!drawing || drawing.kind !== 'long' && drawing.kind !== 'short' || !drawing.end || !drawing.third) return
    setSide(drawing.kind === 'long' ? 'BUY' : 'SELL')
    setKind('LIMIT')
    setReduce(false)
    setEntry(String(drawing.start.price))
    setStop(String(drawing.end.price))
    setTarget(String(drawing.third.price))
  }, [drawing])

  useEffect(() => {
    setEditPrice(trade.edit?.price == null ? '' : String(trade.edit.price))
  }, [trade.edit])

  const riskEnabled = isLoggedIn && !!balance && !symbol.expression && !reduce && reference > 0 && Number(stop) > 0
  useEffect(() => {
    if (!riskEnabled) return
    const abort = new AbortController()
    const timer = window.setTimeout(() => {
      tradePost<RiskCheck>('risk', JSON.parse(riskKey), abort.signal).then((result) => {
        if (!abort.signal.aborted) setRisk({ key: riskKey, result })
      }).catch((cause) => {
        if (!abort.signal.aborted) setRisk({ key: riskKey, error: toErrorMessage(cause) })
      })
    }, 500)
    return () => { abort.abort(); window.clearTimeout(timer) }
  }, [riskKey, riskEnabled, balance?.equity, balance?.buying_power, positionKey])

  const filled = useMemo(() => orders.filter((order) => !ACTIVE_ORDERS.has(order.status)).slice(0, 25), [orders])
  const active = orders.filter((order) => ACTIVE_ORDERS.has(order.status))

  async function run(operation: () => Promise<void>) {
    if (busy) return
    setBusy(true)
    setError('')
    setNotice('')
    try {
      await operation()
    } catch (cause) {
      setError(toErrorMessage(cause))
    } finally {
      setBusy(false)
    }
  }

  function previewOrder() {
    void run(async () => {
      const result = await tradePost<TradePreview>('preview', {
        ...context, side, order_type: kind, quantity: Number(quantity), entry_price: kind === 'MARKET' ? null : Number(entry),
        stop_loss_price: reduce ? null : Number(stop), take_profit_price: !reduce && target ? Number(target) : null,
        reduce_only: reduce, risk_per_trade_pct: Number(budget) / 100, client_id: crypto.randomUUID(),
      })
      setPreview({ key: orderKey, result })
      setConfirmLive(false)
    })
  }

  function confirmOrder() {
    if (!review) return
    void run(async () => {
      const result = await tradePost<ChartOrder>('orders', { token: review.token, confirm_live: confirmLive })
      setNotice(`${t(`trade.status.${result.status}`)} · ${result.order_id}`)
      setPreview(undefined)
      trade.reload()
    })
  }

  function submitEdit() {
    if (!trade.edit) return
    const { order, kind } = trade.edit
    void run(async () => {
      const url = `${TRADE}/orders/${order.order_id}`
      const params = new URLSearchParams({ broker: order.broker, revision: String(order.revision) })
      const result = await requestJson<ChartOrder>(kind === 'modify' ? `${url}?broker=${order.broker}` :
        `${url}${kind === 'acknowledge' ? '/acknowledge' : ''}?${params}`, {
        method: kind === 'modify' ? 'PATCH' : kind === 'cancel' ? 'DELETE' : 'POST', headers: STUDIO_HEADERS,
        ...(kind === 'modify' ? { body: JSON.stringify({ revision: order.revision, price: Number(editPrice) }) } : {}),
      })
      setNotice(`${t(`trade.status.${result.status}`)} · ${result.order_id}`)
      trade.setEdit(undefined)
      trade.reload()
    })
  }

  if (!isLoggedIn) return <div className="workspace-studio">
    <p>{t('trade.login')}</p><button type="button" className="workspace-tool studio-primary" onClick={signIn}>{t('studio.signIn')}</button>
  </div>

  return <div className="workspace-studio advanced-panel">
    <section className="studio-section">
      <div className="studio-context"><ShieldCheck size={15} />{symbol.code} · {denom}</div>
      <label className="studio-field">{t('trade.broker')}<select value={trade.broker} disabled={busy} onChange={(event) => {
        trade.setBroker(event.target.value as typeof trade.broker); setPreview(undefined)
      }}>{trade.brokers.map((broker) => <option value={broker} key={broker}>{broker === 'PAPER' ? t('trade.paper') : broker}</option>)}</select></label>
      {!!trade.current?.error && <p role="alert" className="studio-error">{trade.current.error}</p>}
      {!trade.current && <p role="status">{t('trade.loading')}</p>}
      {balance && <dl className="micro-metrics">
        <div><dt>{t('studio.equity')}</dt><dd>{number.format(balance.equity)}</dd></div>
        <div><dt>{t('replay.cash')}</dt><dd>{number.format(balance.cash)}</dd></div>
        <div><dt>{t('trade.buyingPower')}</dt><dd>{number.format(balance.buying_power)}</dd></div>
        {balance.margin_used != null && <div><dt>{t('trade.margin')}</dt><dd>{number.format(balance.margin_used)}</dd></div>}
      </dl>}
      {position && <div className="alert-card"><strong>{t('replay.position')} · {number.format(position.quantity)}</strong>
        <p>{t('trade.basis')}: {position.average_price > 0 ? number.format(position.average_price) : '—'} · P&L {
          position.unrealized_pnl == null ? '—' : `${number.format(position.unrealized_pnl)} (${percent.format(position.pnl_pct ?? 0)})`}</p>
        <button type="button" className="workspace-tool" onClick={() => {
          setSide(position.quantity > 0 ? 'SELL' : 'BUY'); setReduce(true); setQuantity(String(Math.abs(position.quantity))); setKind('LIMIT')
          setEntry(String(marks ?? position.mark ?? ''))
        }}>{t('trade.closePosition')}</button>
      </div>}
    </section>
    {(error || notice) && <p role={error ? 'alert' : 'status'} className={error ? 'studio-error' : undefined}>{error || notice}</p>}
    <form className="studio-section" onSubmit={(event) => { event.preventDefault(); previewOrder() }}>
      <h3>{t('trade.ticket')}</h3>
      {symbol.expression && <p>{t('studio.synthetic')}</p>}
      <div className="studio-settings">
        <label className="studio-field">{t('studio.side')}<select value={side} onChange={(event) => setSide(event.target.value as Side)}>
          <option value="BUY">{t('studio.buy')}</option><option value="SELL">{t('studio.sell')}</option>
        </select></label>
        <label className="studio-field">{t('trade.type')}<select value={kind} onChange={(event) => setKind(event.target.value as OrderType)}>
          {(['LIMIT', 'MARKET', 'STOP'] as const).map((item) => <option key={item} value={item}>{t(`trade.type.${item}`)}</option>)}
        </select></label>
        {kind !== 'MARKET' && <label className="studio-field">{t('trade.entry')}<input required type="number" step="any" min="0.000001"
          placeholder={marks == null ? '' : String(marks)} value={entry} onChange={(event) => setEntry(event.target.value)} /></label>}
        <label className="studio-field">{t('trade.quantity')}<input required type="number" step="any" min="0.000001" value={quantity}
          onChange={(event) => setQuantity(event.target.value)} /></label>
        {!reduce && <>
          <label className="studio-field">{t('replay.stop')}<input required type="number" step="any" min="0.000001" value={stop}
            onChange={(event) => setStop(event.target.value)} /></label>
          <label className="studio-field">{t('replay.target')}<input type="number" step="any" min="0.000001" value={target}
            onChange={(event) => setTarget(event.target.value)} /></label>
          <label className="studio-field">{t('trade.budget')}<input required type="number" min=".01" max="5" step="any" value={budget}
            onChange={(event) => {
              const value = event.target.value
              setBudget(value)
              const risk_percent = Number(value)
              if (risk_percent >= .01 && risk_percent <= 5) editAssets((previous) => ({ ...previous, trading: { ...previous.trading, risk_percent } }))
            }} /></label>
        </>}
      </div>
      <label className="studio-refine"><input type="checkbox" checked={reduce} onChange={(event) => setReduce(event.target.checked)} />{t('trade.reduce')}</label>
      {!reduce && riskError && <p role="alert" className="studio-error">{riskError}</p>}
      {riskNow && !reduce && <div className="alert-card">
        <dl className="micro-metrics">
          <div><dt>ATR(14)</dt><dd>{riskNow.atr_14 == null ? '—' : number.format(riskNow.atr_14)}</dd></div>
          <div><dt>{t('trade.suggested')}</dt><dd>{number.format(riskNow.recommended_qty)}</dd></div>
          <div><dt>{t('trade.riskAmount')}</dt><dd>{number.format(riskNow.max_loss_amount)}</dd></div>
          <div><dt>{t('trade.nominal')}</dt><dd>{percent.format(riskNow.nominal_weight)}</dd></div>
          <div><dt>{t('studio.payoff')}</dt><dd>{riskNow.risk_reward_ratio == null ? '—' : number.format(riskNow.risk_reward_ratio)}</dd></div>
          <div><dt>{t('trade.maxCorrelation')}</dt><dd>{riskNow.portfolio_max_correlation == null ? '—' : number.format(riskNow.portfolio_max_correlation)}</dd></div>
        </dl>
        {riskNow.risk_warnings.map((warning) => <p className="studio-error" key={warning}>{t(`trade.warning.${warning}`)}</p>)}
        <button type="button" className="workspace-tool" disabled={!riskNow.recommended_qty || !riskNow.data_complete || riskNow.correlation_block}
          onClick={() => setQuantity(String(riskNow.recommended_qty))}>{t('trade.useQty')}</button>
      </div>}
      <button type="submit" className="workspace-tool studio-primary" disabled={busy || !!symbol.expression || !!trade.current?.error
        || !trade.current?.account || (!reduce && !!riskNow && (!riskNow.data_complete || riskNow.correlation_block))}>{t('trade.preview')}</button>
    </form>
    {review && <section className="studio-section alert-card" aria-label={t('trade.confirm')}>
      <strong>{trade.broker === 'PAPER' ? t('trade.paper') : t('trade.live')} · {side} · {quantity} · {number.format(review.estimated_price)}</strong>
      <p>{t('trade.previewTtl')}</p>
      {review.live && <label className="studio-refine"><input type="checkbox" checked={confirmLive}
        onChange={(event) => setConfirmLive(event.target.checked)} />{t('trade.liveConsent')}</label>}
      <div className="studio-actions">
        <button className="workspace-tool studio-primary" type="button" disabled={busy || review.live && !confirmLive} onClick={confirmOrder}>{t('trade.confirm')}</button>
        <button className="workspace-tool" type="button" onClick={() => setPreview(undefined)}>{t('studio.cancel')}</button>
      </div>
    </section>}
    {trade.edit && <form className="studio-section alert-card" aria-label={t('trade.amend')}
      onSubmit={(event) => { event.preventDefault(); submitEdit() }}>
      <strong>{t(`trade.${trade.edit.kind}`)} · {trade.edit.order.bracket ?? trade.edit.order.order_type} · {trade.edit.order.side}</strong>
      {trade.edit.kind === 'modify' && <label className="studio-field">{t('trade.newPrice')}<input required type="number" min="0.000001" step="any"
        value={editPrice} onChange={(event) => setEditPrice(event.target.value)} /></label>}
      {trade.edit.order.venue_notice && <p className="trade-venue-notice">{trade.edit.order.venue_notice}</p>}
      {trade.broker !== 'PAPER' && <p>{t('trade.liveConsent')}</p>}
      <div className="studio-actions">
        <button type="submit" className="workspace-tool studio-primary" disabled={busy}>{t('trade.confirm')}</button>
        <button type="button" className="workspace-tool" onClick={() => trade.setEdit(undefined)}>{t('studio.cancel')}</button>
      </div>
    </form>}
    <section className="studio-section">
      <h3>{t('trade.orders')}</h3>
      {!active.length && <p>{t('trade.noOrders')}</p>}
      {active.map((order) => <article className="alert-card" key={order.order_id}>
        <strong>{order.bracket ?? t(`trade.type.${order.order_type}`)} · {order.side} {number.format(order.quantity)}</strong>
        <p>{order.entry_price == null ? '—' : number.format(order.entry_price)} · {t(`trade.status.${order.status}`)}</p>
        <div className="studio-actions">
          {order.status === 'NEEDS_CONFIRMATION' ? <button className="workspace-tool" type="button" onClick={() => trade.setEdit({ order, kind: 'acknowledge' })}>{t('trade.acknowledge')}</button>
            : !order.read_only && ['OPEN', 'PARTIAL'].includes(order.status) && <>
              {order.order_type !== 'MARKET' && <button className="workspace-tool" type="button" onClick={() => trade.amend(order.order_id)}>{t('trade.modify')}</button>}
              {order.bracket !== 'SL' && <button className="workspace-tool" type="button" onClick={() => trade.setEdit({ order, kind: 'cancel' })}>{t('trade.cancel')}</button>}
            </>}
        </div>
      </article>)}
      {!!filled.length && <details><summary>{t('trade.history')}</summary>
        {filled.map((order) => <p key={order.order_id}>{order.side} {order.filled_qty}/{order.quantity} · {
          order.filled_price != null ? number.format(order.filled_price) : '—'} · {t(`trade.status.${order.status}`)}</p>)}
      </details>}
    </section>
    <section className="studio-section">
      <h3>{t('trade.matrix')}</h3>
      <label className="studio-field">{t('trade.method')}<select value={method} onChange={(event) => setMethod(event.target.value as typeof method)}>
        <option value="pearson">Pearson</option><option value="spearman">Spearman</option>
      </select></label>
      <button type="button" className="workspace-tool" onClick={() => void run(async () => {
        const data = await tradePost<CorrelationMatrix>('correlation', { broker: trade.broker, method,
          assets: symbol.expression ? [] : [{ market: symbol.market, symbol: symbol.code }] })
        setMatrix({ key: matrixKey, data })
      })} disabled={busy}>{t('trade.refreshMatrix')}</button>
      {heatmap && <div className="studio-fills heatmap">
        <table><thead><tr><th>{heatmap.method}</th>{heatmap.assets.map((item) => <th key={`${item.market}:${item.symbol}`}>{item.symbol}</th>)}</tr></thead>
          <tbody>{heatmap.coefficients.map((row, i) => <tr key={`${heatmap.assets[i].market}:${heatmap.assets[i].symbol}`}>
            <th>{heatmap.assets[i].symbol}</th>
            {row.map((value, j) => <td key={j} title={`${heatmap.samples[i][j]} ${t('studio.bars')}`}
              style={{ background: value == null ? undefined : `rgb(${value >= 0 ? '176 82 122' : '64 142 139'} / ${Math.min(.85, Math.abs(value))})` }}>
              {value == null ? '—' : value.toFixed(2)}</td>)}
          </tr>)}</tbody></table>
      </div>}
    </section>
  </div>
}
