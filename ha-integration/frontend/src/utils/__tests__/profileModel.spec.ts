import { describe, expect, it } from 'vitest'
import { deviationBound, efficiencyPercent } from '../profileModel'

describe('shown numbers', () => {
  it('cut an efficiency just below 100 % down instead of rounding it up', () => {
    expect(efficiencyPercent(0.99996)).toBe(99.9)
    expect(efficiencyPercent(0.99996, 2)).toBe(99.99)
    expect(efficiencyPercent(0.9994)).toBeCloseTo(99.94, 10)
    expect(efficiencyPercent(0.969)).toBeCloseTo(96.9, 10)
    // A stored 100 % stays 100 %: it is what EOS calculates with, and the editor says so.
    expect(efficiencyPercent(1)).toBe(100)
  })

  it('round a deviation up so that "at most" stays true, and never show it as 0', () => {
    expect(deviationBound(0)).toBe(0.01)
    expect(deviationBound(0.004)).toBe(0.01)
    expect(deviationBound(0.012)).toBe(0.02)
    expect(deviationBound(0.07)).toBe(0.07)
    expect(deviationBound(0.2)).toBe(0.2)
  })
})
