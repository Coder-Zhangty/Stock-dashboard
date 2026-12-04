export const MARKET_DISPLAY_TIME_ZONE = 'Asia/Shanghai'

export function formatMarketTime(value: number, locale: string, options: Intl.DateTimeFormatOptions) {
  return new Intl.DateTimeFormat(locale, { ...options, timeZone: MARKET_DISPLAY_TIME_ZONE }).format(value)
}
