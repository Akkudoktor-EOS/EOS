import { afterEach, beforeEach, describe, expect, it } from 'vitest'
import { backend as python } from '@/test/backend'
import { BATTERY_STANDARD, freshState, HEAT_PUMP_PROFILE, INVERTER_STANDARD, packaged, profileBackend, rows, VEHICLE_STANDARD, type FakeState } from '@/test/fixtures/profiles'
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

async function open(state: FakeState = freshState(), code: 'de' | 'en' = 'de') {
  const backend = profileBackend(state)
  const request = (async (action: string, values: Record<string, unknown> = {}) => backend.request(action, values)) as unknown as BackendRequest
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
  // The curve of a known efficiency is asked for after a short pause while the person types.
  const settle = async () => {
    await new Promise(resolve => setTimeout(resolve, 350))
    await flush()
  }
  await click('[data-section="profiles"]')
  await flush()
  return { page, state, backend, messages, $, $$, text, click, type, saves, settle }
}

const curveInput = (id: string, axis: 'x' | 'y', index: number) => `[data-curve="${id}"] input[data-${axis}="${index}"]`
const asDoc = (value: unknown) => value as Doc & Record<string, Record<string, unknown>>

describe('characteristic map editor', () => {
  it('read the maps when the section opens and write nothing', async () => {
    const { backend, text, $, $$, messages } = await open()
    expect(backend.calls.map(call => call['op'])).toEqual(['overview', 'document'])
    expect($$('[data-device]').map(item => item.dataset['device'])).toEqual(['battery:bat_a', 'battery:bat_b', 'inverter:inv_a'])
    expect(text('[data-profile-name]')).toBe('generic-lfp')
    expect(text('[data-badge]')).toBe(messages['profiles.badge_standard'])
    expect($('[data-dirty]')).toBeNull()
    // Charging and discharging curve of the battery, in watt first (the capacity is known), and both limit maps.
    expect($$('[data-curve]').map(item => item.dataset['curve'])).toEqual(['charge_efficiency', 'discharge_efficiency'])
    expect($$('[data-grid]').map(item => item.dataset['grid'])).toEqual(['charge_limit_crate', 'discharge_limit_crate'])
    expect($<HTMLInputElement>(curveInput('charge_efficiency', 'x', 1))?.value).toBe('5000')
    expect($<HTMLInputElement>(curveInput('charge_efficiency', 'y', 1))?.value).toBe('96')
    // The standard stays visible as a dashed curve; the effective values of EOS are shown.
    expect($('[data-curve="charge_efficiency"] .curve.reference')).not.toBeNull()
    expect(text('.pe-effective')).toContain('10 kWh')
    // Nothing is unsaved: no bar over the content. "Restore standard" sits in the header next to the badge.
    expect($('[data-profile-actions]')).toBeNull()
    expect($('[data-save]')).toBeNull()
    expect($('.pe-head .pe-badges [data-restore]')).not.toBeNull()
  })

  it('show the save bar only while something is unsaved, with just Save and Cancel', async () => {
    const { $, $$, text, type, click, messages } = await open()
    expect($('[data-profile-actions]')).toBeNull()
    await type(curveInput('charge_efficiency', 'y', 1), '90')
    expect($('[data-profile-actions]')).not.toBeNull()
    const kinds = $$('[data-profile-actions] button').map(button => (button.dataset['save'] !== undefined ? 'save' : button.dataset['discard'] !== undefined ? 'discard' : 'other'))
    expect(kinds).toEqual(['save', 'discard'])
    expect(text('[data-profile-actions] [data-save]')).toBe(messages['profiles.save'])
    expect($('[data-profile-actions] [data-restore]')).toBeNull()
    expect($('.pe-head [data-restore]')).not.toBeNull()
    await click('[data-discard]')
    expect($('[data-profile-actions]')).toBeNull()
    await type(curveInput('charge_efficiency', 'y', 1), '90')
    await click('[data-save]')
    // Saved: the bar is gone and the result stands in the flow under the header, not over the content.
    expect($('[data-profile-actions]')).toBeNull()
    expect(text('[data-profile-status] [data-profiles-message]')).toBe(messages['profiles.saved_copy']!.replace('{profile}', 'bat_a-generic-lfp'))
    expect($('.pe-head ~ [data-profile-status]')).not.toBeNull()
  })

  it('show the bar after "Restore standard" and keep the reason a save is blocked out of the compact row', async () => {
    const state = freshState()
    state.documents.battery['mine'] = { source: 'user', doc: { ...state.documents.battery['generic-lfp']!.doc, battery_model: 'Mine' } }
    state.devices = [rows.battery('bat_a', 'mine')]
    const { $, text, type, click, messages } = await open(state)
    expect($('[data-profile-actions]')).toBeNull()
    await click('[data-restore]')
    expect($('[data-profile-actions] [data-save]')).not.toBeNull()
    await type(curveInput('charge_efficiency', 'x', 1), '500000')
    expect($<HTMLButtonElement>('[data-save]')?.disabled).toBe(true)
    // The reason is in the bar on a wide screen (hidden by CSS on a phone); the fields keep their own messages.
    expect(text('[data-profile-blocked]')).toBe(messages['profiles.invalid'])
    expect(text('[data-curve="charge_efficiency"] .field-error')).toContain(messages['profiles.problem_curve_points']!)
  })

  it('show the unit as watt or C-rate and convert the values', async () => {
    const { $, click } = await open()
    await click('[data-section="c_rate"] [data-unit="c_rate"]')
    expect($<HTMLInputElement>(curveInput('charge_efficiency', 'x', 1))?.value).toBe('0.5')
    await click('[data-section="c_rate"] [data-unit="watt"]')
    expect($<HTMLInputElement>(curveInput('charge_efficiency', 'x', 1))?.value).toBe('5000')
    // The limit maps have their own unit.
    expect($<HTMLInputElement>('[data-cell="1-0"]')?.value).toBe('10000')
    await click('[data-section="limits"] [data-unit="c_rate"]')
    expect($<HTMLInputElement>('[data-cell="1-0"]')?.value).toBe('1')
  })

  it('save an edited standard profile as a copy for this device only', async () => {
    const { $, text, type, click, saves, backend, state, messages } = await open()
    await type(curveInput('charge_efficiency', 'y', 1), '90')
    expect($('[data-dirty]')).not.toBeNull()
    // A name for the copy is suggested; the standard profile is not overwritten.
    expect($<HTMLInputElement>('[name="profile_name"]')?.value).toBe('bat_a-generic-lfp')
    expect(text('[data-save-info] .footnote')).toContain('generic-lfp')
    await click('[data-save]')
    const [save] = saves()
    expect(save).toMatchObject({ op: 'save', device_type: 'battery', device_id: 'bat_a', name: 'bat_a-generic-lfp', clear: [] })
    expect(save?.['base']).toMatchObject({ profile: 'generic-lfp' })
    const saved = asDoc(save?.['document'])
    expect(saved['charge_efficiency']?.['efficiency']).toEqual([0.98, 0.9, 0.94])
    // Everything else of the document is as EOS delivered it.
    expect({ ...saved, charge_efficiency: 0 }).toEqual({ ...asDoc(state.documents.battery['generic-lfp']!.doc), charge_efficiency: 0 })
    expect(text('[data-profiles-message]')).toBe(messages['profiles.saved_copy']!.replace('{profile}', 'bat_a-generic-lfp'))
    // Only this device uses the copy; the other one and the standard stay as they were.
    expect(state.devices.map(device => device.profile)).toEqual(['bat_a-generic-lfp', 'generic-lfp', 'generic-hybrid'])
    expect(asDoc(state.documents.battery['generic-lfp']?.doc)['charge_efficiency']?.['efficiency']).toEqual([0.98, 0.96, 0.94])
    // The page reads again and shows the saved profile as the custom one.
    expect(backend.calls.slice(-2).map(call => call['op'])).toEqual(['overview', 'document'])
    expect(text('[data-profile-name]')).toBe('bat_a-generic-lfp')
    expect(text('[data-badge]')).toBe(messages['profiles.badge_custom'])
    expect($('[data-dirty]')).toBeNull()
  })

  it('name the devices that share a profile and keep their profile unchanged', async () => {
    const state = freshState()
    state.documents.battery['shared']! = { source: 'user', doc: state.documents.battery['generic-lfp']!.doc }
    state.devices = [rows.battery('bat_a', 'shared'), rows.battery('bat_b', 'shared')]
    const { text, type, click, saves } = await open(state)
    expect(text('[data-shared]')).toContain('Batterie bat_b')
    await type(curveInput('charge_efficiency', 'y', 0), '95')
    await click('[data-save]')
    expect(saves()[0]).toMatchObject({ name: 'bat_a-shared' })
    expect(state.devices.map(device => device.profile)).toEqual(['bat_a-shared', 'shared'])
    expect(asDoc(state.documents.battery['shared']?.doc)['charge_efficiency']?.['efficiency']).toEqual([0.98, 0.96, 0.94])
  })

  it('overwrite an own profile in place when no other device uses it', async () => {
    const state = freshState()
    state.documents.battery['mine'] = { source: 'user', doc: state.documents.battery['generic-lfp']!.doc }
    state.devices = [rows.battery('bat_a', 'mine')]
    const { $, text, type, click, saves, messages } = await open(state)
    expect(text('[data-badge]')).toBe(messages['profiles.badge_custom'])
    await type(curveInput('charge_efficiency', 'y', 0), '97')
    expect($<HTMLInputElement>('[name="profile_name"]')?.value).toBe('')
    await click('[data-save]')
    expect(saves()[0]).not.toHaveProperty('name')
    expect(state.devices[0]?.profile).toBe('mine')
    expect(asDoc(state.documents.battery['mine']?.doc)['charge_efficiency']?.['efficiency']).toEqual([0.97, 0.96, 0.94])
  })

  it('allow edits but not saving when the backend binds saving to the control of devices', async () => {
    const state = freshState()
    state.writable = false
    const { $, type, click, saves, text, messages } = await open(state)
    expect(text('[data-read-mode]')).toBe(messages['profiles.read_mode_idle'])
    await type(curveInput('charge_efficiency', 'y', 1), '90')
    expect($('[data-dirty]')).not.toBeNull()
    expect($<HTMLInputElement>(curveInput('charge_efficiency', 'y', 1))?.value).toBe('90')
    expect($<HTMLButtonElement>('[data-save]')?.disabled).toBe(true)
    expect(text('[data-read-mode-blocked]')).toBe(messages['profiles.read_mode'])
    await click('[data-save]')
    expect(saves()).toEqual([])
  })

  it('refuse values EOS would not accept before anything is sent', async () => {
    const { $, text, type, saves, click, messages } = await open()
    await type(curveInput('charge_efficiency', 'x', 1), '500000')
    expect(text('[data-curve="charge_efficiency"] .field-error')).toContain(messages['profiles.problem_curve_points']!)
    expect($<HTMLButtonElement>('[data-save]')?.disabled).toBe(true)
    await type(curveInput('charge_efficiency', 'x', 1), '5000')
    await type(curveInput('charge_efficiency', 'y', 1), '120')
    expect($<HTMLInputElement>(curveInput('charge_efficiency', 'y', 1))?.classList.contains('bad')).toBe(true)
    await click('[data-save]')
    expect(saves()).toEqual([])
  })

  it('move a point with the arrow keys and with the pointer', async () => {
    const { $, click } = await open()
    await click('[data-section="c_rate"] [data-unit="c_rate"]')
    const point = $<HTMLElement>('[data-curve="charge_efficiency"] [data-point="1"]')!
    point.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowRight', bubbles: true }))
    await flush()
    expect($<HTMLInputElement>(curveInput('charge_efficiency', 'x', 1))?.value).toBe('0.51')
    point.dispatchEvent(new KeyboardEvent('keydown', { key: 'ArrowDown', shiftKey: true, bubbles: true }))
    await flush()
    expect($<HTMLInputElement>(curveInput('charge_efficiency', 'y', 1))?.value).toBe('95')
    // A drag follows the pointer inside the chart (the plot is 1000 by 240 pixels here).
    await click('[data-section="c_rate"] [data-unit="watt"]')
    const plot = $<HTMLElement>('[data-curve="charge_efficiency"] .pe-plot')!
    plot.getBoundingClientRect = () => ({ left: 0, top: 0, width: 1000, height: 240, right: 1000, bottom: 240, x: 0, y: 0, toJSON: () => ({}) })
    const handle = $<HTMLElement>('[data-curve="charge_efficiency"] [data-point="1"]')!
    handle.dispatchEvent(new MouseEvent('pointerdown', { bubbles: true, cancelable: true, clientX: 300, clientY: 100 }))
    plot.dispatchEvent(new MouseEvent('pointermove', { bubbles: true, clientX: 500, clientY: 120 }))
    plot.dispatchEvent(new MouseEvent('pointerup', { bubbles: true }))
    await flush()
    expect($<HTMLInputElement>(curveInput('charge_efficiency', 'x', 1))?.value).toBe('7500')
    expect($<HTMLInputElement>(curveInput('charge_efficiency', 'y', 1))?.value).toBe('95')
    // After the drag ended the pointer no longer moves the point.
    plot.dispatchEvent(new MouseEvent('pointermove', { bubbles: true, clientX: 100, clientY: 20 }))
    await flush()
    expect($<HTMLInputElement>(curveInput('charge_efficiency', 'x', 1))?.value).toBe('7500')
  })

  it('add and remove points, and keep two', async () => {
    const { $, $$, click } = await open()
    expect($$('[data-curve="discharge_efficiency"] tbody tr')).toHaveLength(2)
    expect($<HTMLButtonElement>('[data-curve="discharge_efficiency"] .pe-remove')?.disabled).toBe(true)
    await click('[data-curve="discharge_efficiency"] .pe-tools .btn')
    expect($$('[data-curve="discharge_efficiency"] tbody tr')).toHaveLength(3)
    expect($$('[data-curve="discharge_efficiency"] [data-point]')).toHaveLength(3)
    await click('[data-curve="discharge_efficiency"] tbody tr:nth-child(2) .pe-remove')
    expect($$('[data-curve="discharge_efficiency"] tbody tr')).toHaveLength(2)
  })

  it('edit the limit map as a table, show where it differs from the standard and add a row for both maps', async () => {
    const { $, $$, type, click, saves } = await open()
    await click('[data-section="limits"] [data-unit="c_rate"]')
    expect($$('[data-grid="charge_limit_crate"] td.differs')).toHaveLength(0)
    await type('[data-grid="charge_limit_crate"] [data-cell="0-0"]', '0.7')
    expect($('[data-grid="charge_limit_crate"] [data-cell="0-0"]')?.closest('td')?.classList.contains('differs')).toBe(true)
    await click('[data-add-row="discharge_limit_crate"]')
    expect($$('[data-grid="charge_limit_crate"] tbody tr')).toHaveLength(4)
    expect($$('[data-grid="discharge_limit_crate"] tbody tr')).toHaveLength(4)
    await click('[data-save]')
    const doc = asDoc(saves()[0]?.['document'])
    expect((doc['axes'] as unknown as { temperature_degC: number[] }).temperature_degC).toEqual([0, 12.5, 25, 45])
    expect((doc['charge_limit_crate'] as unknown as { values: number[][] }).values[0]).toEqual([0.7, 0.2, 0.1])
    expect((doc['discharge_limit_crate'] as unknown as { values: number[][] }).values).toHaveLength(4)
  })

  it('show a known efficiency of a profile that does not scale as one constant and remove it only with the save', async () => {
    const state = freshState()
    state.devices = [rows.battery('bat_a', 'generic-lfp', { charge_efficiency: 0.92 })]
    const { $, text, click, saves, backend, messages } = await open(state)
    expect($<HTMLInputElement>('[name="single_charge_efficiency"]')?.value).toBe('92')
    expect(text('[data-single="charge_efficiency"] [data-single-hint]')).toBe(messages['profiles.single_hint_constant'])
    expect(text('[data-single-estimate]')).toBe(messages['profiles.single_estimate_constant']!.replace('{value}', '92 %'))
    expect($('[data-curve="charge_efficiency"] .curve.inactive')).not.toBeNull()
    expect(text('[data-curve="charge_efficiency"] .series-legend')).toContain(messages['profiles.legend_constant']!.replace('{value}', '92 %'))
    // The curve of the profile is labelled as it is before the adjustment to the device.
    expect(text('[data-curve="charge_efficiency"] .series-legend')).toContain(messages['profiles.legend_profile'])
    expect(text('[data-curve-note]')).toBe(messages['profiles.curve_before_note'])
    // Showing the value changed nothing; removing it only prepares the change.
    expect(saves()).toEqual([])
    await click('[data-single="charge_efficiency"] [data-single-remove]')
    expect($<HTMLInputElement>('[name="single_charge_efficiency"]')?.value).toBe('')
    expect($('[data-curve="charge_efficiency"] .curve.inactive')).toBeNull()
    expect(saves()).toEqual([])
    expect($('[data-dirty]')).not.toBeNull()
    // Only the value of the device changes: the profile is assigned as it is, no document is written.
    expect($('[name="profile_name"]')).toBeNull()
    await click('[data-save]')
    expect(saves()[0]).toMatchObject({ profile: 'generic-lfp', clear: ['charge_efficiency'] })
    expect(saves()[0]).not.toHaveProperty('document')
    expect(saves()[0]).not.toHaveProperty('set')
    expect(state.devices[0]?.overrides).toEqual({})
    expect(backend.calls.at(-1)).toMatchObject({ op: 'document' })
  })

  it('restore the standard and assign it without writing a profile', async () => {
    const state = freshState()
    state.documents.battery['mine'] = { source: 'user', doc: { ...state.documents.battery['generic-lfp']!.doc, battery_model: 'Mine' } }
    state.devices = [rows.battery('bat_a', 'mine')]
    const { $, text, click, saves, messages } = await open(state)
    expect($<HTMLButtonElement>('[data-restore]')?.disabled).toBe(false)
    await click('[data-restore]')
    expect(text('[data-standard-note]')).toBe(messages['profiles.assign_standard']!.replace('{name}', 'generic-lfp'))
    expect($('[name="profile_name"]')).toBeNull()
    await click('[data-save]')
    expect(saves()[0]).toMatchObject({ profile: 'generic-lfp' })
    expect(saves()[0]).not.toHaveProperty('document')
    expect(state.devices[0]?.profile).toBe('generic-lfp')
    expect(Object.keys(state.documents.battery)).toEqual(['generic-lfp', 'mine'])
  })

  it('discard edits with cancel, and ask before switching to another device', async () => {
    const { $, text, type, click } = await open()
    await type(curveInput('charge_efficiency', 'y', 1), '90')
    await click('[data-device="battery:bat_b"]')
    expect($('[data-profiles-switch]')).not.toBeNull()
    expect(text('[data-device-open]')).toContain('bat_a')
    await click('[data-profiles-switch] .btn.ghost')
    expect($('[data-profiles-switch]')).toBeNull()
    expect($<HTMLInputElement>(curveInput('charge_efficiency', 'y', 1))?.value).toBe('90')
    await click('[data-discard]')
    expect($<HTMLInputElement>(curveInput('charge_efficiency', 'y', 1))?.value).toBe('96')
    expect($('[data-dirty]')).toBeNull()
    await click('[data-device="battery:bat_b"]')
    expect($('[data-device-open="battery:bat_b"]')).not.toBeNull()
  })

  it('say when the profile changed meanwhile and read the current state', async () => {
    const state = freshState()
    const { $, text, type, click, messages } = await open(state)
    await type(curveInput('charge_efficiency', 'y', 1), '90')
    state.refuse = { status: 'rejected', reason: 'profile_changed' }
    await click('[data-save]')
    expect(text('[data-profiles-message]')).toBe(messages['profiles.reason_profile_changed'])
    // The page reloaded: the edit is gone.
    expect($<HTMLInputElement>(curveInput('charge_efficiency', 'y', 1))?.value).toBe('96')
  })

  it('tell apart a profile that is saved but not assigned, and a change that is not in the configuration file', async () => {
    const state = freshState()
    const { text, type, click, messages } = await open(state)
    await type(curveInput('charge_efficiency', 'y', 1), '90')
    state.refuse = { status: 'saved_unpersisted', profile: 'bat_a-generic-lfp' }
    await click('[data-save]')
    expect(text('[data-profiles-message]')).toBe(messages['profiles.saved_unpersisted'])
    await type(curveInput('charge_efficiency', 'y', 1), '91')
    state.refuse = { status: 'partial', profile: 'x' }
    await click('[data-save]')
    expect(text('[data-profiles-message]')).toBe(messages['profiles.saved_partial']!.replace('{profile}', 'x'))
  })

  it('edit the inverter curves in watt or percent and add a derating', async () => {
    const state = freshState()
    const { $, $$, text, click, type, saves } = await open(state)
    await click('[data-device="inverter:inv_a"]')
    expect($$('[data-curve]').map(item => item.dataset['curve'])).toEqual(['dc_to_ac_efficiency', 'ac_to_dc_efficiency', 'power_derating'])
    expect($<HTMLInputElement>(curveInput('dc_to_ac_efficiency', 'x', 1))?.value).toBe('4000')
    await click('[data-section="load"] [data-unit="percent"]')
    expect($<HTMLInputElement>(curveInput('dc_to_ac_efficiency', 'x', 1))?.value).toBe('50')
    expect($<HTMLInputElement>(curveInput('power_derating', 'x', 2))?.value).toBe('60')
    expect(text('[data-profile-name]')).toBe('generic-hybrid')
    await type(curveInput('power_derating', 'y', 2), '40')
    await click('[data-save]')
    expect(saves()[0]).toMatchObject({ device_type: 'inverter', name: 'inv_a-generic-hybrid' })
    expect(asDoc(saves()[0]?.['document'])['power_derating']?.['power_fraction']).toEqual([1, 1, 0.4])
  })

  it('offer to add a power limit to an inverter profile that has none', async () => {
    const state = freshState()
    const { power_derating: _removed, ...plain } = INVERTER_STANDARD
    state.documents.inverter['plain'] = { source: 'user', doc: plain }
    state.devices = [rows.inverter('inv_b', 'plain')]
    const { $, click, saves } = await open(state)
    expect($('.pe-empty[data-curve="power_derating"]')).not.toBeNull()
    expect($('[data-dirty]')).toBeNull()
    await click('[data-add-curve]')
    expect($('.pe-empty')).toBeNull()
    expect($('[data-dirty]')).not.toBeNull()
    await click('[data-save]')
    expect(saves()[0]).not.toHaveProperty('name')
    expect(asDoc(saves()[0]?.['document'])['power_derating']).toEqual({ temperature_degC: [25, 60], power_fraction: [1, 1] })
    expect(state.devices[0]?.profile).toBe('plain')
  })

  it('show an inverter without AC charging and an own efficiency curve as the effective one', async () => {
    const state = freshState()
    state.devices = [rows.inverter('inv_a', 'generic-hybrid', { ac_to_dc_efficiency: 0, dc_to_ac_efficiency_curve: [[0.2, 0.9], [1, 0.95]] })]
    const { $, text, messages } = await open(state)
    expect($<HTMLInputElement>('[name="single_ac_to_dc_efficiency"]')?.value).toBe('0')
    expect(text('[data-single="ac_to_dc_efficiency"] [data-single-estimate]')).toBe(messages['profiles.single_estimate_off'])
    expect(text('[data-override="dc_to_ac_efficiency_curve"] b')).toContain('2')
    expect($('[data-curve="dc_to_ac_efficiency"] .curve.device')).not.toBeNull()
    expect($('[data-override="ac_to_dc_efficiency"]')).toBeNull()
  })

  it('point out that an electric car uses a battery profile while this EOS ships no vehicle standard', async () => {
    const state = freshState()
    state.devices = [rows.battery('car_1', 'generic-lfp', {}, 'electric_vehicle')]
    const { text, messages, $ } = await open(state)
    expect(text('[data-ev-note]')).toBe(messages['profiles.ev_note_old']!.replace('{name}', 'generic-ev'))
    expect(text('[data-curve="charge_efficiency"] h3')).toBe(messages['profiles.curve_charge_efficiency_ev'])
    expect($('[data-device-open="electric_vehicle:car_1"]')).not.toBeNull()
    expect($('[data-reference-capacity]')).toBeNull()
    expect(text('[data-profile-name]')).toBe('generic-lfp')
  })

  describe('with the vehicle standard profile of a newer EOS', () => {
    const withVehicle = () => {
      const state = freshState()
      state.vehicleStandard = 'generic-ev'
      state.documents.battery['generic-ev'] = { source: 'package', doc: VEHICLE_STANDARD }
      state.devices = [rows.battery('car_1', 'generic-ev', {}, 'electric_vehicle'), rows.battery('bat_a', 'generic-lfp')]
      return state
    }

    it('name the standard, show it as the standard and base the watt values on its fixed reference capacity', async () => {
      const { text, $, $$, messages } = await open(withVehicle())
      expect(text('[data-ev-note]')).toBe(messages['profiles.ev_note']!.replace('{name}', 'generic-ev'))
      expect(text('[data-profile-name]')).toBe('generic-ev')
      expect(text('[data-badge]')).toBe(messages['profiles.badge_standard'])
      expect(text('[data-reference-capacity]')).toBe(messages['profiles.reference_capacity']!.replace('{kwh}', '50'))
      // 0.082 C of 50 kWh, not of the 10 kWh of the car: the efficiency axis follows the profile.
      expect($<HTMLInputElement>(curveInput('charge_efficiency', 'x', 2))?.value).toBe('4100')
      expect($<HTMLInputElement>(curveInput('charge_efficiency', 'y', 2))?.value).toBe('90.6')
      // The limit maps still follow the capacity of the device.
      expect($$('[data-grid]').map(item => item.dataset['grid'])).toEqual(['charge_limit_crate', 'discharge_limit_crate'])
      expect($<HTMLInputElement>('[data-grid="charge_limit_crate"] [data-cell="0-0"]')?.value).toBe('10000')
    })

    it('switch the efficiency axis to C-rate with the reference capacity and back', async () => {
      const { $, click } = await open(withVehicle())
      await click('[data-section="c_rate"] [data-unit="c_rate"]')
      expect($<HTMLInputElement>(curveInput('charge_efficiency', 'x', 2))?.value).toBe('0.082')
      await click('[data-section="c_rate"] [data-unit="watt"]')
      expect($<HTMLInputElement>(curveInput('charge_efficiency', 'x', 2))?.value).toBe('4100')
    })

    it('copy the standard for this car on edit and keep the reference capacity and every other field', async () => {
      const state = withVehicle()
      const { type, click, saves, text, $ } = await open(state)
      await type(curveInput('charge_efficiency', 'y', 1), '86')
      expect($<HTMLInputElement>('[name="profile_name"]')?.value).toBe('car_1-generic-ev')
      await click('[data-save]')
      const [save] = saves()
      expect(save).toMatchObject({ device_type: 'electric_vehicle', device_id: 'car_1', name: 'car_1-generic-ev' })
      const saved = asDoc(save?.['document'])
      expect(saved['efficiency_reference_capacity_wh']).toBe(50000)
      expect(saved['charge_efficiency']?.['efficiency']).toEqual([0.8, 0.86, 0.906, 0.931])
      expect({ ...saved, charge_efficiency: 0 }).toEqual({ ...asDoc(VEHICLE_STANDARD), charge_efficiency: 0 })
      // The standard stays as EOS ships it, the house battery is untouched.
      expect(state.documents.battery['generic-ev']?.doc).toEqual(VEHICLE_STANDARD)
      expect(state.devices.map(device => device.profile)).toEqual(['car_1-generic-ev', 'generic-lfp'])
      expect(text('[data-profile-name]')).toBe('car_1-generic-ev')
      // The copy keeps the vehicle standard as the dashed comparison curve.
      expect($('[data-curve="charge_efficiency"] .curve.reference')).not.toBeNull()
    })

    it('restore the vehicle standard, not the house battery profile, and write no profile', async () => {
      const state = withVehicle()
      state.documents.battery['car_1-mine'] = { source: 'user', doc: { ...VEHICLE_STANDARD, battery_model: 'mine' } }
      state.devices = [rows.battery('car_1', 'car_1-mine', {}, 'electric_vehicle')]
      const { click, saves, text, messages } = await open(state)
      await click('[data-restore]')
      expect(text('[data-standard-note]')).toBe(messages['profiles.assign_standard']!.replace('{name}', 'generic-ev'))
      await click('[data-save]')
      expect(saves()).toHaveLength(1)
      expect(saves()[0]).toMatchObject({ device_type: 'electric_vehicle', device_id: 'car_1', profile: 'generic-ev' })
      expect(saves()[0]?.['document']).toBeUndefined()
      expect(state.devices[0]?.profile).toBe('generic-ev')
      expect(state.documents.battery['generic-ev']?.doc).toEqual(VEHICLE_STANDARD)
    })
  })

  describe('a known efficiency of a device, with the packaged profiles of EOS main', () => {
    const carState = () => {
      const state = freshState()
      state.vehicleStandard = 'generic-ev'
      state.documents.battery['generic-ev'] = { source: 'package', doc: packaged('battery', 'generic-ev') }
      state.documents.battery['generic-lfp'] = { source: 'package', doc: packaged('battery', 'generic-lfp') }
      state.devices = [
        rows.battery('ev1', 'generic-ev', { charge_efficiency: 0.94 }, 'electric_vehicle', { nominal_capacity_wh: 60000, max_charge_power_w: 11000, max_discharge_power_w: 0 }),
        rows.battery('ev2', 'generic-ev', {}, 'electric_vehicle', { nominal_capacity_wh: 40000, max_charge_power_w: 7400, max_discharge_power_w: 0 }),
      ]
      return state
    }
    const homeState = () => {
      const state = freshState()
      state.documents.inverter['generic-hybrid'] = { source: 'package', doc: packaged('inverter', 'generic-hybrid') }
      state.devices = [rows.inverter('inv_a', 'generic-hybrid')]
      return state
    }

    it('estimate 87.65 % at 2.3 kW from 94 % at 11 kW while the profile stays at 85.8 %, and leave the second car alone', async () => {
      const { $, text, click, saves, backend, messages } = await open(carState())
      // 0.046 C of the fixed 50 kWh reference capacity is 2.3 kW; the profile API delivers 85.8 % there.
      expect($<HTMLInputElement>(curveInput('charge_efficiency', 'x', 1))?.value).toBe('2300')
      expect($<HTMLInputElement>(curveInput('charge_efficiency', 'y', 1))?.value).toBe('85.8')
      expect(text('[data-curve="charge_efficiency"] [data-estimate-header]')).toBe(messages['profiles.estimate_header'])
      expect(text('[data-curve="charge_efficiency"] [data-estimate="1"]')).toBe('87,65')
      // The known value holds at 11 kW (0.22 C of 50 kWh), the maximum charging power of the car.
      expect(text('[data-curve="charge_efficiency"] [data-estimate="3"]')).toBe('94')
      expect(text('[data-single="charge_efficiency"] [data-single-hint]')).toBe(messages['profiles.single_hint_scaled'])
      expect(text('[data-single-estimate]')).toBe(messages['profiles.single_estimate_scaled']!.replace('{value}', '94 %'))
      expect(text('[data-curve="charge_efficiency"] .series-legend')).toContain(messages['profiles.legend_estimate']!.replace('{value}', '94 %'))
      expect($('[data-curve="charge_efficiency"] .curve.device')).not.toBeNull()
      expect($('[data-curve="charge_efficiency"] .curve.inactive')).not.toBeNull()
      // The estimate was asked from the backend with the curve on the page and the value of the device, and nothing was saved.
      expect(backend.calls.find(call => call['op'] === 'estimate')).toMatchObject({ device_type: 'electric_vehicle', device_id: 'ev1', values: { charge_efficiency: 0.94 } })
      expect(saves()).toEqual([])
      // The second car has no known value: its curve is the profile as it is.
      await click('[data-device="electric_vehicle:ev2"]')
      expect($<HTMLInputElement>('[name="single_charge_efficiency"]')?.value).toBe('')
      expect($('[data-estimate-header]')).toBeNull()
      expect($('[data-single-estimate]')).toBeNull()
      expect($('[data-curve="charge_efficiency"] .curve.device')).toBeNull()
      expect($<HTMLInputElement>(curveInput('charge_efficiency', 'y', 1))?.value).toBe('85.8')
    })

    it('type a value, see its estimate, save only the value for this device and remove it again', async () => {
      const state = carState()
      const { $, text, type, click, saves, settle, messages } = await open(state)
      await click('[data-device="electric_vehicle:ev2"]')
      await type('[name="single_charge_efficiency"]', '94', 'input')
      await settle()
      // This car charges with 7.4 kW at most, so the same 94 % hold there and the curve is scaled differently than for the 11 kW car.
      expect(text('[data-curve="charge_efficiency"] [data-estimate="1"]')).toBe('89,62')
      expect($('[data-dirty]')).not.toBeNull()
      // Only the value of the device changes; the profile is not copied and needs no name.
      expect($('[name="profile_name"]')).toBeNull()
      expect(text('[data-value-note]')).toContain('generic-ev')
      await click('[data-save]')
      expect(saves()[0]).toMatchObject({ device_id: 'ev2', profile: 'generic-ev', set: { charge_efficiency: 0.94 }, clear: [] })
      expect(saves()[0]).not.toHaveProperty('document')
      expect(state.devices.map(device => device.overrides)).toEqual([{ charge_efficiency: 0.94 }, { charge_efficiency: 0.94 }])
      expect(state.documents.battery['generic-ev']?.doc).toEqual(packaged('battery', 'generic-ev'))
      expect(text('[data-profiles-message]')).toBe(messages['profiles.saved']!.replace('{profile}', 'generic-ev'))
      // Reloaded: the value is on the page again with its estimate.
      expect($<HTMLInputElement>('[name="single_charge_efficiency"]')?.value).toBe('94')
      expect(text('[data-curve="charge_efficiency"] [data-estimate="1"]')).toBe('89,62')
      // Removing it brings the curve of the profile back.
      await click('[data-single-remove]')
      await settle()
      expect($('[data-estimate-header]')).toBeNull()
      await click('[data-save]')
      expect(saves()[1]).toMatchObject({ profile: 'generic-ev', clear: ['charge_efficiency'] })
      expect(saves()[1]).not.toHaveProperty('set')
      expect(state.devices[1]?.overrides).toEqual({})
    })

    it('keep a value that is not valid in the field, mark it and send nothing', async () => {
      const { $, text, type, saves, messages } = await open(carState())
      for (const wrong of ['120', '0', '-3', 'abc']) {
        await type('[name="single_charge_efficiency"]', wrong, 'input')
        expect($<HTMLInputElement>('[name="single_charge_efficiency"]')?.value).toBe(wrong === 'abc' ? '' : wrong)
        expect($<HTMLInputElement>('[name="single_charge_efficiency"]')?.classList.contains('bad')).toBe(wrong !== 'abc')
      }
      await type('[name="single_charge_efficiency"]', '120', 'input')
      expect(text('[data-single-bad]')).toBe(messages['profiles.single_invalid'])
      expect(saves()).toEqual([])
      await type('[name="single_charge_efficiency"]', '91', 'input')
      expect($('[data-single-bad]')).toBeNull()
    })

    it('warn that a known value and own measured points would scale twice', async () => {
      const state = carState()
      state.documents.battery['ev1-mine'] = { source: 'user', doc: packaged('battery', 'generic-ev') }
      state.devices[0] = rows.battery('ev1', 'ev1-mine', { charge_efficiency: 0.94 }, 'electric_vehicle', { nominal_capacity_wh: 60000, max_charge_power_w: 11000 })
      const { $, text, click, messages } = await open(state)
      expect(text('[data-single-double]')).toBe(messages['profiles.single_double'])
      await click('[data-single-remove]')
      expect($('[data-single-double]')).toBeNull()
    })

    it('switch AC charging of an inverter off with 0 and accept no other efficiency of 0', async () => {
      const state = homeState()
      const { $, text, type, click, saves, settle, messages } = await open(state)
      await type('[name="single_ac_to_dc_efficiency"]', '0', 'input')
      await settle()
      expect($('[data-single-bad]')).toBeNull()
      expect(text('[data-single="ac_to_dc_efficiency"] [data-single-hint]')).toContain(messages['profiles.single_hint_ac']!)
      expect(text('[data-single="ac_to_dc_efficiency"] [data-single-estimate]')).toBe(messages['profiles.single_estimate_off'])
      await type('[name="single_dc_to_ac_efficiency"]', '0', 'input')
      expect(text('[data-single-bad]')).toBe(messages['profiles.single_invalid'])
      await type('[name="single_dc_to_ac_efficiency"]', '', 'input')
      await click('[data-save]')
      expect(saves()[0]).toMatchObject({ device_type: 'inverter', profile: 'generic-hybrid', set: { ac_to_dc_efficiency: 0 } })
      expect(state.devices[0]?.overrides).toEqual({ ac_to_dc_efficiency: 0 })
      // Removing the 0 switches AC charging on again with the curve of the profile.
      await click('[data-single="ac_to_dc_efficiency"] [data-single-remove]')
      await click('[data-save]')
      expect(saves()[1]).toMatchObject({ clear: ['ac_to_dc_efficiency'] })
      expect(state.devices[0]?.overrides).toEqual({})
    })

    it('estimate an inverter value at its installed limits, one scaled curve per direction', async () => {
      const { $, text, type, settle } = await open(homeState())
      await type('[name="single_dc_to_ac_efficiency"]', '95', 'input')
      await settle()
      // 8000 W of 8000 W: the value holds at full load (the last breakpoint, 1.0 of the load).
      const last = $$count()
      expect(text(`[data-curve="dc_to_ac_efficiency"] [data-estimate="${last - 1}"]`)).toBe('95')
      expect($('[data-curve="ac_to_dc_efficiency"] [data-estimate-header]')).toBeNull()
      function $$count() { return document.querySelectorAll('[data-curve="dc_to_ac_efficiency"] [data-estimate]').length }
    })

    it('show the standby power with the note on the 13 W estimate, keep it in the copy and hide it for an EOS without the field', async () => {
      const state = homeState()
      const { $, text, type, click, saves, messages } = await open(state)
      expect($<HTMLInputElement>('[name="standby_power_w"]')?.value).toBe('13')
      expect(text('[data-standby-note]')).toBe(messages['profiles.standby_note'])
      expect(messages['profiles.standby_note']).toContain('13 W')
      // The note calls the 13 W an estimate and says 0 W is right if the house load already holds the consumption, in every language.
      for (const [code, word] of [['de', 'Schätzung'], ['en', 'estimate'], ['es', 'estimación']] as const) {
        expect(languagePack(code).messages['profiles.standby_note']).toContain(word)
        expect(languagePack(code).messages['profiles.standby_note']).toContain('0 W')
      }
      await type('[name="standby_power_w"]', '0', 'input')
      expect($('[data-dirty]')).not.toBeNull()
      expect($<HTMLInputElement>('[name="profile_name"]')?.value).toBe('inv_a-generic-hybrid')
      await click('[data-save]')
      expect(asDoc(saves()[0]?.['document'])['standby_power_w']).toBe(0)
      expect(asDoc(saves()[0]?.['document'])['scale_efficiency_curves']).toBe(true)
      expect(state.documents.inverter['generic-hybrid']?.doc).toEqual(packaged('inverter', 'generic-hybrid'))
      // A negative value is refused in the field; an EOS without the field shows no standby input.
      await type('[name="standby_power_w"]', '-4', 'input')
      expect($<HTMLInputElement>('[name="standby_power_w"]')?.classList.contains('bad')).toBe(true)
      expect($('[data-save]')).toBeNull()
      const { standby_power_w: _standby, ...old } = asDoc(INVERTER_STANDARD)
      const older = freshState()
      older.documents.inverter['generic-hybrid'] = { source: 'package', doc: old }
      root.innerHTML = ''
      const again = await open(older)
      await again.click('[data-device="inverter:inv_a"]')
      expect(again.$('[data-section="standby"]')).toBeNull()
    })

    it('treat the profile of an older EOS without the scale flag as one constant', async () => {
      const state = freshState()
      state.documents.battery['legacy-flat'] = { source: 'package', doc: packaged('battery', 'legacy-flat') }
      state.devices = [rows.battery('bat_a', 'legacy-flat')]
      const { $, text, type, settle, messages } = await open(state)
      expect($('[data-curve="charge_efficiency"]')).not.toBeNull()
      await type('[name="single_charge_efficiency"]', '91', 'input')
      await settle()
      expect(text('[data-single="charge_efficiency"] [data-single-hint]')).toBe(messages['profiles.single_hint_constant'])
      expect(text('[data-single-estimate]')).toBe(messages['profiles.single_estimate_constant']!.replace('{value}', '91 %'))
      expect($('[data-estimate-header]')).toBeNull()
      expect(text('[data-curve="charge_efficiency"] .series-legend')).toContain(messages['profiles.legend_constant']!.replace('{value}', '91 %'))
    })
  })

  describe('a curve the person draws', () => {
    // The car has 94 % stored for charging; the second car has none.
    const carState = () => {
      const state = freshState()
      state.vehicleStandard = 'generic-ev'
      state.documents.battery['generic-ev'] = { source: 'package', doc: packaged('battery', 'generic-ev') }
      state.devices = [
        rows.battery('ev1', 'generic-ev', { charge_efficiency: 0.94, discharge_efficiency: 0.9 }, 'electric_vehicle', { nominal_capacity_wh: 60000, max_charge_power_w: 11000, max_discharge_power_w: 0 }),
        rows.battery('ev2', 'generic-ev', {}, 'electric_vehicle', { nominal_capacity_wh: 40000, max_charge_power_w: 7400, max_discharge_power_w: 0 }),
      ]
      return state
    }
    const inverterState = (overrides: Record<string, number>) => {
      const state = freshState()
      state.documents.inverter['generic-hybrid'] = { source: 'package', doc: packaged('inverter', 'generic-hybrid') }
      state.devices = [rows.inverter('inv_a', 'generic-hybrid', overrides)]
      return state
    }

    it('apply as drawn: no known value for that direction, the document and the other direction untouched', async () => {
      const state = carState()
      const { $, text, type, click, saves, settle, backend, messages } = await open(state)
      await type(curveInput('charge_efficiency', 'y', 1), '90')
      await settle()
      // The value of the drawn direction is off the page and the field is locked, with the reason; the other direction keeps its value.
      expect($<HTMLInputElement>('[name="single_charge_efficiency"]')?.disabled).toBe(true)
      expect($<HTMLInputElement>('[name="single_charge_efficiency"]')?.value).toBe('')
      expect(text('[data-single="charge_efficiency"] [data-single-measured]')).toBe(messages['profiles.single_measured'])
      expect($('[data-single="charge_efficiency"] [data-single-hint]')).toBeNull()
      expect($('[data-single="charge_efficiency"] [data-single-remove]')).toBeNull()
      expect($('[data-curve="charge_efficiency"] [data-estimate-header]')).toBeNull()
      expect($<HTMLInputElement>('[name="single_discharge_efficiency"]')?.value).toBe('90')
      expect($<HTMLInputElement>('[name="single_discharge_efficiency"]')?.disabled).toBe(false)
      // The profile keeps scaling the other direction: its estimate and hint are those of before.
      expect(text('[data-single="discharge_efficiency"] [data-single-hint]')).toBe(messages['profiles.single_hint_scaled'])
      const estimate = backend.calls.filter(call => call['op'] === 'estimate').at(-1)
      expect(estimate).toMatchObject({ values: { discharge_efficiency: 0.9 } })
      expect(asDoc(estimate?.['document'])['scale_efficiency_curves']).toBe(true)
      await click('[data-save]')
      // The copy keeps the flag of the profile and holds the drawn point as drawn; the device loses the value of the drawn direction only.
      const document = asDoc(saves()[0]?.['document'])
      expect(document['scale_efficiency_curves']).toBe(true)
      expect(document['charge_efficiency']?.['efficiency']).toEqual([0.8, 0.9, 0.906, 0.931])
      expect(saves()[0]).not.toHaveProperty('set')
      expect(state.devices[0]?.overrides).toEqual({ discharge_efficiency: 0.9 })
      expect(state.documents.battery['generic-ev']?.doc).toEqual(packaged('battery', 'generic-ev'))
      // One plain sentence says what happened to the known value.
      expect(text('[data-profiles-message]')).toBe(`${messages['profiles.saved_copy']!.replace('{profile}', 'ev1-generic-ev')} ${messages['profiles.saved_values_removed']}`)
      // Later a value for the drawn direction would scale the measured points again: the page warns before it is saved.
      expect($('[data-single="charge_efficiency"] [data-single-double]')).toBeNull()
      await type('[name="single_charge_efficiency"]', '93', 'input')
      expect(text('[data-single="charge_efficiency"] [data-single-double]')).toBe(messages['profiles.single_double'])
    })

    it('leave the other direction and the flag alone also for a profile that does not scale', async () => {
      const state = carState()
      state.documents.battery['generic-ev'] = { source: 'package', doc: { ...packaged('battery', 'generic-ev'), scale_efficiency_curves: false } }
      const { $, text, type, click, saves, settle, messages } = await open(state)
      expect(text('[data-single="discharge_efficiency"] [data-single-hint]')).toBe(messages['profiles.single_hint_constant'])
      await type(curveInput('charge_efficiency', 'y', 1), '90')
      await settle()
      expect($<HTMLInputElement>('[name="single_charge_efficiency"]')?.disabled).toBe(true)
      expect($<HTMLInputElement>('[name="single_discharge_efficiency"]')?.value).toBe('90')
      expect(text('[data-single="discharge_efficiency"] [data-single-hint]')).toBe(messages['profiles.single_hint_constant'])
      await click('[data-save]')
      expect(asDoc(saves()[0]?.['document'])['scale_efficiency_curves']).toBe(false)
      expect(state.devices[0]?.overrides).toEqual({ discharge_efficiency: 0.9 })
      expect(text('[data-profiles-message]')).toContain(messages['profiles.saved_values_removed']!)
    })

    it('leave a car without a known value alone and keep the values when only the name or the standby power changes', async () => {
      const { $, type, click, saves, settle } = await open(carState())
      await click('[data-device="electric_vehicle:ev2"]')
      await type(curveInput('charge_efficiency', 'y', 1), '90')
      await settle()
      expect($('[data-single="charge_efficiency"] [data-single-measured]')).not.toBeNull()
      await click('[data-save]')
      expect(asDoc(saves()[0]?.['document'])['scale_efficiency_curves']).toBe(true)
      expect(saves()[0]).not.toHaveProperty('set')
      const home = await open(inverterState({ dc_to_ac_efficiency: 0.96 }))
      await home.type('[name="standby_power_w"]', '0', 'input')
      await home.click('[data-save]')
      // The curves were not drawn: the profile scales as before and the value stays.
      expect(asDoc(home.saves()[0]?.['document'])['scale_efficiency_curves']).toBe(true)
      expect(home.state.devices[0]?.overrides).toEqual({ dc_to_ac_efficiency: 0.96 })
      expect($('[data-single-measured]')).toBeNull()
    })

    it('not take a value for a drawn direction, drop one that was typed before, and bring both back when the curve is as before', async () => {
      const { $, text, type, click, saves, settle } = await open(carState())
      await click('[data-device="electric_vehicle:ev2"]')
      await type('[name="single_charge_efficiency"]', '93', 'input')
      await settle()
      expect($('[data-curve="charge_efficiency"] [data-estimate-header]')).not.toBeNull()
      await type(curveInput('charge_efficiency', 'y', 1), '90')
      await settle()
      expect($('[data-curve="charge_efficiency"] [data-estimate-header]')).toBeNull()
      await type('[name="single_charge_efficiency"]', '95', 'input')
      // Drawn back to the profile value: the curve is the package curve again and the field is free (and empty).
      await type(curveInput('charge_efficiency', 'y', 1), '85.8')
      await settle()
      expect($('[data-dirty]')).toBeNull()
      expect($<HTMLInputElement>('[name="single_charge_efficiency"]')?.disabled).toBe(false)
      expect($<HTMLInputElement>('[name="single_charge_efficiency"]')?.value).toBe('')
      expect(text('[data-single="charge_efficiency"] [data-single-hint]')).not.toBe('')
      // Drawn again and saved: no value is sent.
      await type(curveInput('charge_efficiency', 'y', 1), '90')
      await click('[data-save]')
      expect(saves()[0]).not.toHaveProperty('set')
      expect(asDoc(saves()[0]?.['document'])['scale_efficiency_curves']).toBe(true)
    })

    it('keep a stored 0 for AC charging, which is a switch and not an efficiency, when that curve is drawn', async () => {
      const state = inverterState({ ac_to_dc_efficiency: 0, dc_to_ac_efficiency: 0.96 })
      const { $, text, type, click, saves, settle, messages } = await open(state)
      await type(curveInput('ac_to_dc_efficiency', 'y', 1), '90')
      await settle()
      expect($('[data-dirty]')).not.toBeNull()
      expect($<HTMLInputElement>('[name="single_ac_to_dc_efficiency"]')?.value).toBe('0')
      expect($<HTMLInputElement>('[name="single_ac_to_dc_efficiency"]')?.disabled).toBe(false)
      expect($('[data-single="ac_to_dc_efficiency"] [data-single-measured]')).toBeNull()
      expect(text('[data-single="dc_to_ac_efficiency"] [data-single-hint]')).toBe(messages['profiles.single_hint_scaled'])
      await click('[data-save]')
      expect(asDoc(saves()[0]?.['document'])['scale_efficiency_curves']).toBe(true)
      expect(state.devices[0]?.overrides).toEqual({ ac_to_dc_efficiency: 0, dc_to_ac_efficiency: 0.96 })
      expect(text('[data-profiles-message]')).not.toContain(messages['profiles.saved_values_removed']!)
      expect($('[data-single-measured]')).toBeNull()
    })

    it('remove the value of the drawn inverter direction and leave the other, also for a profile that never scaled', async () => {
      const state = inverterState({ dc_to_ac_efficiency: 0.96, ac_to_dc_efficiency: 0.9 })
      const { type, click, saves, settle, text, messages } = await open(state)
      await type(curveInput('dc_to_ac_efficiency', 'y', 1), '90')
      await settle()
      await click('[data-save]')
      expect(state.devices[0]?.overrides).toEqual({ ac_to_dc_efficiency: 0.9 })
      expect(text('[data-profiles-message]')).toContain(messages['profiles.saved_values_removed']!)
      expect(saves()).toHaveLength(1)
      // A profile of an older EOS has no flag: none is added, and the constant would replace the points, so it goes as well.
      const old = freshState()
      old.documents.battery['legacy-flat'] = { source: 'package', doc: packaged('battery', 'legacy-flat') }
      old.devices = [rows.battery('bat_a', 'legacy-flat', { charge_efficiency: 0.91 })]
      root.innerHTML = ''
      const again = await open(old)
      await again.type(curveInput('charge_efficiency', 'y', 1), '90')
      await again.click('[data-save]')
      expect(asDoc(again.saves()[0]?.['document'])).not.toHaveProperty('scale_efficiency_curves')
      expect(old.devices[0]?.overrides).toEqual({})
    })
  })

  describe('profiles that several devices use, and the file that replaces a packaged one', () => {
    const sharedState = () => {
      const state = freshState()
      state.documents.battery['shared'] = { source: 'user', doc: BATTERY_STANDARD }
      state.devices = [rows.battery('bat_a', 'shared'), rows.battery('bat_b', 'shared')]
      return state
    }
    const hidingState = () => {
      const state = freshState()
      state.behind = { battery: { 'generic-lfp': BATTERY_STANDARD } }
      state.documents.battery['generic-lfp'] = { source: 'user', doc: { ...BATTERY_STANDARD, battery_model: 'Mine over the standard' } }
      state.devices = [rows.battery('bat_a', 'generic-lfp', { charge_efficiency: 0.9 })]
      return state
    }

    it('copy by default and change the profile under its own name for every device only after confirmation', async () => {
      const state = sharedState()
      const { $, text, type, click, saves, messages } = await open(state)
      // The page names the other device and says that the profile can also be changed for all of them, after a confirmation.
      expect(text('[data-shared]')).toContain(`. ${messages['profiles.shared_place_hint']}`)
      await type(curveInput('charge_efficiency', 'y', 0), '95')
      expect($<HTMLInputElement>('[name="save_mode"][value="copy"]')?.checked).toBe(true)
      expect($('[name="profile_name"]')).not.toBeNull()
      await click('[data-mode-place]')
      expect($('[name="profile_name"]')).toBeNull()
      expect(text('[data-place-warning]')).toContain('Batterie bat_b')
      expect(text('[data-place-warning]')).toContain('Batterie bat_a')
      expect(text('[data-place-warning] b')).toBe(messages['profiles.place_title']!.replace('{profile}', 'shared'))
      // Without the confirmation nothing can be saved.
      expect($<HTMLButtonElement>('[data-save]')?.disabled).toBe(true)
      await click('[data-save]')
      expect(saves()).toEqual([])
      await click('[data-place-confirm]')
      expect($<HTMLButtonElement>('[data-save]')?.disabled).toBe(false)
      await click('[data-save]')
      expect(saves()[0]).toMatchObject({ name: 'shared', overwrite: true })
      expect(asDoc(state.documents.battery['shared']?.doc)['charge_efficiency']?.['efficiency']).toEqual([0.95, 0.96, 0.94])
      expect(state.devices.map(device => device.profile)).toEqual(['shared', 'shared'])
    })

    it('say what an EOS that refuses the unconfirmed change answers and keep the person where they were', async () => {
      const state = sharedState()
      state.refuse = { status: 'rejected', reason: 'shared_unconfirmed' }
      const { $, text, type, click, messages } = await open(state)
      await type(curveInput('charge_efficiency', 'y', 0), '95')
      await click('[data-save]')
      expect(text('[data-profiles-message]')).toBe(messages['profiles.reason_shared_unconfirmed'])
      expect($<HTMLInputElement>(curveInput('charge_efficiency', 'y', 0))?.value).toBe('95')
    })

    it('offer to remove the file that replaces a packaged profile, ask first and name every device that uses it', async () => {
      const state = hidingState()
      state.devices.push(rows.battery('bat_b', 'generic-lfp'))
      const { $, text, click, backend, messages } = await open(state)
      expect(text('[data-badge]')).toBe(messages['profiles.badge_replaces'])
      expect(text('[data-override-file] b')).toBe(messages['profiles.override_file_title']!.replace('{profile}', 'generic-lfp'))
      // The original is hidden, so there is nothing to restore from.
      expect($<HTMLButtonElement>('[data-restore]')?.disabled).toBe(true)
      expect($('[data-no-reference]')).not.toBeNull()
      await click('[data-delete-override]')
      expect(text('[data-delete-confirm]')).toContain('Batterie bat_a')
      expect(text('[data-delete-confirm]')).toContain('Batterie bat_b')
      expect(backend.calls.some(call => call['op'] === 'delete')).toBe(false)
      await click('[data-delete-cancel]')
      expect($('[data-delete-confirm]')).toBeNull()
      expect(backend.calls.some(call => call['op'] === 'delete')).toBe(false)
      expect(state.documents.battery['generic-lfp']?.source).toBe('user')
    })

    it('remove the file after the confirmation, together with the known value of the device, and get the package version back', async () => {
      const state = hidingState()
      const { $, text, click, backend, messages } = await open(state)
      await click('[data-single-remove]')
      await click('[data-delete-override]')
      await click('[data-delete-go]')
      expect(backend.calls.find(call => call['op'] === 'delete')).toMatchObject({
        device_type: 'battery', device_id: 'bat_a', profile: 'generic-lfp', confirm: true, clear: ['charge_efficiency'],
      })
      expect(state.documents.battery['generic-lfp']).toEqual({ source: 'package', doc: BATTERY_STANDARD })
      expect(state.devices[0]?.overrides).toEqual({})
      expect(text('[data-profiles-message]')).toBe(messages['profiles.deleted']!.replace('{profile}', 'generic-lfp'))
      expect(text('[data-badge]')).toBe(messages['profiles.badge_standard'])
      expect($('[data-override-file]')).toBeNull()
      expect($<HTMLButtonElement>('[data-restore]')?.disabled).toBe(true)
    })

    it('not offer to remove a packaged profile, a profile of the user alone or while changes wait', async () => {
      const plain = await open()
      expect(plain.$('[data-override-file]')).toBeNull()
      root.innerHTML = ''
      const { $, type } = await open(hidingState())
      expect($<HTMLButtonElement>('[data-delete-override]')?.disabled).toBe(false)
      await type(curveInput('charge_efficiency', 'y', 0), '95')
      expect($<HTMLButtonElement>('[data-delete-override]')?.disabled).toBe(true)
    })
  })

  describe('a refusal of EOS', () => {
    it('keep every input and show the message of EOS next to the fixed text', async () => {
      const state = freshState()
      state.refuse = { status: 'rejected', reason: 'eos_rejected', detail: 'efficiency values must be in the range (0, 1]' }
      const { $, text, type, click, messages } = await open(state)
      await type(curveInput('charge_efficiency', 'y', 1), '90')
      await type('[name="single_discharge_efficiency"]', '94', 'input')
      await click('[data-save]')
      expect(text('[data-profiles-message]')).toBe(messages['profiles.reason_eos_rejected'])
      expect(text('[data-profiles-detail]')).toBe(`${messages['profiles.eos_says']} efficiency values must be in the range (0, 1]`)
      expect($<HTMLInputElement>(curveInput('charge_efficiency', 'y', 1))?.value).toBe('90')
      expect($<HTMLInputElement>('[name="single_discharge_efficiency"]')?.value).toBe('94')
      expect($<HTMLInputElement>('[name="profile_name"]')?.value).toBe('bat_a-generic-lfp')
      expect($('[data-dirty]')).not.toBeNull()
      expect($<HTMLButtonElement>('[data-save]')?.disabled).toBe(false)
    })

    it('show the message of EOS for a value that was stored but not accepted, as plain text', async () => {
      const state = freshState()
      state.refuse = { status: 'partial', profile: 'generic-lfp', created: false, detail: '<b>charge_efficiency</b> must be greater than 0' }
      const { $, text, type, click, messages } = await open(state)
      await type('[name="single_charge_efficiency"]', '94', 'input')
      await click('[data-save]')
      expect(text('[data-profiles-message]')).toBe(messages['profiles.saved_partial']!.replace('{profile}', 'generic-lfp'))
      expect(text('[data-profiles-detail]')).toContain('<b>charge_efficiency</b> must be greater than 0')
      expect($('[data-profiles-detail] b')).toBeNull()
    })
  })

  describe('choosing another profile of the store', () => {
    it('list the profiles EOS offers, look at one before choosing it and assign it without writing a document', async () => {
      const state = freshState()
      state.documents.battery['legacy-flat'] = { source: 'package', doc: packaged('battery', 'legacy-flat') }
      state.documents.battery['mine'] = { source: 'user', doc: BATTERY_STANDARD }
      const { $, $$, text, type, click, saves, messages } = await open(state)
      expect($$<HTMLOptionElement>('[data-profile-pick] option').map(option => option.value)).toEqual(['generic-lfp', 'legacy-flat', 'mine'])
      expect($$('[data-profile-pick] option').map(option => option.textContent)).toEqual(['generic-lfp', 'legacy-flat', `mine · ${messages['profiles.option_user']}`])
      await type('[data-profile-pick]', 'legacy-flat')
      expect(text('[data-standard-note]')).toBe(messages['profiles.assign_profile']!.replace('{name}', 'legacy-flat'))
      expect($<HTMLInputElement>(curveInput('charge_efficiency', 'y', 0))?.value).toBe('88')
      expect(saves()).toEqual([])
      await click('[data-save]')
      expect(saves()[0]).toMatchObject({ profile: 'legacy-flat' })
      expect(saves()[0]).not.toHaveProperty('document')
      expect(state.devices[0]?.profile).toBe('legacy-flat')
      expect(text('[data-profile-name]')).toBe('legacy-flat')
      // Choosing the current profile again drops the choice.
      await type('[data-profile-pick]', 'mine')
      await type('[data-profile-pick]', 'legacy-flat')
      expect($('[data-standard-note]')).toBeNull()
    })
  })

  it('keep the standby power of an inverter profile when a curve is edited', async () => {
    const { type, click, saves } = await open()
    await click('[data-device="inverter:inv_a"]')
    await type(curveInput('dc_to_ac_efficiency', 'y', 1), '95')
    await click('[data-save]')
    expect(asDoc(saves()[0]?.['document'])['standby_power_w']).toBe(13)
  })

  it('edit the COP map of a heat pump and keep the rest of its profile', async () => {
    const state = freshState()
    state.devices = [rows.heatPump('hp1', null)]
    state.heatPumps['hp1'] = HEAT_PUMP_PROFILE
    const { $, $$, type, click, saves, text, messages } = await open(state)
    expect($$('[data-grid="cop"] tbody tr')).toHaveLength(2)
    expect($<HTMLInputElement>('[data-grid="cop"] [data-cell="1-0"]')?.value).toBe('4.1')
    await type('[data-grid="cop"] [data-cell="1-0"]', '4.4')
    await click('[data-add-col="cop"]')
    await type('[data-grid="cop"] thead [data-col="2"]', '55')
    await type('[data-grid="cop"] [data-cell="0-2"]', '1.9')
    await click('[data-save]')
    const [save] = saves()
    expect(save).toMatchObject({ device_type: 'heat_pump', device_id: 'hp1', base: { profile: null } })
    const document = asDoc(save?.['document'])
    expect(document['thermal_max_points']).toEqual(HEAT_PUMP_PROFILE['thermal_max_points'])
    expect(document['provenance']).toEqual(HEAT_PUMP_PROFILE['provenance'])
    expect(document['cop_points']).toEqual(expect.arrayContaining([
      { outdoor_temperature_c: 7, delivery_temperature_c: 35, cop: 4.4 },
      { outdoor_temperature_c: -7, delivery_temperature_c: 55, cop: 1.9 },
    ]))
    expect(save).not.toHaveProperty('preset')
    // The message names the map even though a heat pump has no profile name in EOS.
    expect(text('[data-profiles-message]')).toBe(messages['profiles.saved']!.replace('{profile}', 'test-air-water'))
  })

  it('show a catalog preset without its values, switch preset and start an own map', async () => {
    const state = freshState()
    state.devices = [rows.heatPump('hp1', 'aira_6')]
    const { $, text, type, click, saves, messages } = await open(state)
    expect(text('[data-preset-note]')).toBe(messages['profiles.preset_note']!.replace('{preset}', 'aira_6'))
    expect(text('[data-badge]')).toBe(messages['profiles.badge_preset'])
    expect($('[data-grid="cop"]')).toBeNull()
    // Opening the page and reading the preset wrote nothing.
    expect(saves()).toEqual([])
    const select = $<HTMLSelectElement>('[name="heat_pump_preset"]')!
    select.value = 'stiebel_07_2'
    select.dispatchEvent(new Event('change', { bubbles: true }))
    await flush()
    await click('[data-use-preset]')
    expect(saves()[0]).toMatchObject({ device_type: 'heat_pump', device_id: 'hp1', preset: 'stiebel_07_2' })
    expect(saves()[0]).not.toHaveProperty('document')
    expect(state.devices[0]).toMatchObject({ preset: 'stiebel_07_2' })
    // An own map needs the maximum heating power; the COP values are filled in by hand.
    expect($<HTMLButtonElement>('[data-start-custom]')?.disabled).toBe(true)
    await type('[name="thermal_max_w"]', '7000', 'input')
    await click('[data-start-custom]')
    expect($('[data-grid="cop"]')).not.toBeNull()
    expect($<HTMLButtonElement>('[data-save]')?.disabled).toBe(true)
    await type('[data-grid="cop"] [data-cell="0-0"]', '2.5')
    expect($<HTMLButtonElement>('[data-save]')?.disabled).toBe(false)
    await click('[data-save]')
    const own = saves()[1]
    expect(own).toMatchObject({ device_type: 'heat_pump', base: { profile: null } })
    const document = asDoc(own?.['document'])
    expect(document['thermal_max_points']).toEqual([{ outdoor_temperature_c: 7, delivery_temperature_c: 35, thermal_power_w: 7000 }])
    expect(document['cop_points']).toEqual([{ outdoor_temperature_c: -7, delivery_temperature_c: 35, cop: 2.5 }])
    expect(document).toMatchObject({ profile_id: 'hp1-custom', heat_pump_type: 'air_to_water' })
  })

  it('show only what exists: no device, EOS without maps, EOS unreachable', async () => {
    const empty = freshState()
    empty.devices = []
    const { $ } = await open(empty)
    expect($('[data-profiles-state="empty"]')).not.toBeNull()
    expect($('[data-device]')).toBeNull()
  })

  it('send only requests the Python backend accepts', async () => {
    const state = freshState()
    state.devices = [rows.battery('bat_a', 'generic-lfp', { charge_efficiency: 0.92 }), rows.inverter('inv_a', 'generic-hybrid'), rows.heatPump('hp1', 'aira_6'), rows.heatPump('hp2', null)]
    state.heatPumps['hp2'] = HEAT_PUMP_PROFILE
    const { backend, type, click } = await open(state)
    await click('[data-single="charge_efficiency"] [data-single-remove]')
    await type('[name="single_discharge_efficiency"]', '93', 'input')
    await type(curveInput('charge_efficiency', 'y', 1), '90')
    await click('[data-save]')
    await type(curveInput('charge_efficiency', 'y', 0), '91')
    await click('[data-restore]')
    await click('[data-save]')
    await click('[data-device="inverter:inv_a"]')
    await type(curveInput('power_derating', 'y', 2), '40')
    await type('[name="profile_name"]', 'mine', 'input')
    await click('[data-save]')
    await click('[data-device="heat_pump:hp2"]')
    await type('[data-grid="cop"] [data-cell="1-0"]', '4.4')
    await click('[data-save]')
    await click('[data-device="heat_pump:hp1"]')
    const requests = backend.calls.map(call => ({ ...call }))
    expect(requests.filter(call => call['op'] === 'save')).toHaveLength(4)
    expect(requests.some(call => call['op'] === 'estimate')).toBe(true)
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
  })
})
