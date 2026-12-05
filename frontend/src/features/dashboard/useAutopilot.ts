import { createContext, useContext, useEffect, useState } from 'react'
import { ApiError, toErrorMessage } from '../../services/api'
import { autopilot, type AppliedPlan, type Capabilities, type Draft, type DraftPrice, type PolicyState, type Receipt, type RulePreview } from '../../services/autopilot'
import { cache, cached } from '../../services/workspaceSync'
import type { Snapshot } from '../../types/cloudWorkspace'
import type { Broker, TradingLine } from '../../types/trading'
import type { WorkspaceSymbol } from './workspacePreferences'

const prices: Record<DraftPrice, { text: string; color: string }> = {
  entry_price: { text: 'ENTRY', color: '#99aef3' },
  stop_loss_price: { text: 'SL', color: '#de7e95' },
  take_profit_price: { text: 'TP', color: '#7bc6a6' },
}
const priceKeys = Object.keys(prices) as DraftPrice[]

export function useAutopilot(owner: string | null, active: Snapshot | undefined, symbol: WorkspaceSymbol,
  acceptSnapshot: (snapshot: Snapshot) => void, refreshCloud: () => void) {
  const [enabled, setEnabled] = useState(false)
  const [capabilities, setCapabilities] = useState<Capabilities>()
  const [drafts, setDrafts] = useState<Draft[]>([])
  const [history, setHistory] = useState<AppliedPlan[]>([])
  const [receipt, setReceipt] = useState<Receipt>()
  const [proof, setProof] = useState<{ token: string; draft: Draft }>()
  const [rule, setRule] = useState<(RulePreview & { draft: Draft })>()
  const [canArm, setCanArm] = useState(false)
  const [drag, setDrag] = useState<{ id: string; price: number }>()
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [generation, refresh] = useState(0)

  useEffect(() => {
    const abort = new AbortController()
    setEnabled(false)
    setCapabilities(undefined)
    setDrafts([])
    setHistory([])
    setReceipt(undefined)
    setProof(undefined)
    setRule(undefined)
    setCanArm(false)
    setDrag(undefined)
    setError('')
    const key = `autopilot-capabilities:${owner}`
    async function load() {
      if (!owner) return
      let state: Capabilities | undefined
      try {
        state = await autopilot<Capabilities>('capabilities', 'GET', undefined, abort.signal)
        void cache(key, state).catch(() => {})
      } catch (error) {
        if (abort.signal.aborted || error instanceof ApiError && error.status < 500) return
        const saved = await cached<Capabilities>(key).catch(() => undefined)
        if (saved?.playbook_available) state = { ...saved, daemon_available: false }
      }
      if (state && !abort.signal.aborted) {
        setEnabled(state.enabled)
        setCapabilities(state)
      }
    }
    void load()
    window.addEventListener('online', load)
    return () => { window.removeEventListener('online', load); abort.abort() }
  }, [owner])

  useEffect(() => {
    if (!enabled || !owner) return
    const abort = new AbortController()
    let timer: number
    async function load() {
      try {
        const [orders, plans, policy] = await Promise.all([
          autopilot<Draft[]>('drafts', 'GET', undefined, abort.signal),
          autopilot<AppliedPlan[]>('plans', 'GET', undefined, abort.signal),
          autopilot<PolicyState>('policies/PAPER', 'GET', undefined, abort.signal).catch(() => undefined),
        ])
        if (!abort.signal.aborted) {
          setDrafts(orders)
          setHistory(plans)
          setCanArm(policy?.effective.autonomy_level === 'L3')
        }
      } catch (cause) {
        if (!abort.signal.aborted) setError(toErrorMessage(cause))
      } finally {
        if (!abort.signal.aborted) timer = window.setTimeout(() => void load(), 3000)
      }
    }
    void load()
    return () => { abort.abort(); window.clearTimeout(timer) }
  }, [enabled, generation, owner])

  async function run(action: () => Promise<void>) {
    if (busy) return
    setBusy(true)
    setError('')
    try { await action() }
    catch (cause) { setError(toErrorMessage(cause)) }
    finally { setBusy(false) }
  }
  function replace(draft: Draft) {
    setDrafts((previous) => [draft, ...previous.filter((item) => item.draft_id !== draft.draft_id)])
    refresh((value) => value + 1)
  }
  function matching(instrument: WorkspaceSymbol) {
    return instrument.expression ? [] : drafts.filter((item) => ['STAGED_PENDING', 'RULE_ARMED'].includes(item.status) &&
      item.market === instrument.market && item.symbol === instrument.code)
  }
  function lines(instrument: WorkspaceSymbol): TradingLine[] {
    return matching(instrument).flatMap((draft) => priceKeys.map((key) => ({
      id: `${draft.draft_id}:${key}`, price: draft[key], title: `${prices[key].text} · ${draft.recommended_qty}`,
      color: prices[key].color, draggable: !busy && draft.status === 'STAGED_PENDING', staged: true,
    })))
  }
  function dragSizing(draft: Draft) {
    const [id, field] = drag?.id.split(':') ?? []
    if (!drag || draft.draft_id !== id || !draft.risk_budget || draft.buying_power == null || !draft.lot_size) return null
    const entry = field === 'entry_price' ? drag.price : draft.entry_price
    const stop = field === 'stop_loss_price' ? drag.price : draft.stop_loss_price
    const target = field === 'take_profit_price' ? drag.price : draft.take_profit_price
    const direction = draft.side === 'BUY' ? 1 : -1
    const gap = (entry - stop) * direction
    const reward = (target - entry) * direction
    if (gap <= 0 || reward <= 0) return { quantity: 0, maxLoss: 0, ratio: 0 }
    const units = Math.min(draft.risk_budget / (gap + entry * .003), draft.buying_power / (entry * 1.002))
    const quantity = Number((Math.floor(units / draft.lot_size) * draft.lot_size).toPrecision(12))
    return { quantity, maxLoss: quantity * gap, ratio: reward / gap }
  }
  async function move(id: string, price: number) {
    const [key, field] = id.split(':')
    const draft = drafts.find((item) => item.draft_id === key)
    if (!draft || !priceKeys.includes(field as DraftPrice)) return
    setProof(undefined)
    const payload = { revision: draft.revision, entry_price: draft.entry_price,
      stop_loss_price: draft.stop_loss_price, take_profit_price: draft.take_profit_price, [field]: Number(price.toPrecision(10)) }
    await run(async () => replace(await autopilot<Draft>(`drafts/${key}`, 'PATCH', payload)))
  }
  return { enabled, capabilities, receipt, history, busy, error, proof, matching, lines, move, dragSizing,
    linkedLayout: (key: string) => run(async () => {
      if (!active?.version) throw new Error('Save the cloud workspace before applying a linked layout.')
      const link = await autopilot<Receipt>(`intelligence/${key}/layout`, 'POST', {
        workspace_id: active.workspace_id, workspace_version: active.version,
      })
      const next = await autopilot<Receipt>(`plans/${link.plan_id}/apply`, 'POST')
      setReceipt(next)
      if (next.workspace_reconstruction?.snapshot) acceptSnapshot(next.workspace_reconstruction.snapshot)
      refreshCloud()
      refresh((value) => value + 1)
    }),
    canArm, rule, closeRule: () => setRule(undefined),
    onDrag: (id?: string, price?: number) => setDrag(id != null && price != null ? { id, price } : undefined),
    closeProof: () => setProof(undefined),
    plan: (prompt: string, broker: Broker, model?: string | null) => run(async () => {
      if (symbol.expression) throw new Error('Select a tradable instrument.')
      setReceipt(await autopilot<Receipt>('plans', 'POST', {
        prompt, market: symbol.market, symbol: symbol.code, model: model ?? undefined, broker,
        workspace_id: active?.version ? active.workspace_id : undefined, workspace_version: active?.version || undefined,
      }))
    }),
    apply: (id: string) => run(async () => {
      const next = await autopilot<Receipt>(`plans/${id}/apply`, 'POST')
      setReceipt(next)
      if (next.workspace_reconstruction?.snapshot) acceptSnapshot(next.workspace_reconstruction.snapshot)
      setDrafts((previous) => [...next.staged_draft_orders, ...previous
        .filter((draft) => !next.staged_draft_orders.some((item) => item.draft_id === draft.draft_id))])
      refreshCloud()
      refresh((value) => value + 1)
    }),
    undo: (id: string) => run(async () => {
      const result = await autopilot<{ snapshot?: Snapshot }>(`plans/${id}/undo`, 'POST')
      if (result.snapshot) acceptSnapshot(result.snapshot)
      setReceipt((previous) => previous?.plan_id === id ? undefined : previous)
      setHistory((previous) => previous.filter((plan) => plan.plan_id !== id))
      setDrafts(await autopilot<Draft[]>('drafts'))
      refreshCloud()
      refresh((value) => value + 1)
    }),
    preview: (draft: Draft) => run(async () => {
      setProof(await autopilot<{ token: string; draft: Draft }>(`drafts/${draft.draft_id}/confirm-preview`, 'POST', { revision: draft.revision }))
    }),
    previewRule: (draft: Draft) => run(async () => {
      const review = await autopilot<RulePreview>(`drafts/${draft.draft_id}/rule-preview`, 'POST', { revision: draft.revision })
      setRule({ ...review, draft })
    }),
    armRule: () => run(async () => {
      if (!rule?.token) return
      await autopilot(`drafts/${rule.draft.draft_id}/arm-rule`, 'POST', {
        token: rule.token, revision: rule.draft.revision, confirmed: true,
      })
      replace({ ...rule.draft, status: 'RULE_ARMED', revision: rule.draft.revision + 1 })
      setRule(undefined)
    }),
    confirm: () => run(async () => {
      if (!proof) return
      replace(await autopilot<Draft>(`drafts/${proof.draft.draft_id}/confirm`, 'POST', {
        token: proof.token, revision: proof.draft.revision, confirmed: true,
      }))
      setProof(undefined)
    }),
    reject: (draft: Draft) => run(async () => {
      await autopilot(`drafts/${draft.draft_id}?revision=${draft.revision}`, 'DELETE')
      replace({ ...draft, status: 'REJECTED' })
    }),
  }
}

export const AutopilotContext = createContext<ReturnType<typeof useAutopilot> | undefined>(undefined)
export function useAutopilotContext() { return useContext(AutopilotContext) }
