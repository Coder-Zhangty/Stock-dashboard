import type { MarketContextState } from '../../contexts/ChatContext'

interface Props {
  context: MarketContextState
}

export default function ContextIndicator({ context }: Props) {
  if (context.type === 'none') return null

  return (
    <span title={context.label} className="inline-flex max-w-[55%] min-w-0 items-center gap-1 rounded-full border border-[rgb(var(--border))] bg-[rgb(var(--surface))] px-2 py-0.5 text-[10px] font-medium text-[rgb(var(--muted))]">
      <span aria-hidden="true" className="h-1.5 w-1.5 shrink-0 rounded-full bg-[rgb(var(--accent))]" />
      <span className="truncate">{context.label}</span>
    </span>
  )
}
