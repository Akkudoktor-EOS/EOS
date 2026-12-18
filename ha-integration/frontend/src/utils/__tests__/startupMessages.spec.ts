import { describe, expect, it } from 'vitest'
import { createAppStore } from '@/stores/app'
import { languagePack } from '@/test/host'
import type { BridgeWindow } from '@/utils/bridge'
import { STARTUP_MESSAGES, type StartupCode } from '@/utils/startupMessages'

const ORIGIN = 'https://ha.example'

function store(href: string, navigatorLanguage: string) {
  const view: BridgeWindow & { location: { origin: string; href: string } } = {
    parent: { postMessage: () => undefined },
    location: { origin: ORIGIN, href: `${ORIGIN}/eos-energiezentrale-static/index.html${href}` },
    addEventListener: () => undefined,
  }
  return createAppStore({ view, navigatorLanguage, clientId: 'test' })
}

describe('startup messages', () => {
  it.each(['de', 'en', 'es'] as StartupCode[])('match the %s language pack', code => {
    const messages = languagePack(code).messages
    for (const [key, text] of Object.entries(STARTUP_MESSAGES[code])) expect([key, text]).toEqual([key, messages[key]])
  })

  it('start in Spanish for a Spanish HA or browser language and fall back to English otherwise', () => {
    const spanish = store('?v=build1&lang=es', 'de-DE').language.value
    expect(spanish.locale).toBe('es-ES')
    expect(spanish.messages['startup.retry']).toBe(languagePack('es').messages['startup.retry'])
    expect(store('', 'es-MX').language.value.locale).toBe('es-ES')
    expect(store('?lang=de', 'en').language.value.locale).toBe('de-DE')
    const other = store('?lang=fr', 'es-ES').language.value
    expect([other.locale, other.messages['startup.retry']]).toEqual(['en-GB', 'Retry'])
  })
})
