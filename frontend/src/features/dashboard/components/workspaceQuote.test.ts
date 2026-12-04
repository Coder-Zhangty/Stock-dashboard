import { expect, test } from 'vitest'
import { changeAmountText, priceDigits, valueText } from './workspaceQuote'

test('quote prices retain ETF ticks without showing Float32 rounding noise', () => {
  const float32 = Math.fround(86.9)
  expect(valueText(float32, priceDigits(float32))).toBe('86.90')
  const digits = priceDigits(Math.fround(4.035), 3.872)
  expect(valueText(Math.fround(4.035), digits)).toBe('4.035')
  expect(changeAmountText(4.035 - 3.872, digits)).toBe('+0.163')
})
