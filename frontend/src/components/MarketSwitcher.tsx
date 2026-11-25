export type Market = 'CN' | 'HK' | 'US'

const MARKETS: { key: Market; label: string }[] = [
  { key: 'CN', label: '沪深' },
  { key: 'HK', label: '港股' },
  { key: 'US', label: '美股' },
]

interface Props {
  current: Market
  onChange: (m: Market) => void
}

export default function MarketSwitcher({ current, onChange }: Props) {
  return (
    <div className="terminal-segmented">
      {MARKETS.map(({ key, label }) => (
        <button
          key={key}
          type="button"
          onClick={() => onChange(key)}
          aria-pressed={current === key}
        >
          {label}
        </button>
      ))}
    </div>
  )
}
