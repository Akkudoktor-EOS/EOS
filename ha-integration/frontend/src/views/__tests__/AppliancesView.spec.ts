import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { backend } from '@/test/backend'
import { flush, testContext } from '@/test/host'
import { mountAppliances } from '@/test/mount'
import type { BackendRequest, PanelSnapshot } from '@/types/host'
import { RequestError } from '@/utils/bridge'

const NOW = Date.parse('2026-11-11T12:00:00Z')
const PLUG = 'switch.dishwasher'
const DISHWASHER = { name: 'Geschirrspüler', kind: 'dishwasher', energy_wh: 1200, duration_min: 180 }
let root: HTMLElement

beforeEach(() => {
  root = document.createElement('div')
  root.id = 'appliances-root'
  document.body.append(root)
})
afterEach(() => {
  root.remove()
  vi.unstubAllGlobals()
})

function open(rows: readonly unknown[], options: { planned?: number[][]; answer?: BackendRequest; status?: string } = {}) {
  const sent: Record<string, unknown>[] = []
  const toast = vi.fn()
  const request = (async (action: string, values: Record<string, unknown> = {}) => {
    expect(action).toBe('appliances')
    if (Object.keys(values).length) {
      sent.push(values)
      if (options.answer) return options.answer(action, values)
    }
    return { appliances: [], choices: { control: [{ entity: PLUG, name: 'Steckdose Küche' }], power: [] } }
  }) as BackendRequest
  const appliances = rows.length ? backend('appliances', rows, { now: NOW, planned: options.planned ?? [] }) : []
  const context = testContext({ snapshot: { zone: 'Europe/Berlin', appliances, appliances_status: options.status ?? null } as unknown as PanelSnapshot, request, now: NOW })
  mountAppliances(context, 'appliances-root', toast)
  const click = async (action: string) => {
    root.querySelector<HTMLButtonElement>(`[data-appliance-action="${action}"]`)!.click()
    await flush()
  }
  const fill = async (name: string, value: string | boolean) => {
    const field = root.querySelector<HTMLInputElement>(`[name="${name}"]`)!
    if (typeof value === 'boolean') {
      field.checked = value
      field.dispatchEvent(new Event('change'))
    } else {
      field.value = value
      field.dispatchEvent(new Event(field.tagName === 'SELECT' ? 'change' : 'input'))
    }
    await flush()
  }
  const submit = async () => {
    root.querySelector('form')!.dispatchEvent(new Event('submit'))
    await flush()
  }
  const actions = () => [...root.querySelectorAll<HTMLElement>('.appliance-card [data-appliance-action]')].map(item => item.dataset['applianceAction'])
  return { sent, toast, click, fill, submit, actions, text: (selector: string) => root.querySelector(selector)?.textContent?.trim() ?? '' }
}

describe('household appliances', () => {
  it('creates an appliance, assigns its switch and closes the form', async () => {
    const { sent, toast, click, fill, submit, text } = open([])
    expect(text('.appliance-empty')).toContain('Geschirrspüler')
    await click('add')
    const auto = root.querySelector<HTMLInputElement>('[name="auto"]')!
    expect(auto.disabled).toBe(true)
    await fill('name', 'Geschirrspüler')
    await fill('energy_wh', '1.2')
    await fill('duration_min', '3.25')
    await fill('entity', PLUG)
    expect(root.querySelector('form')?.textContent).toContain('Steckdose Küche')
    await fill('auto', true)
    await submit()
    expect(sent).toEqual([{ save: { name: 'Geschirrspüler', kind: 'dishwasher', entity: PLUG, power_entity: '', energy_wh: 1200, duration_min: 195,
      window_start: '00:00', window_end: '00:00', repeat: 'request', auto: true } }])
    expect(root.querySelector('form')).toBeNull()
    expect(toast).toHaveBeenCalledWith('Gerät gespeichert')
  })

  it('marks the rejected field, keeps the entries and focuses it', async () => {
    const { click, fill, submit } = open([], { answer: async () => { throw new RequestError('', 'invalid_settings', 'appliances', { reason: 'entity_in_use', fields: ['entity'] }) } })
    await click('add')
    await fill('entity', PLUG)
    await submit()
    const field = root.querySelector<HTMLInputElement>('[name="entity"]')!
    expect(field.value).toBe(PLUG)
    expect(field.getAttribute('aria-invalid')).toBe('true')
    expect(document.activeElement).toBe(field)
    expect(root.querySelector('form')?.textContent).toContain('wird schon von einem anderen Gerät')
  })

  it('edits only after loading the stored values', async () => {
    const { sent, click, submit } = open([{ config: { ...DISHWASHER, entity: PLUG, auto: true, window_start: '08:00', window_end: '18:00' } }])
    await click('edit')
    await submit()
    expect(sent).toEqual([{ save: { ...DISHWASHER, id: 'geschirrspuler', entity: PLUG, power_entity: '', window_start: '08:00', window_end: '18:00', repeat: 'request', auto: true } }])
  })

  it.each([
    [undefined, undefined, 'Nicht eingeplant', ['schedule', 'start', 'edit', 'remove']],
    ['schedule', undefined, 'wartet auf den nächsten EOS-Plan', ['start', 'cancel', 'edit', 'remove']],
    ['schedule', [[2, 5]], 'Geplant von 15:00 bis 18:00', ['start', 'cancel', 'edit', 'remove']],
    ['schedule', [[-0.05, 3]], 'Jetzt ist die geplante Zeit (bis 16:00)', ['start', 'cancel', 'edit', 'remove']],
    ['start', undefined, 'Läuft seit 13:00, voraussichtlich bis 16:00', ['finish']],
  ])('offers what is possible in the state after %s with the plan %j', async (action, planned, state, expected) => {
    const { text, actions } = open([{ config: DISHWASHER, action }], planned ? { planned } : {})
    expect(text('.appliance-state')).toContain(state)
    expect(actions()).toEqual(expected)
  })

  it('schedules on request and deletes only after confirmation', async () => {
    const { sent, click } = open([{ config: DISHWASHER }])
    await click('schedule')
    const answer = vi.fn(() => false)
    vi.stubGlobal('confirm', answer)
    await click('remove')
    answer.mockReturnValue(true)
    await click('remove')
    expect(sent).toEqual([{ schedule: 'geschirrspuler' }, { remove: 'geschirrspuler' }])
  })

  it('explains why EOS cannot plan and offers no changes to unreadable data', async () => {
    const { text } = open([], { status: 'unreadable' })
    expect(text('.appliance-alert')).toContain('appliances.json')
    expect(root.querySelector('[data-appliance-action="add"]')).toBeNull()
  })
})
