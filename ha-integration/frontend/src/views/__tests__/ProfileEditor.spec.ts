import { afterEach, beforeEach, describe, expect, it } from 'vitest'
import { backend as python } from '@/test/backend'
import { BATTERY_STANDARD, freshState, HEAT_PUMP_OPERATING, HEAT_PUMP_PROFILE, INVERTER_STANDARD, packaged, profileBackend, rows, type FakeState } from '@/test/fixtures/profiles'
import { flush, languagePack, testContext } from '@/test/host'
import { mountSettings } from '@/test/mount'
import type { BackendRequest, PanelSnapshot } from '@/types/host'
import type { Doc } from '@/types/profiles'

const NOW = Date.parse('2026-12-18T10:00:00Z')
const MOUNT_ID = 'profiles-root'
let root: HTMLElement
beforeEach(() => {
  root?.remove()
  root = document.createElement('div')
  root.id = MOUNT_ID
  document.body.append(root)
})
afterEach(() => root.remove())

const settings = {
  schedule: [], battery_min_soc: 10, battery_max_soc: 90, battery_pv_support: true, reserve_w: 100, regulation_interval_s: 10,
  battery_pv_min_soc: 30, battery_pv_wait_s: 60, battery_pv_start: false, battery_pv_surplus_w: 500,
  holiday_state: 'BY', holiday_locality: 'augsburg', holiday_catholic: true,
}

async function open(state: FakeState = freshState(), code: 'de' | 'en' | 'es' = 'de') {
  const backend = profileBackend(state)
  // A test can hold the answer of the next document read (or of the next curve fit) back to look at the page meanwhile.
  const gate: { pending: Promise<void> | null; curve: Promise<void> | null; asked: number } = { pending: null, curve: null, asked: 0 }
  const request = (async (action: string, values: Record<string, unknown> = {}) => {
    if (action === 'profiles' && values['op'] === 'document' && gate.pending) await gate.pending
    if (action === 'profiles' && values['op'] === 'curve') {
      gate.asked += 1
      if (gate.curve) await gate.curve
    }
    return backend.request(action, values)
  }) as unknown as BackendRequest
  const context = testContext({ code, snapshot: { zone: 'Europe/Berlin', settings, battery_limits_status: 'confirmed' } as PanelSnapshot, request, now: NOW })
  const page = mountSettings(context, MOUNT_ID)
  const messages = languagePack(code).messages
  const $ = <T extends Element = HTMLElement>(selector: string) => root.querySelector<T>(selector)
  const $$ = <T extends Element = HTMLElement>(selector: string) => Array.from(root.querySelectorAll<T>(selector))
  const text = (selector: string) => $(selector)?.textContent?.replace(/\s+/g, ' ').trim() ?? ''
  const click = async (selector: string) => {
    const element = $(selector)
    if (!element) throw new Error(`Missing ${selector}`)
    element.click()
    await flush()
  }
  const type = async (selector: string, value: string, event = 'change') => {
    const input = $<HTMLInputElement>(selector)
    if (!input) throw new Error(`Missing ${selector}`)
    input.value = value
    input.dispatchEvent(new Event(event, { bubbles: true }))
    await flush()
  }
  const saves = () => backend.calls.filter(call => call['op'] === 'save')
  const curves = () => backend.calls.filter(call => call['op'] === 'curve')
  // A key press moves a handle; the curve is fitted after a short pause, a typed efficiency is refreshed after a shorter one.
  const settle = async () => {
    await new Promise(resolve => setTimeout(resolve, 650))
    await flush()
  }
  /** Moves a handle with the arrow keys (Shift: one percentage point per press) and waits for the new curve. */
  const nudge = async (id: string, index: number, key: 'ArrowUp' | 'ArrowDown', times = 1) => {
    const point = $<HTMLElement>(`[data-curve="${id}"] [data-point="${index}"]`)
    if (!point) throw new Error(`Missing handle ${index} of ${id}`)
    for (let step = 0; step < times; step += 1) point.dispatchEvent(new KeyboardEvent('keydown', { key, shiftKey: true, bubbles: true }))
    await settle()
  }
  /** What a person reads in the main view: everything but the folded "advanced" part with the file names. */
  const mainText = () => {
    const copy = $('[data-profile-editor]')!.cloneNode(true) as HTMLElement
    copy.querySelectorAll('.pe-advanced').forEach(element => element.remove())
    return (copy.textContent ?? '').replace(/\s+/g, ' ')
  }
  await click('[data-section="profiles"]')
  await flush()
  return { page, state, backend, messages, $, $$, text, click, type, saves, curves, settle, nudge, mainText, gate }
}

const cells = (selector: string) => Array.from(root.querySelector(selector)?.querySelectorAll('td') ?? []).map(item => item.textContent)
const asDoc = (value: unknown) => value as Doc & Record<string, Record<string, unknown>>
const cell = (grid: string, position: string) => `[data-grid="${grid}"] [data-cell="${position}"]`

describe('characteristic map editor', () => {
  it('read the maps when the section opens and write nothing', async () => {
    const { backend, $, $$, text } = await open()
    // The physical checks of the limit maps run on the page's own data; nothing is written.
    expect(backend.calls.map(call => call['op'])).toEqual(['overview', 'document', 'check'])
    expect($$('[data-device]').map(item => item.dataset['device'])).toEqual(['battery:bat_a', 'battery:bat_b', 'inverter:inv_a'])
    // One picture per direction: the curve of the device with five handles and the stored points as small dots.
    expect($$('[data-direction]').map(item => item.dataset['direction'])).toEqual(['charge_efficiency', 'discharge_efficiency'])
    expect($$('[data-curve="charge_efficiency"] [data-point]')).toHaveLength(5)
    expect($('[data-curve="charge_efficiency"] [data-device-line]')).not.toBeNull()
    expect($$('[data-curve="charge_efficiency"] [data-stored-dot]')).toHaveLength(3)
    // The standard equals the curve of the device, so no second line is drawn.
    expect($('[data-curve="charge_efficiency"] [data-standard-line]')).toBeNull()
    expect($$('[data-curve="charge_efficiency"] [data-value]').map(item => item.dataset['value'])).toEqual(['idle', 'proportional', 'full'])
    expect($$('[data-curve="charge_efficiency"] [data-facts] li')).toHaveLength(3)
    expect(text('[data-curve="charge_efficiency"] [data-deviation]')).toContain('Prozentpunkte')
    // Two stored points are too few for a physical curve: the page says so instead of drawing one.
    expect($('[data-curve="discharge_efficiency"] [data-direction-few]')).not.toBeNull()
    expect($('[data-curve="discharge_efficiency"] [data-point]')).toBeNull()
    expect($$('[data-grid]').map(item => item.dataset['grid'])).toEqual(['charge_limit_crate', 'discharge_limit_crate'])
    expect($('[data-dirty]')).toBeNull()
    expect($('[data-save]')).toBeNull()
    expect(backend.calls.some(call => call['op'] === 'save')).toBe(false)
    expect(text('[data-base-name]')).toBe('Grundlage: Standard-Heimspeicher (LFP)')
  })

  it('use plain words in the main view and keep file names and the like in the folded part', async () => {
    const forbidden = {
      de: /Profil|Paket|Benutzer|Quelle|Override/i,
      en: /profile|package|\buser\b|source|override/i,
      es: /perfil|paquete|usuario|fuente|override/i,
    } as const
    for (const code of ['de', 'en', 'es'] as const) {
      root.innerHTML = ''
      const { mainText, nudge, click, text, messages } = await open(freshState(), code)
      expect(mainText()).not.toMatch(forbidden[code])
      expect(mainText()).not.toContain('generic-lfp')
      await nudge('charge_efficiency', 1, 'ArrowDown', 2)
      await click('[data-save]')
      expect(text('[data-profiles-message]')).toBe(messages['profiles.saved_copy'])
      expect(mainText()).not.toMatch(forbidden[code])
      expect(mainText()).not.toContain('bat_a-generic-lfp')
    }
  })

  it('move a handle with the arrow keys, fit the curve in the backend and save it as thinned samples in a copy', async () => {
    const { $, $$, text, nudge, click, curves, saves, state, backend, messages } = await open()
    await nudge('charge_efficiency', 1, 'ArrowDown', 3)
    // The five handles went to the backend, which answered with the fitted curve; nothing is saved yet.
    const sent = curves().at(-1)!
    expect(sent).toMatchObject({ device_type: 'battery', device_id: 'bat_a', key: 'charge_efficiency' })
    expect(sent['points']).toHaveLength(5)
    expect(saves()).toEqual([])
    expect($('[data-dirty]')).not.toBeNull()
    // The standard is only drawn once the curve of the device differs from it.
    expect($('[data-curve="charge_efficiency"] [data-standard-line]')).not.toBeNull()
    expect(text('[data-save-info]')).toContain(messages['profiles.copy_plain']!.replace('{device}', 'Batterie bat_a'))
    expect($<HTMLInputElement>('[name="profile_name"]')?.value).toBe('bat_a-generic-lfp')
    await click('[data-save]')
    const [save] = saves()
    expect(save).toMatchObject({ op: 'save', device_type: 'battery', device_id: 'bat_a', name: 'bat_a-generic-lfp', clear: [] })
    const saved = asDoc(save?.['document'])
    const curve = saved['charge_efficiency'] as unknown as { c_rate: number[]; efficiency: number[]; interpolation: string }
    expect(curve.interpolation).toBe('linear')
    // Only the points a straight line needs: the flat part of the curve is thin, the steep start is dense.
    expect(curve.c_rate.length).toBeGreaterThanOrEqual(3)
    expect(curve.c_rate.length).toBeLessThanOrEqual(30)
    // The stored points go up to 1 C and the 5 kW device reaches 0.5 C: the stored points stay in the picture, the table ends with them.
    expect(curve.c_rate.at(-1)).toBe(1)
    expect(curve.c_rate.every((value, index) => index === 0 || value > curve.c_rate[index - 1]!)).toBe(true)
    expect(curve.efficiency.every(value => value > 0 && value < 1)).toBe(true)
    // Everything else of the document is as EOS delivered it.
    expect({ ...saved, charge_efficiency: 0 }).toEqual({ ...asDoc(BATTERY_STANDARD), charge_efficiency: 0 })
    expect(text('[data-profiles-message]')).toBe(messages['profiles.saved_copy'])
    // Only this device uses the copy; the other one and the standard stay as they were.
    expect(state.devices.map(device => device.profile)).toEqual(['bat_a-generic-lfp', 'generic-lfp', 'generic-hybrid'])
    expect(state.documents.battery['generic-lfp']?.doc).toEqual(BATTERY_STANDARD)
    expect(backend.calls.map(call => call['op'])).toContain('overview')
    expect(text('[data-base-name]')).toBe('Grundlage: Eigene Kurve')
    expect($('[data-dirty]')).toBeNull()
    expect($$('[data-curve="charge_efficiency"] [data-point]')).toHaveLength(5)
  })

  it('follow the pointer while a handle is dragged and ask the backend once it is released', async () => {
    const { $, curves } = await open()
    const plot = $<HTMLElement>('[data-curve="charge_efficiency"] .pe-plot')!
    plot.getBoundingClientRect = () => ({ left: 0, top: 0, width: 1000, height: 240, right: 1000, bottom: 240, x: 0, y: 0, toJSON: () => ({}) })
    const handle = $<HTMLElement>('[data-curve="charge_efficiency"] [data-point="2"]')!
    handle.dispatchEvent(new MouseEvent('pointerdown', { bubbles: true, cancelable: true, clientX: 500, clientY: 100 }))
    plot.dispatchEvent(new MouseEvent('pointermove', { bubbles: true, clientX: 500, clientY: 170 }))
    expect(curves()).toHaveLength(0)
    plot.dispatchEvent(new MouseEvent('pointerup', { bubbles: true }))
    await flush()
    expect(curves()).toHaveLength(1)
    const points = curves()[0]!['points'] as [number, number][]
    expect(points).toHaveLength(5)
    // Only the handle that was dragged moved.
    expect(points[2]![1]).toBeLessThan(points[1]![1])
  })

  it('leave the document untouched when a handle is only clicked without moving it', async () => {
    const { $, curves } = await open()
    const plot = $<HTMLElement>('[data-curve="charge_efficiency"] .pe-plot')!
    const handle = $<HTMLElement>('[data-curve="charge_efficiency"] [data-point="2"]')!
    handle.dispatchEvent(new MouseEvent('pointerdown', { bubbles: true, cancelable: true, clientX: 500, clientY: 100 }))
    plot.dispatchEvent(new MouseEvent('pointerup', { bubbles: true }))
    await flush()
    expect(curves()).toHaveLength(0)
    expect($('[data-dirty]')).toBeNull()
    expect($('[data-save]')).toBeNull()
  })

  it('ignore the answer of a fit that was still on its way when the changes were discarded', async () => {
    const { $, click, nudge, gate, saves, settle } = await open()
    const original = $<HTMLElement>('[data-curve="charge_efficiency"] [data-point="3"]')!.style.top
    await nudge('charge_efficiency', 1, 'ArrowDown', 2)
    expect($('[data-dirty]')).not.toBeNull()
    // The next fit is held back by the backend; the person discards the changes meanwhile.
    let release: () => void = () => undefined
    gate.curve = new Promise<void>(resolve => { release = resolve })
    $<HTMLElement>('[data-curve="charge_efficiency"] [data-point="2"]')!.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowDown', shiftKey: true, bubbles: true }))
    await new Promise(resolve => setTimeout(resolve, 600))
    await click('[data-discard]')
    expect($('[data-dirty]')).toBeNull()
    gate.curve = null
    release()
    await settle()
    // The late answer was for the document that is gone: the page shows the discarded state, nothing is dirty or can be saved.
    expect($('[data-dirty]')).toBeNull()
    expect($('[data-save]')).toBeNull()
    expect($<HTMLElement>('[data-curve="charge_efficiency"] [data-point="3"]')!.style.top).toBe(original)
    expect(saves()).toEqual([])
  })

  it('keep the vertical scale of the picture while a handle is dragged, even far below it, and rescale when it is released', async () => {
    const { $, $$, curves } = await open()
    const plot = $<HTMLElement>('[data-curve="charge_efficiency"] .pe-plot')!
    plot.getBoundingClientRect = () => ({ left: 0, top: 0, width: 1000, height: 240, right: 1000, bottom: 240, x: 0, y: 0, toJSON: () => ({}) })
    const ticks = () => $$('[data-curve="charge_efficiency"] .forecast-axis span').map(tick => tick.textContent)
    const before = ticks()
    const handle = $<HTMLElement>('[data-curve="charge_efficiency"] [data-point="2"]')!
    handle.dispatchEvent(new MouseEvent('pointerdown', { bubbles: true, cancelable: true, clientX: 500, clientY: 20 }))
    for (const clientY of [100, 400, 5000, 20000]) {
      plot.dispatchEvent(new MouseEvent('pointermove', { bubbles: true, clientY }))
      await flush()
      // The scale did not move with the handle, and the handle stays inside the picture, at its lower edge.
      expect(ticks()).toEqual(before)
      expect(Number.parseFloat(handle.style.top)).toBeLessThanOrEqual(100)
    }
    plot.dispatchEvent(new MouseEvent('pointerup', { bubbles: true }))
    await flush()
    // Released: the backend is asked once, and the scale is free to follow the new curve again.
    expect(curves()).toHaveLength(1)
  })

  it('hold the handles below 99.9 percent so that no curve without any loss can be drawn', async () => {
    const { $, nudge, curves } = await open()
    for (let round = 0; round < 3; round += 1) await nudge('charge_efficiency', 1, 'ArrowUp', 6)
    const sent = curves().at(-1)!['points'] as [number, number][]
    expect(Math.max(...sent.map(point => point[1]))).toBeLessThanOrEqual(0.999)
    expect(($<HTMLElement>('[data-curve="charge_efficiency"] [data-point="1"]')?.getAttribute('aria-label') ?? '')).not.toContain('100,0')
  })

  it('refuse three typed zeros: nothing changes and the person is told that a curve without losses does not exist', async () => {
    const { $, text, type, messages } = await open()
    const field = (name: string) => $<HTMLInputElement>(`[data-curve="charge_efficiency"] [data-value="${name}"]`)!
    await type('[data-curve="charge_efficiency"] [data-value="idle"]', '0')
    await type('[data-curve="charge_efficiency"] [data-value="proportional"]', '0')
    const before = field('full').value
    await type('[data-curve="charge_efficiency"] [data-value="full"]', '0')
    expect(text('[data-profiles-message]')).toBe(messages['profiles.curve_lossless'])
    // The curve of the draft and the fields are as they were before the last zero.
    expect(field('full').value).toBe(before)
    expect($('[data-efficiency-chart="charge_efficiency"]')).not.toBeNull()
  })

  it('start a flat profile from its own efficiency and not from a fixed loss', async () => {
    const state = freshState()
    state.documents.battery['generic-lfp'] = { source: 'package', doc: packaged('battery', 'legacy-flat') }
    const { $, text, click, curves } = await open(state)
    expect($('[data-curve="charge_efficiency"] [data-direction-few]')).not.toBeNull()
    await click('[data-curve="charge_efficiency"] [data-start-model]')
    const shown = curves().at(-1)!['shown'] as Record<string, number>
    // 88 % in the profile: 100 * (1 / 0.88 - 1) percent proportional loss, nothing else; the curve starts at 88 %, not at 95.2 %.
    expect(shown['idle']).toBe(0)
    expect(shown['full']).toBe(0)
    expect(shown['proportional']).toBeCloseTo(100 * (1 / 0.88 - 1), 6)
    expect($('[data-curve="charge_efficiency"] [data-point="2"]')?.getAttribute('aria-label')).toContain('88 %')
    expect(text('[data-curve="charge_efficiency"] [data-facts]')).toContain('Bei Volllast: 88 %')
  })

  it('never round a curve with only resistance losses up to 100 % and never call a deviation 0', async () => {
    const state = freshState()
    // Measured as 1 / (1 + 0.1 * C): no idle loss, so the curve comes within 0.05 points of 100 % at the smallest load.
    const measured = { c_rate: [0.05, 0.15, 0.3], efficiency: [0.995, 0.9852, 0.9709] }
    state.documents.battery['generic-lfp'] = {
      source: 'package', doc: {
        ...BATTERY_STANDARD,
        charge_efficiency: { ...(BATTERY_STANDARD['charge_efficiency'] as Doc), ...measured },
        discharge_efficiency: { ...(BATTERY_STANDARD['discharge_efficiency'] as Doc), ...measured },
      },
    }
    const { text } = await open(state)
    const facts = text('[data-curve="charge_efficiency"] [data-facts]')
    expect(facts).toContain('Bester Wirkungsgrad: 99,9 %')
    expect(facts).not.toContain('100 %')
    const deviation = text('[data-curve="charge_efficiency"] [data-deviation]')
    expect(deviation).toMatch(/höchstens 0,\d+ Prozentpunkte/)
    expect(deviation).not.toContain('höchstens 0 Prozentpunkte')
  })

  it('point out a direction that is stored without loss and offer a curve, but let every other change be saved', async () => {
    const state = freshState()
    state.documents.battery['generic-lfp'] = {
      source: 'package', doc: {
        ...BATTERY_STANDARD,
        charge_efficiency: { ...(BATTERY_STANDARD['charge_efficiency'] as Doc), c_rate: [0.1, 0.5, 1], efficiency: [1, 1, 1] },
        discharge_efficiency: { ...(BATTERY_STANDARD['discharge_efficiency'] as Doc), c_rate: [0.1, 0.5, 1], efficiency: [0.97, 0.95, 0.93] },
      },
    }
    const { $, text, click, nudge, saves, messages } = await open(state)
    expect($('[data-curve="charge_efficiency"] [data-direction-lossless]')).not.toBeNull()
    expect(text('[data-curve="charge_efficiency"] [data-direction-lossless]')).toBe(messages['profiles.direction_lossless'])
    // A quiet note, not an error: nothing of it looks like a failure to somebody who adopted an inverter.
    const note = $('[data-curve="charge_efficiency"] [data-direction-lossless]')!
    expect(note.getAttribute('role')).toBeNull()
    expect(note.classList.contains('field-error')).toBe(false)
    expect(text('[data-curve="charge_efficiency"] [data-start-model]')).toBe(messages['profiles.lossless_start'])
    expect($('[data-curve="charge_efficiency"] [data-efficiency-chart]')).toBeNull()
    // Another direction is edited: the document can be saved although this one stays without loss.
    await nudge('discharge_efficiency', 1, 'ArrowDown', 1)
    expect($('[data-dirty]')).not.toBeNull()
    expect($<HTMLButtonElement>('[data-save]')!.disabled).toBe(false)
    await click('[data-save]')
    expect(saves()).toHaveLength(1)
    // The offered curve starts from a tiny loss instead.
    await click('[data-curve="charge_efficiency"] [data-start-model]')
    expect($('[data-curve="charge_efficiency"] [data-direction-lossless]')).toBeNull()
    expect($('[data-curve="charge_efficiency"] [data-efficiency-chart]')).not.toBeNull()
  })

  it('wait for the last move of a handle that is still being fitted before saving, and send what was moved at once when the handle loses the focus', async () => {
    const { $, text, click, nudge, gate, saves, curves, settle, messages } = await open()
    await nudge('charge_efficiency', 1, 'ArrowDown', 1)
    expect($('[data-save]')).not.toBeNull()
    // Another handle is moved and the save button is pressed straight away: the focus leaves the handle, which sends the move.
    let release: () => void = () => undefined
    gate.curve = new Promise<void>(resolve => { release = resolve })
    const handle = $<HTMLElement>('[data-curve="charge_efficiency"] [data-point="3"]')!
    const asked = gate.asked
    for (let step = 0; step < 4; step += 1) handle.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowDown', shiftKey: true, bubbles: true }))
    // Nothing is asked during the key pause ...
    await flush()
    expect(gate.asked).toBe(asked)
    // ... but the request goes out at once when the focus leaves the handle.
    handle.dispatchEvent(new FocusEvent('blur'))
    await flush()
    expect(gate.asked).toBe(asked + 1)
    await click('[data-save]')
    // The fit has not been answered yet: nothing is saved with the old curve, and the page already says that it is saving.
    expect(saves()).toEqual([])
    expect(text('[data-save]')).toBe(messages['profiles.saving'])
    expect($<HTMLButtonElement>('[data-save]')!.disabled).toBe(true)
    release()
    gate.curve = null
    await settle()
    expect(saves()).toHaveLength(1)
    // The saved curve is the one fitted to the moved handles (the answer of the held request), not the packaged one.
    const stored = saves()[0]!['document'] as Doc
    expect(stored['charge_efficiency']).not.toEqual(BATTERY_STANDARD['charge_efficiency'])
    const moved = curves().at(-1)!['points'] as [number, number][]
    expect(moved[3]![1]).toBeLessThan(moved[2]![1])
  })

  it('tell the person when a fit takes too long to answer and let them save again', async () => {
    const { $, text, click, nudge, gate, saves, messages } = await open()
    await nudge('charge_efficiency', 1, 'ArrowDown', 1)
    let release: () => void = () => undefined
    gate.curve = new Promise<void>(resolve => { release = resolve })
    const handle = $<HTMLElement>('[data-curve="charge_efficiency"] [data-point="3"]')!
    handle.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowDown', shiftKey: true, bubbles: true }))
    handle.dispatchEvent(new FocusEvent('blur'))
    await click('[data-save]')
    expect($<HTMLButtonElement>('[data-save]')!.disabled).toBe(true)
    await new Promise(resolve => setTimeout(resolve, 10300))
    await flush()
    expect(saves()).toEqual([])
    expect(text('[data-profiles-message]')).toBe(messages['profiles.save_waiting'])
    expect($('[data-profiles-message]')?.classList.contains('error')).toBe(true)
    expect(text('[data-save]')).toBe(messages['profiles.save'])
    expect($<HTMLButtonElement>('[data-save]')!.disabled).toBe(false)
    // The answer arrives late: the next save carries it.
    release()
    gate.curve = null
    await flush()
    await click('[data-save]')
    await new Promise(resolve => setTimeout(resolve, 100))
    await flush()
    expect(saves()).toHaveLength(1)
  }, 30000)

  it('save nothing for another device when the person has moved on while the save waited for a fit', async () => {
    const { $, $$, click, nudge, gate, saves, settle, messages } = await open()
    await nudge('charge_efficiency', 1, 'ArrowDown', 1)
    let release: () => void = () => undefined
    gate.curve = new Promise<void>(resolve => { release = resolve })
    const handle = $<HTMLElement>('[data-curve="charge_efficiency"] [data-point="3"]')!
    handle.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowDown', shiftKey: true, bubbles: true }))
    handle.dispatchEvent(new FocusEvent('blur'))
    await flush()
    await click('[data-save]')
    expect(saves()).toEqual([])
    // Meanwhile the person gives up the changes of battery A and switches to battery B, whose curve is changed as well.
    await click('[data-device="battery:bat_b"]')
    const confirm = $$<HTMLButtonElement>('button').find(button => button.textContent?.trim() === messages['profiles.discard_and_switch'])!
    confirm.click()
    await flush()
    release()
    gate.curve = null
    await settle()
    await nudge('charge_efficiency', 1, 'ArrowDown', 1)
    expect($('[data-dirty]')).not.toBeNull()
    await settle()
    expect(saves()).toEqual([])
  })

  it('ask for the check of the limit maps of a battery when it is opened and changed', async () => {
    const { backend, nudge, settle } = await open()
    const opened = backend.calls.filter(call => call['op'] === 'check').length
    expect(opened).toBeGreaterThan(0)
    await nudge('charge_efficiency', 1, 'ArrowDown', 1)
    await settle()
    expect(backend.calls.filter(call => call['op'] === 'check').length).toBeGreaterThan(opened)
  })

  it('hold a known efficiency below 100 percent: the field marks it and nothing is asked or saved', async () => {
    const state = freshState()
    state.devices = [rows.battery('bat_a', 'generic-lfp')]
    const { $, text, type, curves, saves, messages } = await open(state)
    const field = '[name="single_charge_efficiency"]'
    for (const wrong of ['100', '99.95']) {
      await type(field, wrong, 'input')
      expect($<HTMLInputElement>(field)?.classList.contains('bad')).toBe(true)
    }
    expect(text('[data-single-bad]')).toBe(messages['profiles.single_invalid'])
    expect(curves()).toHaveLength(0)
    expect(saves()).toEqual([])
    await type(field, '99.9', 'input')
    expect($('[data-single-bad]')).toBeNull()
  })

  it('name the grey dots honestly: scaled points as scaled ones, no dots at all for a constant efficiency', async () => {
    const state = freshState()
    state.documents.battery['generic-lfp'] = { source: 'package', doc: packaged('battery', 'generic-lfp') }
    state.devices = [rows.battery('bat_a', 'generic-lfp', { charge_efficiency: 0.9 })]
    const scaled = await open(state)
    expect(scaled.text('[data-curve="charge_efficiency"] .series-legend')).toContain(scaled.messages['profiles.legend_scaled']!)
    expect(scaled.text('[data-curve="charge_efficiency"] [data-deviation]')).toContain('auf Ihren Wirkungsgrad skaliert')
    expect(scaled.text('[data-curve="discharge_efficiency"] .series-legend')).toContain(scaled.messages['profiles.legend_stored']!)
  })

  it('draw no grey dots for a known efficiency that replaces the curve with a constant', async () => {
    const state = freshState()
    state.devices = [rows.battery('bat_a', 'generic-lfp', { charge_efficiency: 0.92 })]
    const { $, text, messages } = await open(state)
    // BATTERY_STANDARD does not scale: the known efficiency is one constant, so there is nothing stored to draw.
    expect($('[data-curve="charge_efficiency"] [data-stored-dot]')).toBeNull()
    expect(text('[data-curve="charge_efficiency"] .series-legend')).not.toContain(messages['profiles.legend_stored']!)
    expect(text('[data-curve="charge_efficiency"] .series-legend')).not.toContain(messages['profiles.legend_scaled']!)
  })

  it('say that a stored point at a power of zero is not used by the fit', async () => {
    const state = freshState()
    state.documents.battery['generic-lfp'] = {
      source: 'package', doc: { ...BATTERY_STANDARD, charge_efficiency: { ...(BATTERY_STANDARD['charge_efficiency'] as Doc), c_rate: [0, 0.1, 0.5, 1], efficiency: [0.5, 0.98, 0.96, 0.94] } },
    }
    const { text } = await open(state)
    expect(text('[data-curve="charge_efficiency"] [data-deviation]')).toContain('nicht berücksichtigt')
  })

  it('type one of the three values, send them to the backend and refuse a negative one', async () => {
    const { $, text, type, curves, saves } = await open()
    const idle = '[data-curve="charge_efficiency"] [data-value="idle"]'
    const before = Number($<HTMLInputElement>(idle)?.value)
    await type(idle, '25')
    expect(curves().at(-1)).toMatchObject({ key: 'charge_efficiency' })
    expect(curves().at(-1)!['shown']).toMatchObject({ idle: 25 })
    expect(Number($<HTMLInputElement>(idle)?.value)).toBe(25)
    expect(before).not.toBe(25)
    expect($('[data-dirty]')).not.toBeNull()
    expect(text('[data-curve="charge_efficiency"] [data-facts]')).toContain('Bei Volllast')
    const requests = curves().length
    await type(idle, '-3')
    expect($<HTMLInputElement>(idle)?.classList.contains('bad')).toBe(true)
    expect(curves()).toHaveLength(requests)
    expect(saves()).toEqual([])
  })

  it('show watts whole and percent with at most two decimals, but send the exact values of the fields that were not typed', async () => {
    const { $, type, curves } = await open()
    const field = (name: string) => $<HTMLInputElement>(`[data-curve="charge_efficiency"] [data-value="${name}"]`)!
    expect(field('idle').value).toMatch(/^\d+$/)
    expect(field('full').value).toMatch(/^\d+$/)
    expect(field('proportional').value).toMatch(/^\d+(\.\d{1,2})?$/)
    const shownProportional = field('proportional').value
    await type('[data-curve="charge_efficiency"] [data-value="idle"]', '25')
    const sent = curves().at(-1)!['shown'] as Record<string, number>
    // What goes to the backend (and is saved) is the exact value, not the rounded one that the field shows.
    expect(sent['idle']).toBe(25)
    expect(sent['proportional']).not.toBe(Number(shownProportional))
    expect(Math.abs(sent['proportional']! - Number(shownProportional))).toBeLessThan(0.005)
    expect(String(sent['proportional']).length).toBeGreaterThan(shownProportional.length)
  })

  it('start a curve for a direction with too few stored points', async () => {
    const { $, click, curves } = await open()
    await click('[data-curve="discharge_efficiency"] [data-start-model]')
    expect(curves().at(-1)).toMatchObject({ key: 'discharge_efficiency' })
    expect($$count('[data-curve="discharge_efficiency"] [data-point]')).toBe(5)
    expect($('[data-dirty]')).not.toBeNull()
    function $$count(selector: string) { return root.querySelectorAll(selector).length }
  })

  it('show the base as a plain line and choose another one without writing a curve', async () => {
    const state = freshState()
    state.documents.battery['legacy-flat'] = { source: 'package', doc: packaged('battery', 'legacy-flat') }
    state.documents.battery['mine'] = { source: 'user', doc: BATTERY_STANDARD }
    const { $, $$, text, type, click, saves } = await open(state)
    await click('[data-base-change]')
    expect($$('[data-profile-pick] option').map(option => option.textContent)).toEqual(['Standard-Heimspeicher (LFP)', 'Konstante Wirkungsgrade (alt)', 'Eigene Kurve „mine“'])
    await type('[data-profile-pick]', 'legacy-flat')
    expect(text('[data-standard-note]')).toContain('Konstante Wirkungsgrade (alt)')
    expect(saves()).toEqual([])
    await click('[data-save]')
    expect(saves()[0]).toMatchObject({ profile: 'legacy-flat' })
    expect(saves()[0]).not.toHaveProperty('document')
    expect(state.devices[0]?.profile).toBe('legacy-flat')
    expect($('[data-base-name]')?.textContent).toContain('Konstante Wirkungsgrade (alt)')
  })

  it('show a known efficiency of a base that does not scale as one constant and remove it only with the save', async () => {
    const state = freshState()
    state.devices = [rows.battery('bat_a', 'generic-lfp', { charge_efficiency: 0.92 })]
    const { $, text, click, saves, curves, messages } = await open(state)
    expect($<HTMLInputElement>('[name="single_charge_efficiency"]')?.value).toBe('92')
    expect(text('[data-single="charge_efficiency"] [data-single-hint]')).toBe(messages['profiles.single_hint_constant'])
    expect(text('[data-curve="charge_efficiency"] [data-source-note]')).toBe(messages['profiles.single_estimate_constant']!.replace('{value}', '92 %'))
    expect(curves()).toHaveLength(0)
    expect(saves()).toEqual([])
    await click('[data-single="charge_efficiency"] [data-single-remove]')
    expect($<HTMLInputElement>('[name="single_charge_efficiency"]')?.value).toBe('')
    expect($('[data-dirty]')).not.toBeNull()
    // Only the value of the device changes: the base is assigned as it is, no curve is written.
    await click('[data-save]')
    expect(saves()[0]).toMatchObject({ profile: 'generic-lfp', clear: ['charge_efficiency'] })
    expect(saves()[0]).not.toHaveProperty('document')
    expect(state.devices[0]?.overrides).toEqual({})
  })

  describe('with the curves of EOS main', () => {
    const carState = () => {
      const state = freshState()
      state.vehicleStandard = 'generic-ev'
      state.documents.battery['generic-ev'] = { source: 'package', doc: packaged('battery', 'generic-ev') }
      state.documents.battery['generic-lfp'] = { source: 'package', doc: packaged('battery', 'generic-lfp') }
      state.devices = [
        rows.battery('ev1', 'generic-ev', { charge_efficiency: 0.94, discharge_efficiency: 0.9 }, 'electric_vehicle', { nominal_capacity_wh: 60000, max_charge_power_w: 11000, max_discharge_power_w: 0 }),
        rows.battery('ev2', 'generic-ev', {}, 'electric_vehicle', { nominal_capacity_wh: 40000, max_charge_power_w: 7400, max_discharge_power_w: 0 }),
      ]
      return state
    }
    const homeState = (overrides: Record<string, number> = {}) => {
      const state = freshState()
      state.documents.inverter['generic-hybrid'] = { source: 'package', doc: packaged('inverter', 'generic-hybrid') }
      state.devices = [rows.inverter('inv_a', 'generic-hybrid', overrides)]
      return state
    }

    it('fit the curve of the vehicle standard within a fraction of a percentage point and name the standard in plain words', async () => {
      const { $, text, curves, messages } = await open(carState())
      expect(text('[data-ev-note]')).toBe(messages['profiles.ev_note']!.replace('{name}', 'Standard-Elektroauto (AC-Ladekette)'))
      expect(text('[data-reference-capacity]')).toBe(messages['profiles.reference_capacity']!.replace('{kwh}', '50'))
      // The stored curve is reproduced: the answer carries the largest deviation of the fit from the stored points.
      expect($('[data-curve="charge_efficiency"] [data-deviation]')).not.toBeNull()
      expect(text('[data-curve="charge_efficiency"] [data-deviation]')).toMatch(/0,\d+ Prozentpunkte/)
      expect(curves()).toHaveLength(0)
    })

    it('scale the curve to a known efficiency of the car in the backend and leave the second car alone', async () => {
      const { $, text, click, saves, curves, messages } = await open(carState())
      expect(text('[data-curve="charge_efficiency"] [data-source-note]')).toBe(messages['profiles.known_scaled']!.replace('{value}', '94 %'))
      expect($<HTMLInputElement>('[name="single_charge_efficiency"]')?.value).toBe('94')
      expect(saves()).toEqual([])
      await click('[data-device="electric_vehicle:ev2"]')
      expect($<HTMLInputElement>('[name="single_charge_efficiency"]')?.value).toBe('')
      expect($('[data-curve="charge_efficiency"] [data-source-note]')).toBeNull()
      void curves
    })

    it('type a known efficiency, see the scaled curve, save only the value for this car and remove it again', async () => {
      const state = carState()
      const { $, text, type, click, saves, settle, curves } = await open(state)
      await click('[data-device="electric_vehicle:ev2"]')
      await type('[name="single_charge_efficiency"]', '94', 'input')
      await settle()
      expect(curves().at(-1)).toMatchObject({ device_id: 'ev2', key: 'charge_efficiency', value: 0.94 })
      expect($('[data-dirty]')).not.toBeNull()
      expect($('[name="profile_name"]')).toBeNull()
      expect(text('[data-value-note]')).toContain('Elektroauto ev2')
      await click('[data-save]')
      expect(saves()[0]).toMatchObject({ device_id: 'ev2', profile: 'generic-ev', set: { charge_efficiency: 0.94 }, clear: [] })
      expect(saves()[0]).not.toHaveProperty('document')
      expect(state.documents.battery['generic-ev']?.doc).toEqual(packaged('battery', 'generic-ev'))
      expect($<HTMLInputElement>('[name="single_charge_efficiency"]')?.value).toBe('94')
      await click('[data-single-remove]')
      await click('[data-save]')
      expect(saves()[1]).toMatchObject({ profile: 'generic-ev', clear: ['charge_efficiency'] })
      expect(state.devices[1]?.overrides).toEqual({})
    })

    it('keep a value that is not valid in the field, mark it and send nothing', async () => {
      const { $, text, type, saves, curves, messages } = await open(carState())
      for (const wrong of ['120', '0', '-3']) {
        await type('[name="single_charge_efficiency"]', wrong, 'input')
        expect($<HTMLInputElement>('[name="single_charge_efficiency"]')?.value).toBe(wrong)
        expect($<HTMLInputElement>('[name="single_charge_efficiency"]')?.classList.contains('bad')).toBe(true)
      }
      expect(text('[data-single-bad]')).toBe(messages['profiles.single_invalid'])
      expect(saves()).toEqual([])
      expect(curves()).toHaveLength(0)
      await type('[name="single_charge_efficiency"]', '91', 'input')
      expect($('[data-single-bad]')).toBeNull()
    })

    it('apply a drawn curve as drawn: the known value of that direction goes, the other direction and the flag stay', async () => {
      const state = carState()
      const { $, text, nudge, click, saves, messages } = await open(state)
      await nudge('charge_efficiency', 1, 'ArrowDown', 2)
      expect($<HTMLInputElement>('[name="single_charge_efficiency"]')?.disabled).toBe(true)
      expect($<HTMLInputElement>('[name="single_charge_efficiency"]')?.value).toBe('')
      expect(text('[data-single="charge_efficiency"] [data-single-measured]')).toBe(messages['profiles.single_measured'])
      // The car does not discharge: that direction is not drawn, and its stored value is not touched.
      expect($('[data-curve="discharge_efficiency"] [data-direction-unused]')).not.toBeNull()
      await click('[data-save]')
      const saved = asDoc(saves()[0]?.['document'])
      expect(saved['scale_efficiency_curves']).toBe(true)
      expect(saves()[0]).not.toHaveProperty('set')
      expect(state.devices[0]?.overrides).toEqual({ discharge_efficiency: 0.9 })
      expect(state.documents.battery['generic-ev']?.doc).toEqual(packaged('battery', 'generic-ev'))
      expect(text('[data-profiles-message]')).toBe(`${messages['profiles.saved_copy']} ${messages['profiles.saved_values_removed']}`)
    })

    it('keep a stored 0 for AC charging, which switches it off, when that curve is drawn', async () => {
      const state = homeState({ ac_to_dc_efficiency: 0, dc_to_ac_efficiency: 0.96 })
      const { $, text, nudge, click, saves, messages } = await open(state)
      expect(text('[data-curve="ac_to_dc_efficiency"] [data-direction-off]')).toBe(messages['profiles.direction_off'])
      await nudge('dc_to_ac_efficiency', 1, 'ArrowDown', 2)
      expect($<HTMLInputElement>('[name="single_ac_to_dc_efficiency"]')?.value).toBe('0')
      await click('[data-save]')
      // The drawn direction lost its value; the switch of the other one is not an efficiency and stays.
      expect(state.devices[0]?.overrides).toEqual({ ac_to_dc_efficiency: 0 })
      expect(asDoc(saves()[0]?.['document'])['scale_efficiency_curves']).toBe(true)
    })

    it('save the standby power of an adopted inverter whose efficiencies EOS 0.4.1 set to 100 percent, and offer a curve for both directions', async () => {
      const state = homeState({ dc_to_ac_efficiency: 1, ac_to_dc_efficiency: 1 })
      const { $, text, type, click, saves, messages } = await open(state)
      for (const key of ['dc_to_ac_efficiency', 'ac_to_dc_efficiency']) {
        expect(text(`[data-curve="${key}"] [data-direction-lossless]`)).toBe(messages['profiles.direction_lossless'])
        expect($(`[data-curve="${key}"] [role="alert"]`)).toBeNull()
        expect($(`[data-curve="${key}"] .field-error`)).toBeNull()
        expect($(`[data-curve="${key}"] [data-start-model]`)).not.toBeNull()
      }
      await type('[name="standby_power_w"]', '0', 'input')
      expect($<HTMLButtonElement>('[data-save]')!.disabled).toBe(false)
      await click('[data-save]')
      expect(saves()).toHaveLength(1)
      expect(asDoc(saves()[0]?.['document'])['standby_power_w']).toBe(0)
    })

    it('ask for no check of the limit maps of an inverter, which has none, however often it is changed', async () => {
      const { backend, type, nudge, settle } = await open(homeState())
      await type('[name="standby_power_w"]', '5', 'input')
      await nudge('dc_to_ac_efficiency', 1, 'ArrowDown', 1)
      await settle()
      expect(backend.calls.filter(call => call['op'] === 'check')).toEqual([])
    })

    it('show the standby power with its note, keep it when a curve is drawn and save a changed one', async () => {
      const state = homeState()
      const { $, text, type, nudge, click, saves, messages } = await open(state)
      expect($<HTMLInputElement>('[name="standby_power_w"]')?.value).toBe('13')
      expect(text('[data-standby-note]')).toBe(messages['profiles.standby_note'])
      await type('[name="standby_power_w"]', '0', 'input')
      await nudge('dc_to_ac_efficiency', 1, 'ArrowDown', 1)
      await click('[data-save]')
      expect(asDoc(saves()[0]?.['document'])['standby_power_w']).toBe(0)
      expect(state.documents.inverter['generic-hybrid']?.doc).toEqual(packaged('inverter', 'generic-hybrid'))
      expect($<HTMLInputElement>('[name="standby_power_w"]')).not.toBeNull()
    })

    it('hide the standby power for an EOS whose inverter profile has none', async () => {
      const { standby_power_w: _standby, ...old } = asDoc(INVERTER_STANDARD)
      const state = freshState()
      state.documents.inverter['generic-hybrid'] = { source: 'package', doc: old }
      const { $, click } = await open(state)
      await click('[data-device="inverter:inv_a"]')
      expect($('[data-section="standby"]')).toBeNull()
    })
  })

  it('warn about a limit map that contradicts physics, change nothing alone and fix it on one click without raising a value', async () => {
    const { $, text, type, click, settle, saves, state, messages } = await open()
    await click('[data-section="limits"] [data-unit="c_rate"]')
    expect($('[data-limit-issues]')).toBeNull()
    // More charging power at a full battery than at a half-full one is not possible.
    await type(cell('charge_limit_crate', '0-2'), '0.9')
    await settle()
    expect(text('[data-limit-issues]')).toContain(messages['profiles.limit_issue_charge_rises_when_full']!.replace('{map}', 'Maximale Ladeleistung'))
    expect($<HTMLInputElement>(cell('charge_limit_crate', '0-2'))?.value).toBe('0.9')
    expect(saves()).toEqual([])
    await click('[data-limit-fix]')
    await settle()
    expect(Number($<HTMLInputElement>(cell('charge_limit_crate', '0-2'))?.value)).toBeLessThanOrEqual(0.2)
    expect($('[data-limit-issues]')).toBeNull()
    await click('[data-save]')
    // Nothing is higher than what the person typed; only the impossible value came down.
    const values = (asDoc(saves()[0]?.['document'])['charge_limit_crate'] as unknown as { values: number[][] }).values
    const typed = (BATTERY_STANDARD['charge_limit_crate'] as { values: number[][] }).values.map((line, row) => line.map((value, col) => (row === 0 && col === 2 ? 0.9 : value)))
    expect(values.flat().every((value, index) => value <= typed.flat()[index]!)).toBe(true)
    expect(values[0]![2]).toBeLessThan(0.9)
    expect(state.devices[0]?.profile).toBe('bat_a-generic-lfp')
  })

  it('edit the limit map as a table, show where it differs and add a row for both maps', async () => {
    const { $, $$, type, click, saves } = await open()
    await click('[data-section="limits"] [data-unit="c_rate"]')
    await type(cell('charge_limit_crate', '0-0'), '0.15')
    expect($(cell('charge_limit_crate', '0-0'))?.closest('td')?.classList.contains('differs')).toBe(true)
    await click('[data-add-row="discharge_limit_crate"]')
    expect($$('[data-grid="charge_limit_crate"] tbody tr')).toHaveLength(4)
    expect($$('[data-grid="discharge_limit_crate"] tbody tr')).toHaveLength(4)
    await click('[data-save]')
    const doc = asDoc(saves()[0]?.['document'])
    expect((doc['axes'] as unknown as { temperature_degC: number[] }).temperature_degC).toEqual([0, 12.5, 25, 45])
    expect((doc['charge_limit_crate'] as unknown as { values: number[][] }).values[0]).toEqual([0.15, 0.2, 0.1])
  })

  it('name the devices that share a curve, ask whether to change it for all and save a copy by default', async () => {
    const state = freshState()
    state.documents.battery['shared'] = { source: 'user', doc: BATTERY_STANDARD }
    state.devices = [rows.battery('bat_a', 'shared'), rows.battery('bat_b', 'shared')]
    const { $, text, nudge, click, saves, messages } = await open(state)
    expect(text('[data-shared]')).toBe(messages['profiles.shared']!.replace('{devices}', 'Batterie bat_b'))
    await nudge('charge_efficiency', 1, 'ArrowDown', 1)
    expect(text('[data-save-mode]')).toBe(messages['profiles.place_ask_shared']!.replace('{devices}', 'Batterie bat_b'))
    expect($<HTMLInputElement>('[data-place]')?.checked).toBe(false)
    expect($('[data-place-warning]')).toBeNull()
    // The copy is the default; the other device keeps its curve.
    await click('[data-save]')
    expect(saves()[0]).toMatchObject({ name: 'bat_a-shared' })
    expect(state.devices.map(device => device.profile)).toEqual(['bat_a-shared', 'shared'])
    expect(state.documents.battery['shared']?.doc).toEqual(BATTERY_STANDARD)
    void $
  })

  it('show nothing of the previous device, not even its shared-curve note, while the next device is loading', async () => {
    const state = freshState()
    state.documents.battery['shared'] = { source: 'user', doc: BATTERY_STANDARD }
    state.devices = [rows.battery('bat_a', 'shared'), rows.battery('bat_b', 'shared'), rows.inverter('inv_a', 'generic-hybrid')]
    const { $, text, click, gate, messages } = await open(state)
    expect($('[data-shared]')).not.toBeNull()
    let release: () => void = () => undefined
    gate.pending = new Promise<void>(resolve => { release = resolve })
    await click('[data-device="inverter:inv_a"]')
    // The answer for the inverter is still on its way: the page says so and shows no curve and no note of the battery.
    expect($('[data-shared]')).toBeNull()
    expect($('[data-device-open]')).toBeNull()
    expect($('[data-efficiency-chart]')).toBeNull()
    expect(text('[data-profile-editor]')).toContain(messages['profiles.loading']!)
    gate.pending = null
    release()
    await click('[data-device="inverter:inv_a"]')
    expect($('[data-device-open="inverter:inv_a"]')).not.toBeNull()
    expect($('[data-shared]')).toBeNull()
  })

  it('change a shared curve for all devices only after the switch is turned on', async () => {
    const state = freshState()
    state.documents.battery['shared'] = { source: 'user', doc: BATTERY_STANDARD }
    state.devices = [rows.battery('bat_a', 'shared'), rows.battery('bat_b', 'shared')]
    const { $, text, nudge, click, saves } = await open(state)
    await nudge('charge_efficiency', 1, 'ArrowDown', 1)
    await click('[data-place]')
    expect(text('[data-place-warning]')).toContain('Batterie bat_b')
    expect(text('[data-place-warning]')).toContain('Batterie bat_a')
    expect($('[name="profile_name"]')).toBeNull()
    await click('[data-save]')
    expect(saves()[0]).toMatchObject({ name: 'shared', overwrite: true })
    expect(state.devices.map(device => device.profile)).toEqual(['shared', 'shared'])
    expect(asDoc(state.documents.battery['shared']?.doc)['charge_efficiency']).not.toEqual(BATTERY_STANDARD['charge_efficiency'])
  })

  it('restore the standard and assign it without writing a curve', async () => {
    const state = freshState()
    state.documents.battery['mine'] = { source: 'user', doc: { ...BATTERY_STANDARD, battery_model: 'Mine' } }
    state.devices = [rows.battery('bat_a', 'mine')]
    const { $, text, click, saves } = await open(state)
    expect(text('[data-restore]')).toBe('Auf Standard zurücksetzen')
    await click('[data-restore]')
    expect(text('[data-standard-note]')).toContain('Standard-Heimspeicher (LFP)')
    expect($('[name="profile_name"]')).toBeNull()
    await click('[data-save]')
    expect(saves()[0]).toMatchObject({ profile: 'generic-lfp' })
    expect(saves()[0]).not.toHaveProperty('document')
    expect(state.devices[0]?.profile).toBe('generic-lfp')
  })

  it('discard edits with cancel, and ask before switching to another device', async () => {
    const { $, text, nudge, click } = await open()
    await nudge('charge_efficiency', 1, 'ArrowDown', 2)
    await click('[data-device="battery:bat_b"]')
    expect($('[data-profiles-switch]')).not.toBeNull()
    expect(text('[data-device-open]')).toContain('bat_a')
    await click('[data-profiles-switch] .btn.ghost')
    expect($('[data-profiles-switch]')).toBeNull()
    expect($('[data-dirty]')).not.toBeNull()
    await click('[data-discard]')
    expect($('[data-dirty]')).toBeNull()
    expect($('[data-curve="charge_efficiency"] [data-standard-line]')).toBeNull()
    await click('[data-device="battery:bat_b"]')
    expect($('[data-device-open="battery:bat_b"]')).not.toBeNull()
  })

  it('allow edits but not saving when the backend binds saving to the control of devices', async () => {
    const state = freshState()
    state.writable = false
    const { $, nudge, click, saves, text, messages } = await open(state)
    expect(text('[data-read-mode]')).toBe(messages['profiles.read_mode_idle'])
    await nudge('charge_efficiency', 1, 'ArrowDown', 1)
    expect($('[data-dirty]')).not.toBeNull()
    expect($<HTMLButtonElement>('[data-save]')?.disabled).toBe(true)
    expect(text('[data-read-mode-blocked]')).toBe(messages['profiles.read_mode'])
    await click('[data-save]')
    expect(saves()).toEqual([])
  })

  it('say when the curve changed meanwhile, and show the message of EOS as plain text', async () => {
    const state = freshState()
    const { $, text, nudge, click, messages } = await open(state)
    await nudge('charge_efficiency', 1, 'ArrowDown', 1)
    state.refuse = { status: 'rejected', reason: 'profile_changed' }
    await click('[data-save]')
    expect(text('[data-profiles-message]')).toBe(messages['profiles.reason_profile_changed'])
    expect($('[data-dirty]')).toBeNull()
    await nudge('charge_efficiency', 1, 'ArrowDown', 1)
    state.refuse = { status: 'rejected', reason: 'eos_rejected', detail: '<b>efficiency</b> must be in the range (0, 1]' }
    await click('[data-save]')
    expect(text('[data-profiles-message]')).toBe(messages['profiles.reason_eos_rejected'])
    expect(text('[data-profiles-detail]')).toContain('<b>efficiency</b> must be in the range (0, 1]')
    expect($('[data-profiles-detail] b')).toBeNull()
    expect($('[data-dirty]')).not.toBeNull()
  })

  it('offer to remove the file that replaces a packaged curve only in the folded part, ask first and name every device', async () => {
    const state = freshState()
    state.behind = { battery: { 'generic-lfp': BATTERY_STANDARD } }
    state.documents.battery['generic-lfp'] = { source: 'user', doc: { ...BATTERY_STANDARD, battery_model: 'Mine over the standard' } }
    state.devices = [rows.battery('bat_a', 'generic-lfp'), rows.battery('bat_b', 'generic-lfp')]
    const { $, text, click, backend, mainText, messages } = await open(state)
    expect(mainText()).not.toContain(messages['profiles.delete_override']!)
    await click('[data-delete-override]')
    expect(text('[data-delete-confirm]')).toContain('Batterie bat_a')
    expect(text('[data-delete-confirm]')).toContain('Batterie bat_b')
    await click('[data-delete-cancel]')
    expect(backend.calls.some(call => call['op'] === 'delete')).toBe(false)
    await click('[data-delete-override]')
    await click('[data-delete-go]')
    expect(backend.calls.find(call => call['op'] === 'delete')).toMatchObject({ device_type: 'battery', device_id: 'bat_a', profile: 'generic-lfp', confirm: true })
    expect(state.documents.battery['generic-lfp']).toEqual({ source: 'package', doc: BATTERY_STANDARD })
    expect(text('[data-profiles-message]')).toBe(messages['profiles.deleted'])
    expect($('[data-override-file]')).toBeNull()
  })

  it('draw the curve of an inverter and add a power limit to a base that has none', async () => {
    const { standby_power_w: _standby, power_derating: _removed, ...plain } = asDoc(INVERTER_STANDARD)
    const state = freshState()
    state.documents.inverter['plain'] = { source: 'user', doc: plain }
    state.devices = [rows.inverter('inv_b', 'plain')]
    const { $, nudge, click, saves } = await open(state)
    expect($$count('[data-direction]')).toBe(2)
    expect($('.pe-empty[data-curve="power_derating"]')).not.toBeNull()
    await click('[data-add-curve]')
    expect($('[data-curve="power_derating"] .pe-empty')).toBeNull()
    await nudge('dc_to_ac_efficiency', 1, 'ArrowDown', 1)
    await click('[data-save]')
    expect(saves()[0]).not.toHaveProperty('name')
    const doc = asDoc(saves()[0]?.['document'])
    expect(doc['power_derating']).toEqual({ temperature_degC: [25, 60], power_fraction: [1, 1] })
    // The inverter curves keep the keys their schema knows: no interpolation field is added.
    expect(Object.keys(doc['dc_to_ac_efficiency']!).sort()).toEqual(['description', 'efficiency', 'load_fraction'])
    function $$count(selector: string) { return root.querySelectorAll(selector).length }
  })

  it('show the paired operating points of a heat pump as a chart and a table, read-only, instead of the COP table', async () => {
    const state = freshState()
    state.devices = [rows.heatPump('hp1', null, true)]
    state.heatPumps['hp1'] = HEAT_PUMP_OPERATING
    const { $, $$, text, messages, backend } = await open(state)
    expect(text('[data-section="cop"] h3')).toBe(messages['profiles.section_operating'])
    expect(text('[data-operating-points]')).toBe(messages['profiles.op_explain'])
    expect($('[data-grid="cop"]')).toBeNull()
    // One line per outdoor temperature; the point without electric power is left out and said so.
    expect($$('[data-operating-line]')).toHaveLength(3)
    expect($$('[data-operating-point]')).toHaveLength(9)
    expect($$('[data-operating-row]')).toHaveLength(9)
    expect(text('[data-operating-skipped]')).toBe(messages['profiles.op_skipped']!.replace('{count}', '1'))
    // The coldest and the warmest line carry their temperature; the delivery temperature is the same everywhere and stays out.
    expect($$('[data-operating-name]').map(item => item.textContent)).toEqual(['\u221215 °C', '7 °C'])
    expect(text('[data-operating-legend]')).toContain('\u221215 °C')
    expect($('[data-operating-table] thead')?.textContent).not.toContain(messages['profiles.axis_delivery'])
    expect($('[data-operating-table] summary')?.textContent).toBe('Alle Betriebspunkte als Tabelle')
    // A point is reachable by keyboard and says the same as its tooltip.
    const point = $$<HTMLButtonElement>('[data-operating-point]')[0]!
    expect(point.tagName).toBe('BUTTON')
    expect(point.getAttribute('aria-label')).toBe('Außentemperatur \u221215 °C, Wärmeleistung 2 kW, Stromaufnahme 1.000 W, Leistungszahl 2')
    expect($('[data-operating-tooltip]')).toBeNull()
    point.dispatchEvent(new FocusEvent('focus'))
    await flush()
    expect(text('[data-operating-tooltip]')).toBe(point.getAttribute('aria-label')!.split(', ').join(''))
    point.dispatchEvent(new FocusEvent('blur'))
    await flush()
    expect($('[data-operating-tooltip]')).toBeNull()
    // First row of the table: coldest series, lowest heat output.
    expect(cells('[data-operating-row]')).toEqual(['\u221215 °C', '2 kW', '1.000 W', '2'])
    // Looking at the points writes nothing.
    expect(backend.calls.map(call => call['op'])).not.toContain('save')
  })

  it('name the delivery temperature in tooltip and table only where it varies', async () => {
    const state = freshState()
    state.devices = [rows.heatPump('hp1', null, true)]
    state.heatPumps['hp1'] = {
      ...HEAT_PUMP_OPERATING,
      operating_points: [
        { outdoor_temperature_c: 2, delivery_temperature_c: 35, thermal_power_w: 3000, electric_power_w: 750 },
        { outdoor_temperature_c: 2, delivery_temperature_c: 45, thermal_power_w: 3000, electric_power_w: 1000 },
      ],
    }
    const { $, $$, text, messages } = await open(state)
    expect($$('[data-operating-line]')).toHaveLength(0)
    expect($$('[data-operating-point]')).toHaveLength(2)
    expect($('[data-operating-table] thead')?.textContent).toContain(messages['profiles.axis_delivery'])
    expect($$('[data-operating-point]')[1]!.getAttribute('aria-label')).toContain('Vorlauftemperatur 45 °C')
    expect(cells('[data-operating-row]')).toEqual(['2 °C', '35 °C', '3 kW', '750 W', '4'])
    // One outdoor temperature: no colour legend to read.
    expect($('[data-operating-legend]')).toBeNull()
  })

  it('keep a short note when no operating point of a heat pump is usable', async () => {
    const state = freshState()
    state.devices = [rows.heatPump('hp1', null, true)]
    state.heatPumps['hp1'] = { ...HEAT_PUMP_OPERATING, operating_points: [{ outdoor_temperature_c: 7, delivery_temperature_c: 35, thermal_power_w: 3000, electric_power_w: 0 }] }
    const { $, text, messages } = await open(state)
    expect(text('[data-operating-none]')).toBe(messages['profiles.op_none'])
    expect(text('[data-section="cop"] h3')).toBe(messages['profiles.section_cop'])
    expect($('[data-operating-chart]')).toBeNull()
    expect($('[data-operating-table]')).toBeNull()
  })

  it('edit the COP map of a heat pump, clamp a value above the Carnot limit and warn about a map that falls with the outdoor temperature', async () => {
    const state = freshState()
    state.devices = [rows.heatPump('hp1', null)]
    state.heatPumps['hp1'] = HEAT_PUMP_PROFILE
    const { $, $$, text, type, click, settle, saves, messages } = await open(state)
    expect($$('[data-grid="cop"] tbody tr')).toHaveLength(2)
    expect($('[data-cop-issues]')).toBeNull()
    // -7 °C outside and 35 °C flow: 308.15 K / 42 K = 7.3369, so 7.33 at most.
    await type(cell('cop', '0-0'), '9')
    await settle()
    expect($<HTMLInputElement>(cell('cop', '0-0'))?.value).toBe('7.33')
    expect(text('[data-cop-clamped]')).toBe(messages['profiles.cop_clamped']!.replace('{count}', '1'))
    // 7.33 at -7 °C and 4.1 at 7 °C: the COP must not fall when the outdoor air gets warmer.
    expect($('[data-cop-issues]')).not.toBeNull()
    await type(cell('cop', '0-0'), '2.6')
    await settle()
    expect($('[data-cop-issues]')).toBeNull()
    await type(cell('cop', '1-0'), '4.4')
    await click('[data-save]')
    const [save] = saves()
    expect(save).toMatchObject({ device_type: 'heat_pump', device_id: 'hp1', base: { profile: null } })
    const document = asDoc(save?.['document'])
    expect(document['thermal_max_points']).toEqual(HEAT_PUMP_PROFILE['thermal_max_points'])
    expect(document['cop_points']).toEqual(expect.arrayContaining([{ outdoor_temperature_c: 7, delivery_temperature_c: 35, cop: 4.4 }]))
    expect(text('[data-profiles-message]')).toBe(messages['profiles.saved'])
  })

  it('show a catalog preset without its values, switch preset and start an own map', async () => {
    const state = freshState()
    state.devices = [rows.heatPump('hp1', 'aira_6')]
    const { $, text, type, click, saves, messages } = await open(state)
    expect(text('[data-preset-note]')).toBe(messages['profiles.preset_note']!.replace('{preset}', 'aira_6'))
    expect($('[data-grid="cop"]')).toBeNull()
    expect(saves()).toEqual([])
    const select = $<HTMLSelectElement>('[name="heat_pump_preset"]')!
    select.value = 'stiebel_07_2'
    select.dispatchEvent(new Event('change', { bubbles: true }))
    await flush()
    await click('[data-use-preset]')
    expect(saves()[0]).toMatchObject({ device_type: 'heat_pump', device_id: 'hp1', preset: 'stiebel_07_2' })
    expect(saves()[0]).not.toHaveProperty('document')
    expect($<HTMLButtonElement>('[data-start-custom]')?.disabled).toBe(true)
    await type('[name="thermal_max_w"]', '7000', 'input')
    await click('[data-start-custom]')
    expect($('[data-grid="cop"]')).not.toBeNull()
    expect($<HTMLButtonElement>('[data-save]')?.disabled).toBe(true)
    await type(cell('cop', '0-0'), '2.5')
    expect($<HTMLButtonElement>('[data-save]')?.disabled).toBe(false)
    await click('[data-save]')
    const document = asDoc(saves()[1]?.['document'])
    expect(document['thermal_max_points']).toEqual([{ outdoor_temperature_c: 7, delivery_temperature_c: 35, thermal_power_w: 7000 }])
    expect(document['cop_points']).toEqual([{ outdoor_temperature_c: -7, delivery_temperature_c: 35, cop: 2.5 }])
  })

  it('show only what exists when there is no device', async () => {
    const empty = freshState()
    empty.devices = []
    const { $ } = await open(empty)
    expect($('[data-profiles-state="empty"]')).not.toBeNull()
    expect($('[data-device]')).toBeNull()
  })

  it('send only requests the Python backend accepts', async () => {
    const state = freshState()
    state.devices = [rows.battery('bat_a', 'generic-lfp', { charge_efficiency: 0.92 }), rows.inverter('inv_a', 'generic-hybrid'), rows.heatPump('hp2', null)]
    state.heatPumps['hp2'] = HEAT_PUMP_PROFILE
    const { backend, type, nudge, click, settle } = await open(state)
    await click('[data-single="charge_efficiency"] [data-single-remove]')
    await nudge('charge_efficiency', 1, 'ArrowDown', 1)
    await type('[data-curve="charge_efficiency"] [data-value="idle"]', '12')
    await click('[data-section="limits"] [data-unit="c_rate"]')
    await type(cell('charge_limit_crate', '0-2'), '0.9')
    await settle()
    await click('[data-save]')
    await click('[data-device="heat_pump:hp2"]')
    await type(cell('cop', '1-0'), '4.4')
    await settle()
    await click('[data-save]')
    const requests = backend.calls.map(call => ({ ...call }))
    for (const op of ['overview', 'document', 'curve', 'check', 'save']) expect(requests.some(call => call['op'] === op), op).toBe(true)
    expect(python<boolean[]>('profileRequests', requests)).toEqual(requests.map(() => true))
    // A request the backend must refuse: an unknown field and a bad name.
    expect(python<boolean[]>('profileRequests', [{ op: 'overview', extra: 1 }, { op: 'save', device_type: 'battery', device_id: 'x', profile: '../x', base: {} }])).toEqual([false, false])
  })

  it('use no header, nav or footer element: the panel styles those as its sticky title bar and tab bar', async () => {
    const { $$ } = await open()
    expect($$('[data-profile-editor] header, [data-profile-editor] nav, [data-profile-editor] footer')).toHaveLength(0)
  })

  it('texts exist in all three languages for the keys the editor uses', () => {
    const keys = (code: 'de' | 'en' | 'es') => Object.keys(languagePack(code).messages).filter(key => key.startsWith('profiles.')).sort()
    expect(keys('en')).toEqual(keys('de'))
    expect(keys('es')).toEqual(keys('de'))
    expect(keys('de').length).toBeGreaterThan(150)
    const placeholders = (text: string) => [...text.matchAll(/\{(\w+)\}/g)].map(match => match[1]).sort()
    for (const key of keys('de')) {
      expect(placeholders(languagePack('en').messages[key]!), key).toEqual(placeholders(languagePack('de').messages[key]!))
      expect(placeholders(languagePack('es').messages[key]!), key).toEqual(placeholders(languagePack('de').messages[key]!))
    }
  })
})
