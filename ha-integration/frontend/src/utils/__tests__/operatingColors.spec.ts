import { describe, expect, it } from 'vitest'
import { legendGradient, outdoorColor, scalePosition } from '@/utils/operatingColors'

describe('scalePosition', () => {
  it('puts 0 °C in the middle and stretches each side over the range the data has there', () => {
    expect(scalePosition(0, -15, 10)).toBe(0)
    expect(scalePosition(-15, -15, 10)).toBe(-1)
    expect(scalePosition(-7.5, -15, 10)).toBe(-0.5)
    expect(scalePosition(10, -15, 10)).toBe(1)
    expect(scalePosition(5, -15, 10)).toBe(0.5)
  })

  it('has no cold side when nothing is below zero and no warm side when nothing is above', () => {
    expect(scalePosition(-3, 2, 12)).toBe(0)
    expect(scalePosition(4, -12, -2)).toBe(0)
    expect(scalePosition(12, 2, 12)).toBe(1)
  })

  it('stays inside the scale for a temperature outside the range', () => {
    expect(scalePosition(-40, -15, 10)).toBe(-1)
    expect(scalePosition(40, -15, 10)).toBe(1)
  })
})

describe('outdoorColor', () => {
  it('runs from blue over grey to orange', () => {
    expect(outdoorColor(-15, -15, 10)).toBe('#2f6fd6')
    expect(outdoorColor(0, -15, 10)).toBe('#8791a1')
    expect(outdoorColor(10, -15, 10)).toBe('#dd6b10')
  })

  it('mixes between two steps and gives one colour per temperature', () => {
    // Half way between the step at -0.5 (#5d93d8) and the grey of 0 °C.
    expect(outdoorColor(-3.75, -15, 10)).toBe('#7292bd')
    expect(new Set([-15, -10, -5, 0, 5, 10].map(value => outdoorColor(value, -15, 10))).size).toBe(6)
  })

  it('is blue below zero and orange above, whatever the range', () => {
    const [red, , blue] = [1, 3, 5].map(at => Number.parseInt(outdoorColor(-2, -2, 30).slice(at, at + 2), 16))
    expect(blue!).toBeGreaterThan(red!)
    const [hot, , cold] = [1, 3, 5].map(at => Number.parseInt(outdoorColor(30, -2, 30).slice(at, at + 2), 16))
    expect(hot!).toBeGreaterThan(cold!)
  })
})

describe('legendGradient', () => {
  it('starts with the coldest and ends with the warmest colour', () => {
    const gradient = legendGradient(-15, 10)
    expect(gradient.startsWith('linear-gradient(90deg, #2f6fd6 0%')).toBe(true)
    expect(gradient.endsWith('#dd6b10 100%)')).toBe(true)
  })
})
