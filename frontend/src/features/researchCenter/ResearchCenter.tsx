import { useEffect, useRef, useState } from 'react'
import { X } from 'lucide-react'
import type { WatchlistItem } from '../../types'
import { MODULES, TARGET_KEY, type Capabilities, type EventRow, type Module, type Target } from './contracts'
import Calendar from './Calendar'
import F10 from './F10'
import Macro from './Macro'
import Screener from './Screener'
import Institutional from './Institutional'
import Sentiment from './Sentiment'
import { useResearchText } from './shared'
import './researchCenter.css'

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
  }
  return <dialog ref={dialog} className="research-center-dialog" data-module={mode} aria-label={tr('投研中心', 'Research center')}
    onCancel={(event) => { if (event.target === event.currentTarget) { event.preventDefault(); close() } }}>
    <header className="research-center-header">
      <h2>{tr('投研中心', 'Research center')}</h2>
      <button type="button" className="workspace-tool" onClick={close} aria-label={tr('关闭投研中心', 'Close research center')}>
        <X size={21} /></button>
    </header>
    <nav className="research-center-modules" aria-label={tr('投研模块', 'Research modules')}>
      {MODULES.filter((item) => capabilities.features[item]).map((item) => <button key={item} type="button"
        className="workspace-tool" aria-pressed={mode === item} onClick={() => setMode(item)}>{names[item]}</button>)}
    </nav>
    <div className="research-center-body">
      {mode === 'f10' && (target ? <F10 key={TARGET_KEY(target)} symbol={target} capabilities={capabilities}
        watchlist={watchlist} signedIn={signedIn} signIn={signIn} model={model} open={open} /> :
        <p>{tr('请从股票图表或自选打开 F10。', 'Open F10 from an equity chart or watchlist.')}</p>)}
      {mode === 'calendar' && <Calendar signedIn={signedIn} open={open} />}
      {mode === 'screen' && <Screener target={target} signedIn={signedIn} industry={industry}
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
    </div>
  </dialog>
}
