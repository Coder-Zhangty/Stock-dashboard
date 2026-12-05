import type { WorkspaceSymbol } from '../features/dashboard/workspacePreferences'

export type Broker = 'PAPER' | 'IBKR' | 'FUTU' | 'CCXT' | 'TIGER' | 'QMT' | 'PTRADE'
export type Side = 'BUY' | 'SELL'
export type OrderType = 'MARKET' | 'LIMIT' | 'STOP'
export type OrderStatus = 'OPEN' | 'PARTIAL' | 'FILLED' | 'CANCELLED' | 'REJECTED' | 'NEEDS_CONFIRMATION' | 'CANCEL_PENDING' | 'SENDING' | 'UNKNOWN'
export type Asset = { market: WorkspaceSymbol['market']; symbol: string }
export type Position = Asset & {
  quantity: number; average_price: number; mark: number | null; currency: string
  unrealized_pnl: number | null; pnl_pct: number | null
}
export type AccountBalance = { currency: string; equity: number; cash: number; buying_power: number; margin_used: number | null }
export type AccountSnapshot = { broker: Broker; balances: AccountBalance[]; positions: Position[] }
export type ChartOrder = Asset & {
  order_id: string; client_id: string; broker: Broker; order_type: OrderType; side: Side; status: OrderStatus
  entry_price: number | null; stop_loss_price: number | null; take_profit_price: number | null
  quantity: number; reduce_only: boolean; filled_qty: number; filled_price: number | null
  revision: number; created_at: number; bracket: 'SL' | 'TP' | null; confirmation: string | null
  venue_notice: string | null
  read_only: boolean
  reference_price: number | null
  risk_sizing: RiskCheck | null
}
export type RiskCheck = {
  currency: string; account_equity: number; risk_per_trade_pct: number; max_loss_amount: number
  atr_14: number | null; recommended_qty: number; lot_size: number; nominal_weight: number; risk_reward_ratio: number | null
  portfolio_max_correlation: number | null; correlation_block: boolean; data_complete: boolean; risk_warnings: string[]
}
export type TradePreview = { token: string; expires_at: number; estimated_price: number; risk: RiskCheck | null; live: boolean }
export type CorrelationMatrix = { method: 'pearson' | 'spearman'; assets: Asset[]; coefficients: (number | null)[][]; samples: number[][] }
export type TradingLine = { id: string; price: number; title: string; color: string; draggable?: boolean; staged?: boolean }
