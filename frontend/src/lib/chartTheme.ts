import { ColorType } from 'lightweight-charts'

export const CHART_COLORS = {
  bg: '#101010',
  bgSecondary: '#141414',
  text: '#b8b8b8',
  textSecondary: '#929292',
  grid: '#191919',
  border: '#292929',
  up: '#ef4444',
  down: '#22c55e',
  upTransparent: '#ef444477',
  downTransparent: '#22c55e77',
  gold: '#fbbf24',
  purple: '#a78bfa',
  cyan: '#22d3ee',
  pink: '#f472b6',
  amber: '#f59e0b',
  rose: '#fb7185',
  white: '#ffffff',
} as const

export function readChartTheme(element: HTMLElement) {
  const styles = getComputedStyle(element)
  const color = (name: string, fallback: string) => styles.getPropertyValue(`--chart-canvas-${name}`).trim() || fallback
  const background = color('bg', CHART_COLORS.bg)
  const textColor = color('text', CHART_COLORS.text)
  const grid = color('grid', CHART_COLORS.grid)
  const borderColor = color('border', CHART_COLORS.border)
  return {
    layout: { background: { type: ColorType.Solid as const, color: background }, textColor, panes: { separatorColor: borderColor } },
    grid: { vertLines: { color: grid }, horzLines: { color: grid } },
    timeScale: { borderColor },
    rightPriceScale: { borderColor },
    line: color('line', textColor),
    average: color('average', CHART_COLORS.amber),
  }
}

export const TRADING_COLORS = { teal: '#389d90', red: '#dc687b' } as const

export const MA_DEFS = [
  { key: 'ma5' as const, label: 'MA5', color: CHART_COLORS.gold },
  { key: 'ma10' as const, label: 'MA10', color: CHART_COLORS.purple },
  { key: 'ma20' as const, label: 'MA20', color: CHART_COLORS.cyan },
  { key: 'ma60' as const, label: 'MA60', color: CHART_COLORS.pink },
]

export const BOLL_COLORS = {
  up: CHART_COLORS.upTransparent,
  mid: CHART_COLORS.amber,
  low: CHART_COLORS.downTransparent,
}

export const KDJ_COLORS = [CHART_COLORS.gold, CHART_COLORS.purple, CHART_COLORS.rose]

export const RSI_COLORS: Record<string, string> = {
  rsi6: CHART_COLORS.gold,
  rsi12: CHART_COLORS.purple,
  rsi24: CHART_COLORS.cyan,
}
