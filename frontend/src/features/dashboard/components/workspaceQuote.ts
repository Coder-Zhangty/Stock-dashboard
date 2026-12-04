export const direction = (value: number | undefined) => value == null || value === 0 ? 'flat' : value > 0 ? 'up' : 'down'
export const valueText = (value: number | undefined, digits = 2) => value == null ? '—' : value.toFixed(digits)
export const changeText = (value: number | undefined) => value == null ? '—' : `${value > 0 ? '+' : ''}${value.toFixed(2)}%`
export const changeAmountText = (value: number | undefined, digits = 2) => value == null ? '—' : `${value > 0 ? '+' : ''}${value.toFixed(digits)}`

export function priceDigits(...prices: (number | undefined)[]) {
  let digits = 2
  for (const price of prices) {
    if (price == null) continue
    // Some chart sources return Float32 prices (e.g. 86.900002 instead of 86.90).
    const tolerance = Math.max(1e-9, Math.abs(price) * 1e-7)
    while (digits < 4 && Math.abs(price - Number(price.toFixed(digits))) > tolerance) digits += 1
  }
  return digits
}
