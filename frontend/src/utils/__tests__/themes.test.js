import { beforeEach, describe, expect, it } from 'vitest'
import {
  CUSTOM_THEMES_KEY,
  PREVIEW_THEME_ID,
  STYLE_TAG_ID,
  applyStoredTheme,
  clearDraftThemePreview,
  contrastGrade,
  contrastRatio,
  customThemes,
  deleteCustomTheme,
  deriveCounterpartTheme,
  deriveThemeTokens,
  exportCustomThemesJson,
  getToggleTargetTheme,
  importCustomThemesJson,
  initThemes,
  parseColorToHex,
  parseImportedThemes,
  pickContrastInk,
  previewDraftTheme,
  saveCustomTheme,
  setThemePreference,
} from '../themes'

beforeEach(() => {
  localStorage.clear()
  document.documentElement.removeAttribute('data-theme')
  document.documentElement.removeAttribute('data-theme-mode')
  document.getElementById(STYLE_TAG_ID)?.remove()
  clearDraftThemePreview()
  initThemes()
})

describe('color parsing and contrast', () => {
  it('parses hex, shorthand hex, rgb(), and hsl() into lowercase #rrggbb', () => {
    expect(parseColorToHex('#005195')).toBe('#005195')
    expect(parseColorToHex('005195')).toBe('#005195')
    expect(parseColorToHex('#059')).toBe('#005599')
    expect(parseColorToHex('fff')).toBe('#ffffff')
    expect(parseColorToHex('rgb(0, 81, 149)')).toBe('#005195')
    expect(parseColorToHex('rgb(0 81 149)')).toBe('#005195')
    expect(parseColorToHex('hsl(207, 100%, 29%)')).toBe('#005194')
  })

  it('rejects invalid strings and CSS injection payloads', () => {
    expect(parseColorToHex('')).toBeNull()
    expect(parseColorToHex('#12345')).toBeNull()
    expect(parseColorToHex('rgb(999, 0, 0)')).toBeNull()
    expect(parseColorToHex('#005195; } body { display: none; }')).toBeNull()
    expect(parseColorToHex('url(javascript:alert(1))')).toBeNull()
  })

  it('computes WCAG contrast ratios and picks high-contrast foreground ink', () => {
    expect(contrastRatio('#000000', '#ffffff')).toBeCloseTo(21, 1)
    expect(contrastGrade(contrastRatio('#102a43', '#ffffff'))).toBe('AAA')
    expect(contrastGrade(contrastRatio('#777777', '#888888'))).toBe('Low')

    // Deep INL blue needs light ink; bright gold needs dark ink.
    expect(contrastRatio('#005195', pickContrastInk('#005195'))).toBeGreaterThanOrEqual(4.5)
    expect(contrastRatio('#f5b83d', pickContrastInk('#f5b83d'))).toBeGreaterThanOrEqual(4.5)
  })
})

describe('theme token derivation & counterparts', () => {
  const inlLight = {
    name: 'INL Light',
    mode: 'light',
    colors: {
      base: '#ffffff',
      text: '#102a43',
      primary: '#005195',
      secondary: '#0076ce',
      accent: '#d97706',
    },
  }

  it('derives complete light and dark DaisyUI tokens including surface steps', () => {
    const lightTokens = deriveThemeTokens(inlLight)
    expect(lightTokens['color-scheme']).toBe('light')
    expect(lightTokens['--color-base-100']).toBe('#ffffff')
    expect(lightTokens['--color-base-200']).not.toBe('#ffffff')
    expect(lightTokens['--color-base-300']).not.toBe(lightTokens['--color-base-200'])
    expect(lightTokens['--color-primary']).toBe('#005195')
    expect(contrastRatio(lightTokens['--color-primary'], lightTokens['--color-primary-content'])).toBeGreaterThanOrEqual(4.5)

    // Near-black dark surface still gets distinct base-200 and base-300 surfaces.
    const pureDark = deriveThemeTokens({
      mode: 'dark',
      colors: { base: '#000000', text: '#f1f5f9', primary: '#4da6ff', secondary: '#38bdf8', accent: '#f5b83d' },
    })
    expect(pureDark['color-scheme']).toBe('dark')
    expect(pureDark['--color-base-200']).not.toBe('#000000')
    expect(pureDark['--color-base-300']).not.toBe(pureDark['--color-base-200'])
  })

  it('generates a legible opposite-mode counterpart preserving brand hues', () => {
    const darkDraft = deriveCounterpartTheme({ ...inlLight, id: 'custom-inl-light' })
    expect(darkDraft.name).toBe('INL Dark')
    expect(darkDraft.mode).toBe('dark')
    expect(darkDraft.pairId).toBe('custom-inl-light')
    expect(contrastRatio(darkDraft.colors.text, darkDraft.colors.base)).toBeGreaterThanOrEqual(7)
    expect(contrastRatio(darkDraft.colors.primary, darkDraft.colors.base)).toBeGreaterThanOrEqual(4.5)

    const backToLight = deriveCounterpartTheme({ ...darkDraft, id: 'custom-inl-dark' })
    expect(backToLight.name).toBe('INL Light')
    expect(backToLight.mode).toBe('light')
    expect(contrastRatio(backToLight.colors.text, backToLight.colors.base)).toBeGreaterThanOrEqual(7)
  })
})

describe('custom theme persistence, stylesheet, pairing, and import/export', () => {
  it('saves, injects @media not print CSS, pairs light/dark for the header toggle, and deletes cleanly', () => {
    const light = saveCustomTheme({
      name: 'INL Light',
      mode: 'light',
      colors: {
        base: '#ffffff',
        text: '#102a43',
        primary: '#005195',
        secondary: '#0076ce',
        accent: '#d97706',
      },
    })

    expect(light.id).toBe('custom-inl-light')
    expect(document.documentElement.getAttribute('data-theme')).toBe('custom-inl-light')
    expect(document.documentElement.getAttribute('data-theme-mode')).toBe('light')

    const styleEl = document.getElementById(STYLE_TAG_ID)
    expect(styleEl).not.toBeNull()
    expect(styleEl.textContent).toContain('@media not print')
    expect(styleEl.textContent).toContain('[data-theme="custom-inl-light"]')
    expect(styleEl.textContent).toContain('--color-primary: #005195;')

    // Create paired dark version
    const dark = saveCustomTheme(deriveCounterpartTheme(light))
    expect(dark.id).toBe('custom-inl-dark')
    expect(dark.pairId).toBe(light.id)
    expect(document.documentElement.getAttribute('data-theme')).toBe('custom-inl-dark')
    expect(document.documentElement.getAttribute('data-theme-mode')).toBe('dark')

    // Header toggle switches between the paired custom themes both ways.
    expect(getToggleTargetTheme()).toEqual({ id: light.id, label: 'INL Light', mode: 'light' })
    setThemePreference(light.id)
    expect(getToggleTargetTheme()).toEqual({ id: dark.id, label: 'INL Dark', mode: 'dark' })

    // Deleting the active theme clears the partner's pairId and falls back cleanly.
    deleteCustomTheme(light.id)
    expect(customThemes.value.map((t) => t.id)).toEqual([dark.id])
    expect(customThemes.value[0].pairId).toBe('')
    expect(document.documentElement.getAttribute('data-theme')).not.toBe(light.id)
  })

  it('previews unsaved draft edits live and restores the previous theme on cancel', () => {
    setThemePreference('clio')
    expect(document.documentElement.getAttribute('data-theme')).toBe('clio')

    previewDraftTheme({
      mode: 'dark',
      colors: { base: '#0d1b2a', text: '#e0e1dd', primary: '#4ea8de', secondary: '#56cfe1', accent: '#f4a261' },
    })
    expect(document.documentElement.getAttribute('data-theme')).toBe(PREVIEW_THEME_ID)
    expect(document.documentElement.getAttribute('data-theme-mode')).toBe('dark')
    expect(document.getElementById(STYLE_TAG_ID)?.textContent).toContain('#0d1b2a')

    clearDraftThemePreview()
    expect(document.documentElement.getAttribute('data-theme')).toBe('clio')
    expect(document.documentElement.getAttribute('data-theme-mode')).toBe('light')
  })

  it('exports and re-imports a light + dark pair and links them automatically', () => {
    const light = saveCustomTheme({
      name: 'INL Light',
      mode: 'light',
      colors: { base: '#ffffff', text: '#102a43', primary: '#005195', secondary: '#0076ce', accent: '#d97706' },
    })
    const dark = saveCustomTheme(deriveCounterpartTheme(light))
    const payload = exportCustomThemesJson([light, dark])

    // Wipe storage and re-import on a fresh browser.
    localStorage.clear()
    initThemes()
    expect(customThemes.value).toHaveLength(0)

    const result = importCustomThemesJson(payload)
    expect(result.error).toBe('')
    expect(result.saved).toHaveLength(2)
    expect(customThemes.value).toHaveLength(2)
    expect(customThemes.value[0].pairId).toBe(customThemes.value[1].id)
    expect(customThemes.value[1].pairId).toBe(customThemes.value[0].id)
    expect(localStorage.getItem(CUSTOM_THEMES_KEY)).toContain('INL Light')

    // Rejects bad JSON or missing/invalid colors cleanly.
    expect(parseImportedThemes('{bad').error).toBeTruthy()
    expect(parseImportedThemes('{"name":"Bad","colors":{"base":"not-a-color"}}').error).toBeTruthy()
    applyStoredTheme()
  })
})
