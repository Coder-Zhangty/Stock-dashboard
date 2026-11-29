import { describe, expect, it } from 'vitest'
import type { IndicatorManifest } from '../../types/indicator'
import { indexIndicators, rankedIndicators } from './catalogSearch'

const make = (value: Partial<IndicatorManifest>): IndicatorManifest => ({
  indicator_id: 'sample', name: '样本', name_en: 'Sample', execution: 'worker', overlay: false, needs_volume: false,
  inputs: [], plots: [], ...value,
})

describe('indicator search', () => {
  const corpus = [
    make({ indicator_id: 'boll', name: '布林带', name_en: 'Bollinger Bands', aliases: ['布林', 'bl', 'bulin'], short_name: 'BOLL' }),
    make({ indicator_id: 'talib_bbands', name: '标准布林带', name_en: 'Bollinger Bands alternative', short_name: 'BBANDS' }),
    make({ indicator_id: 'smc_fvg', name: '公允价值缺口', name_en: 'Fair Value Gaps', aliases: ['FVG'], tags: ['结构', '聪明钱'] }),
  ]
  const index = indexIndicators(corpus, true)
  it('prioritizes exact labels and abbreviations over fuzzy matches', () => {
    for (const query of ['布林', 'bl', 'boll', 'ＢＯＬＬ', 'bulin']) {
      expect(rankedIndicators(index, query)[0].entry.indicator_id).toBe('boll')
    }
  })
  it('indexes category tags and supports queries with multiple terms', () => {
    expect(rankedIndicators(index, '聪明钱')[0].entry.indicator_id).toBe('smc_fvg')
    expect(rankedIndicators(index, 'fair gap')[0].entry.indicator_id).toBe('smc_fvg')
    expect(rankedIndicators(index, 'unmatched 123')).toEqual([])
  })
})
