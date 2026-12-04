import { describe, expect, it } from 'vitest'
import { instrumentArtwork } from './instrumentArtwork'

describe('instrumentArtwork', () => {
  it('keeps market-specific listings and gives options their underlying image', () => {
    expect(instrumentArtwork({ market: 'HK', code: '00700' }).primary?.[0].url).toContain('/0700.HK.png')
    expect(instrumentArtwork({ market: 'CN', code: '600519' }).primary?.[0].url).toContain('/600519.SS.png')
    expect(instrumentArtwork({ market: 'FUTU', code: 'US.AAPL261218C350000' }).primary).toEqual([
      { role: 'underlying', url: 'https://financialmodelingprep.com/image-stock/AAPL.png' },
    ])
    expect(instrumentArtwork({ market: 'FUTU', code: 'HK.HSInext' }).primary?.[0].url).toContain('/indices/hang-seng.svg')
  })

  it('distinguishes a cryptocurrency from its quote currency and uses local flags for forex', () => {
    expect(instrumentArtwork({ market: 'FUTU', code: 'CC.USDT' }).primary?.[0].url).toContain('/XTVCUSDT.svg')
    expect(instrumentArtwork({ market: 'CRYPTO', code: 'USDC-USD' }).primary?.[0].url).toContain('/XTVCUSDC.svg')
    expect(instrumentArtwork({ market: 'FUTU', code: 'CC.BTCUSDT' }).primary?.[0].url).toContain('/XTVCBTC.svg')
    expect(instrumentArtwork({ market: 'FUTU', code: 'FX.EURUSD' }).primary).toEqual([
      { url: '/market-flags/eu.png', role: 'currency' }, { url: '/market-flags/us.png', role: 'currency' },
    ])
  })

  it('uses only the Futu event CDN for a contract and never treats a calculation as a listing', () => {
    const event = { market: 'FUTU', code: 'KS.KXNBA-27-SAS' } as const
    expect(instrumentArtwork(event, {
      iconUrl: 'https://foss-quote-hk.futustatic.com/100002/prod/event_contract/event/image_url/KXNBA-27.webp?t=1793056824',
    }).primary?.[0].url).toMatch(/^\/api\/v1\/market\/futu\/event-image\?asset=/)
    expect(instrumentArtwork(event, { iconUrl: 'https://other.example/contract.png' }).primary).toBeUndefined()
    expect(instrumentArtwork({ market: 'US', code: 'AAPL/SPY', expression: true })).toEqual({ kind: 'EXPRESSION' })
  })
})
