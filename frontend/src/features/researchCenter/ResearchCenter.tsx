import { lazy, Suspense, useEffect, useRef, useState } from 'react'
import { X } from 'lucide-react'
import type { WatchlistItem } from '../../types'
import { MODULES, TARGET_KEY, researchModuleEnabled, type ArchiveEntry, type Capabilities, type EventRow, type Module, type Target } from './contracts'
import Calendar from './Calendar'
import F10 from './F10'
import Macro from './Macro'
import Screener from './Screener'
import Institutional from './Institutional'
import Sentiment from './Sentiment'
import { useResearchText } from './shared'
import './researchCenter.css'

const HoldingsPanel = lazy(() => import('./HoldingsPanel'))
const ResearchDocuments = lazy(() => import('./ResearchDocuments'))
const DailyReview = lazy(() => import('./DailyReview'))
const IndustryWorkflow = lazy(() => import('./IndustryWorkflow'))
const ResearchArchive = lazy(() => import('./ResearchArchive'))

export default function ResearchCenter({ initial, symbol, cryptoCode, capabilities, watchlist, signedIn, signIn, model, close, open, add, mount }: {
  initial: Module; symbol?: Target; capabilities: Capabilities; watchlist: WatchlistItem[]; signedIn: boolean
  cryptoCode?: string
  signIn: () => void; model?: string | null; close: () => void
  open: (target: Target, event?: EventRow) => void; add: (target: Target, name: string) => Promise<void>
  mount: (indicator: string) => void
}) {
  const { tr } = useResearchText()
  const [mode, setMode] = useState(initial)
  const [target, setTarget] = useState(symbol)
  const [industry, setIndustry] = useState<string>()
  const [archived, setArchived] = useState<ArchiveEntry>()
  const [visitedArchive, setVisitedArchive] = useState(initial === 'archive')
  const dialog = useRef<HTMLDialogElement>(null)
  useEffect(() => {
    const element = dialog.current
    const previous = document.activeElement
    element?.showModal()
    return () => {
      element?.close()
      if (previous instanceof HTMLElement && previous.isConnected) previous.focus({ preventScroll: true })
    }
  }, [])
  const names = {
    f10: tr('个股 F10', 'Company F10'), calendar: tr('事件日历', 'Event calendar'),
    screen: tr('跨市场选股', 'Cross-market screener'), macro: tr('宏观与行业', 'Macro and industries'),
    institutional: tr('机构投研', 'Institutional'), sentiment: tr('市场情绪', 'Market sentiment'),
    portfolio: tr('组合持仓', 'Portfolio'),
    research_library: tr('个人研报库', 'Research documents'),
    daily_review: tr('每日复盘', 'Daily review'),
    industry_workflow: tr('产业研究', 'Industry research'),
    archive: tr('研究档案', 'Research archive'),
  }
  function openArchiveRecord(record: ArchiveEntry) {
    setArchived(record)
    if (record.market && record.code) setTarget({ market: record.market, code: record.code })
    setMode(record.kind === 'note' ? 'industry_workflow' : record.kind === 'criterion' ? 'calendar' : 'f10')
  }
  const archivedRun = archived && archived.kind !== 'note' && archived.kind !== 'criterion' ? {
    id: archived.record_id,
    tab: archived.kind === 'backtest' ? 'backtest' as const : archived.kind === 'event_study' ? 'eventStudy' as const : 'deep' as const,
  } : undefined
  return <dialog ref={dialog} className="research-center-dialog" data-module={mode} aria-label={tr('投研中心', 'Research center')}
    onCancel={(event) => { if (event.target === event.currentTarget) { event.preventDefault(); close() } }}>
    <header className="research-center-header">
      <h2>{tr('投研中心', 'Research center')}</h2>
      <button type="button" className="workspace-tool" onClick={close} aria-label={tr('关闭投研中心', 'Close research center')}>
        <X size={21} /></button>
    </header>
    <nav className="research-center-modules" aria-label={tr('投研模块', 'Research modules')}>
      {MODULES.filter((item) => researchModuleEnabled(capabilities, item)).map((item) => <button key={item} type="button"
        className="workspace-tool" aria-pressed={mode === item} onClick={() => {
          if (item === 'archive') setVisitedArchive(true)
          setArchived(undefined)
          setMode(item)
        }}>{names[item]}</button>)}
    </nav>
    <div className="research-center-body">
      {archived && mode !== 'archive' && <button type="button" className="workspace-tool"
        onClick={() => { setArchived(undefined); setMode('archive') }}>{tr('返回研究档案', 'Back to research archive')}</button>}
      {mode === 'f10' && (target ? <F10 key={`${TARGET_KEY(target)}:${archivedRun?.id ?? ''}`} symbol={target} capabilities={capabilities}
        watchlist={watchlist} signedIn={signedIn} signIn={signIn} model={model} open={open} archivedRun={archivedRun} /> :
        <p>{tr('请从股票图表或自选打开 F10。', 'Open F10 from an equity chart or watchlist.')}</p>)}
      {mode === 'calendar' && <Calendar signedIn={signedIn} open={open} criteriaAvailable={capabilities.workflow?.criteria}
        pushAvailable={capabilities.workflow?.criteria_push} portfolioAvailable={capabilities.features.portfolio} target={target}
        initialCriterion={archived?.kind === 'criterion' ? archived.record_id : undefined} />}
      {mode === 'screen' && <Screener target={target} signedIn={signedIn} industry={industry} explainAvailable={capabilities.screen_explain}
        portfolioAvailable={capabilities.features.portfolio}
        open={(item, research) => {
          if (research && capabilities.features.f10) { setTarget(item); setMode('f10') }
          else open(item)
        }} add={add} />}
      {mode === 'macro' && <Macro open={open} filter={(id) => {
        if (capabilities.features.screen) { setIndustry(id); setMode('screen') }
      }} />}
      {mode === 'institutional' && (target ? <Institutional target={target} signedIn={signedIn} signIn={signIn} model={model} mount={mount} /> :
        <p>{tr('请从股票图表进入。', 'Open institutional research from an equity chart.')}</p>)}
      {mode === 'sentiment' && <Sentiment symbol={target} cryptoCode={cryptoCode} initialMarket={cryptoCode ? 'CRYPTO' : target?.market} mount={mount} />}
      {mode === 'portfolio' && capabilities.features.portfolio && (signedIn ? <Suspense fallback={null}>
        <HoldingsPanel open={open} />
      </Suspense> : <button type="button" className="workspace-tool" onClick={signIn}>{tr('登录查看组合', 'Sign in to view portfolios')}</button>)}
      {mode === 'research_library' && capabilities.features.research_library && (signedIn ? <Suspense fallback={null}>
        <ResearchDocuments allowModel={capabilities.workflow?.document_model} allowOcr={capabilities.workflow?.document_ocr}
          allowEmbeddings={capabilities.workflow?.document_embeddings} />
      </Suspense> : <button type="button" className="workspace-tool" onClick={signIn}>{tr('登录查看研报库', 'Sign in to view your documents')}</button>)}
      {mode === 'daily_review' && capabilities.features.daily_review && <Suspense fallback={null}><DailyReview open={open} /></Suspense>}
      {mode === 'industry_workflow' && capabilities.industry_workflow && <Suspense fallback={null}>
        <IndustryWorkflow privateNotes={signedIn && !!capabilities.workflow?.enabled}
          initialTopic={archived?.kind === 'note' ? archived.topic ?? undefined : undefined}
          initialNote={archived?.kind === 'note' ? archived.record_id : undefined} />
      </Suspense>}
      {visitedArchive && capabilities.workflow?.archive && signedIn && <div hidden={mode !== 'archive'}>
        <Suspense fallback={null}><ResearchArchive visible={mode === 'archive'} open={openArchiveRecord} /></Suspense>
      </div>}
      {mode === 'archive' && !signedIn && <button type="button" className="workspace-tool" onClick={signIn}>
        {tr('登录查看档案', 'Sign in to view your archive')}</button>}
    </div>
  </dialog>
}
