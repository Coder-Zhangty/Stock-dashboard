import { useEffect, useRef, useState } from 'react'
import { X } from 'lucide-react'
import { useI18n } from '../../i18n/I18nProvider'
import { requestJson, toErrorMessage } from '../../services/api'
import type { CardSummary, CatalogPage, KnowledgeCard } from './contracts'
import { KNOWLEDGE_CARDS_API, requestKnowledgeCard } from './knowledgeApi'
import { MiniCanvasAnimationPlayer } from './MiniCanvasAnimationPlayer'
import './knowledge.css'

const PAGE = 24
const CATEGORIES = {
  INDICATOR: ['Technicals', 'Financials'],
  PATTERN: ['单根 K 线', '组合 K 线', '几何结构与中继', '谐波与价格行为', '缺口与量价'],
}

export default function KnowledgeLibrary({ initial, close }: { initial?: string; close: () => void }) {
  const { t, locale } = useI18n()
  const zh = locale.startsWith('zh')
  const dialog = useRef<HTMLDialogElement>(null)
  const detailPane = useRef<HTMLElement>(null)
  const selectFirstCard = useRef(!initial)
  const [kind, setKind] = useState<CardSummary['card_type']>(initial && !initial.startsWith('pat_') ? 'INDICATOR' : 'PATTERN')
  const [category, setCategory] = useState('')
  const [query, setQuery] = useState('')
  const [offset, setOffset] = useState(0)
  const [page, setPage] = useState<CatalogPage>()
  const [selected, setSelected] = useState(initial)
  const [mobilePreview, setMobilePreview] = useState(!!initial)
  const [detail, setDetail] = useState<KnowledgeCard>()
  const [listError, setListError] = useState('')
  const [detailError, setDetailError] = useState('')
  const [loading, setLoading] = useState(true)
  const [layer, setLayer] = useState<'guide' | 'quant'>('guide')
  const [retry, setRetry] = useState(0)

  useEffect(() => {
    const node = dialog.current
    if (node && !node.open) node.showModal()
    return () => node?.close()
  }, [])

  useEffect(() => {
    const controller = new AbortController()
    setLoading(true)
    setListError('')
    const delay = window.setTimeout(() => {
      const args = new URLSearchParams({ kind, q: query.trim(), offset: String(offset), limit: String(PAGE) })
      if (category) args.set('category', category)
      void requestJson<CatalogPage>(`${KNOWLEDGE_CARDS_API}?${args}`, { signal: controller.signal, cache: 'no-store' }).then((value) => {
        if (controller.signal.aborted) return
        setPage(value)
        if (selectFirstCard.current && value.items.length) {
          selectFirstCard.current = false
          setSelected(value.items[0].card_id)
        }
      }).catch((error: unknown) => {
        if (!controller.signal.aborted) setListError(toErrorMessage(error))
      }).finally(() => {
        if (!controller.signal.aborted) setLoading(false)
      })
    }, query ? 180 : 0)
    return () => { controller.abort(); window.clearTimeout(delay) }
  }, [kind, category, query, offset, retry])

  useEffect(() => {
    if (!selected) { setDetail(undefined); return }
    const controller = new AbortController()
    setDetail(undefined)
    setDetailError('')
    setLayer('guide')
    if (detailPane.current) detailPane.current.scrollTop = 0
    void requestKnowledgeCard(selected, controller.signal).then((value) => {
      if (!controller.signal.aborted) setDetail(value)
    }).catch((error: unknown) => { if (!controller.signal.aborted) setDetailError(toErrorMessage(error)) })
    return () => controller.abort()
  }, [selected, retry])

  return <dialog ref={dialog} aria-labelledby="knowledge-title" className="knowledge-dialog" data-preview={mobilePreview}
    onCancel={(event) => { event.preventDefault(); close() }} onClick={(event) => { if (event.target === dialog.current) close() }}>
    <div className="knowledge-shell">
      <header>
        <div><h2 id="knowledge-title">{t('knowledge.title')}</h2>
          <small>{page ? `${page.counts.INDICATOR ?? 0} ${t('knowledge.INDICATOR')} · ${page.counts.PATTERN ?? 0} ${t('knowledge.PATTERN')} · ${t(`knowledge.${page.source}`)}` : t('knowledge.subtitle')}</small></div>
        <button type="button" className="workspace-tool" aria-label={t('workspace.close')} onClick={close}><X size={18} /></button>
      </header>
      <div className="knowledge-columns">
        <section className="knowledge-list">
          <div className="knowledge-actions">
            {(['PATTERN', 'INDICATOR'] as const).map((type) => <button type="button" key={type} className="workspace-tool" aria-pressed={kind === type}
              onClick={() => { setKind(type); setCategory(''); setOffset(0) }}>{t(`knowledge.${type}`)}</button>)}
          </div>
          <input type="search" aria-label={t('knowledge.search')} placeholder={t('knowledge.search')} value={query} maxLength={160}
            onChange={(event) => { setQuery(event.target.value); setOffset(0) }} />
          <select aria-label={t('knowledge.category')} value={category} onChange={(event) => { setCategory(event.target.value); setOffset(0) }}>
            <option value="">{t('knowledge.category')}</option>
            {CATEGORIES[kind].map((item) => <option key={item} value={item}>{item}</option>)}
          </select>
          {listError ? <p role="alert">{listError} <button type="button" onClick={() => setRetry(retry + 1)}>{t('workspace.retryDrawings')}</button></p>
            : loading ? <p role="status">{t('workspace.loadingChart')}</p>
              : !page?.items.length ? <p>{t('knowledge.noResults')}</p>
                : <ul>{page.items.map((card) => <li key={card.card_id}>
                  <button type="button" aria-current={selected === card.card_id} onClick={() => {
                    selectFirstCard.current = false
                    setSelected(card.card_id)
                    setMobilePreview(true)
                  }}>
                    <span>{zh ? card.name_zh : card.name_en}</span><small>{card.subcategory}</small>
                  </button>
                </li>)}</ul>}
          {!!page?.total && <div className="knowledge-actions knowledge-pagination">
            <button type="button" className="workspace-tool" disabled={offset === 0 || loading} onClick={() => setOffset(Math.max(0, offset - PAGE))}>{t('knowledge.previous')}</button>
            <span>{offset + 1}–{Math.min(offset + PAGE, page.total)} / {page.total}</span>
            <button type="button" className="workspace-tool" disabled={offset + PAGE >= page.total || loading} onClick={() => setOffset(offset + PAGE)}>{t('knowledge.next')}</button>
          </div>}
        </section>
        <section className="knowledge-detail" ref={detailPane}>
          {selected && <button type="button" className="workspace-tool knowledge-back" onClick={() => {
            setSelected(undefined)
            setMobilePreview(false)
          }}>{t('knowledge.back')}</button>}
          {detailError ? <p role="alert">{detailError} <button type="button" onClick={() => setRetry(retry + 1)}>{t('workspace.retryDrawings')}</button></p>
            : detail && detail.card_id === selected ? <>
              <div className="knowledge-card-heading">
                <h3>{zh ? detail.name_zh : detail.name_en}</h3>
                <p className="knowledge-muted">{detail.subcategory} · {detail.difficulty}</p>
              </div>
              <div className="knowledge-actions">
                {(['guide', 'quant'] as const).map((item) => <button type="button" key={item} className="workspace-tool"
                  aria-pressed={layer === item} onClick={() => setLayer(item)}>{t(`knowledge.${item}`)}</button>)}
              </div>
              {layer === 'guide' ? <>
                <div className="knowledge-intro">
                  <p><strong>{t('knowledge.analogy')}</strong> {detail.intuitive_guide.analogy}</p>
                  <p>{detail.intuitive_guide.why_it_works}</p>
                </div>
                <MiniCanvasAnimationPlayer key={`${detail.card_id}:${mobilePreview}`} script={detail.intuitive_guide.animation_script} />
              </> : <div className="knowledge-spec">
                <h4>{t('knowledge.rules')}</h4><p>{detail.quant_rag_spec.formula || detail.quant_rag_spec.geometric_rules}</p>
                <h4>{t('knowledge.confluence')}</h4><ul>{detail.quant_rag_spec.synergy_indicators.map((rule) => <li key={rule}>{rule}</li>)}</ul>
                <h4>{t('knowledge.entry')}</h4><p>{detail.quant_rag_spec.entry_and_stop.entry_trigger}</p>
                <h4>{t('knowledge.invalidation')}</h4><p>{detail.quant_rag_spec.entry_and_stop.invalidation_stop}</p>
                {!!detail.quant_rag_spec.pitfalls.length && <p>{detail.quant_rag_spec.pitfalls.join(' ')}</p>}
                <small>{detail.provenance.join(' · ')}</small>
              </div>}
            </> : <p role={selected ? 'status' : undefined}>{t(selected ? 'workspace.loadingChart' : 'knowledge.choose')}</p>}
        </section>
      </div>
    </div>
  </dialog>
}
