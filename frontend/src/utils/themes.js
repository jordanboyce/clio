// Custom & built-in theme management.
//
// Clio ships with its two archival themes (Clio Parchment, Clio Nocturne) and
// a small set of DaisyUI presets. Users and organizations (for example a lab
// wanting branded light and dark themes) can also create custom themes from
// 5 core colors: Background, Text, Primary, Secondary, and Accent.
//
// Each custom theme compiles to a complete set of DaisyUI 5 CSS custom
// properties inside a managed <style id="clio-custom-themes"> element wrapped
// in @media not print (so printed answers stay black ink on paper). Every color
// is strictly normalized to #rrggbb before touching CSS, so imported JSON can
// never inject arbitrary declarations.

import { ref } from 'vue'

export const THEME_STORAGE_KEY = 'theme'
export const CUSTOM_THEMES_KEY = 'clio_custom_themes'
export const STYLE_TAG_ID = 'clio-custom-themes'
export const PREVIEW_THEME_ID = 'custom-live-preview'

export const BUILTIN_THEMES = [
  { id: 'clio', label: 'Clio Parchment', mode: 'light' },
  { id: 'clio-dark', label: 'Clio Nocturne', mode: 'dark' },
  { id: 'light', label: 'Light', mode: 'light' },
  { id: 'dark', label: 'Dark', mode: 'dark' },
  { id: 'cupcake', label: 'Cupcake', mode: 'light' },
  { id: 'nord', label: 'Nord', mode: 'light' },
  { id: 'dracula', label: 'Dracula', mode: 'dark' },
]

const BUILTIN_BY_ID = Object.fromEntries(BUILTIN_THEMES.map((t) => [t.id, t]))

export const COLOR_SLOTS = [
  { key: 'base', label: 'Background', hint: 'Page surface' },
  { key: 'text', label: 'Text', hint: 'Body ink' },
  { key: 'primary', label: 'Primary', hint: 'Buttons & links' },
  { key: 'secondary', label: 'Secondary', hint: 'Highlights' },
  { key: 'accent', label: 'Accent', hint: 'Badges & marks' },
]

export const DEFAULT_PALETTES = {
  light: {
    base: '#faf8f4',
    text: '#1f2633',
    primary: '#2c4c7a',
    secondary: '#9c6e2f',
    accent: '#7a3f7e',
  },
  dark: {
    base: '#171c26',
    text: '#eae5dc',
    primary: '#d9a441',
    secondary: '#6ba3be',
    accent: '#c9895b',
  },
}

// Balanced semantic status tokens (hex so color-mix() and canvas graph colors
// work uniformly across all browsers and jsdom).
const SEMANTIC_TOKENS = {
  light: {
    '--color-info': '#2574a9',
    '--color-info-content': '#f7fbfe',
    '--color-success': '#237a52',
    '--color-success-content': '#f5fbf8',
    '--color-warning': '#c78a1a',
    '--color-warning-content': '#241a08',
    '--color-error': '#b9382c',
    '--color-error-content': '#fdf7f7',
  },
  dark: {
    '--color-info': '#58a6d8',
    '--color-info-content': '#111822',
    '--color-success': '#49b583',
    '--color-success-content': '#0f1c16',
    '--color-warning': '#e5b244',
    '--color-warning-content': '#211808',
    '--color-error': '#e06358',
    '--color-error-content': '#1f1010',
  },
}

const GEOMETRY_TOKENS = {
  '--radius-selector': '0.5rem',
  '--radius-field': '0.5rem',
  '--radius-box': '0.75rem',
  '--size-selector': '0.25rem',
  '--size-field': '0.25rem',
  '--border': '1px',
  '--depth': '1',
  '--noise': '0',
}

// ── Color parsing & WCAG math ────────────────────────────────────────────

function clamp(n, min, max) {
  return Math.min(max, Math.max(min, n))
}

export function rgbToHex(r, g, b) {
  const toByte = (v) => clamp(Math.round(v), 0, 255).toString(16).padStart(2, '0')
  return `#${toByte(r)}${toByte(g)}${toByte(b)}`
}

export function hexToRgb(hex) {
  const clean = String(hex || '').trim().replace(/^#/, '')
  if (!/^[0-9a-f]{6}$/i.test(clean)) return null
  const n = parseInt(clean, 16)
  return { r: (n >> 16) & 255, g: (n >> 8) & 255, b: n & 255 }
}

export function rgbToHsl(r, g, b) {
  const rn = r / 255
  const gn = g / 255
  const bn = b / 255
  const max = Math.max(rn, gn, bn)
  const min = Math.min(rn, gn, bn)
  const l = (max + min) / 2
  const d = max - min
  if (d === 0) return { h: 0, s: 0, l: l * 100 }
  const s = l > 0.5 ? d / (2 - max - min) : d / (max + min)
  let h = 0
  if (max === rn) h = ((gn - bn) / d + (gn < bn ? 6 : 0)) / 6
  else if (max === gn) h = ((bn - rn) / d + 2) / 6
  else h = ((rn - gn) / d + 4) / 6
  return { h: h * 360, s: s * 100, l: l * 100 }
}

export function hslToRgb(h, s, l) {
  const hn = (((h % 360) + 360) % 360) / 360
  const sn = clamp(s, 0, 100) / 100
  const ln = clamp(l, 0, 100) / 100
  if (sn === 0) {
    const v = Math.round(ln * 255)
    return { r: v, g: v, b: v }
  }
  const q = ln < 0.5 ? ln * (1 + sn) : ln + sn - ln * sn
  const p = 2 * ln - q
  const hue2rgb = (t) => {
    let tt = t
    if (tt < 0) tt += 1
    if (tt > 1) tt -= 1
    if (tt < 1 / 6) return p + (q - p) * 6 * tt
    if (tt < 1 / 2) return q
    if (tt < 2 / 3) return p + (q - p) * (2 / 3 - tt) * 6
    return p
  }
  return {
    r: Math.round(hue2rgb(hn + 1 / 3) * 255),
    g: Math.round(hue2rgb(hn) * 255),
    b: Math.round(hue2rgb(hn - 1 / 3) * 255),
  }
}

/**
 * Parse a user-entered color string into canonical lowercase #rrggbb hex.
 * Accepts: #rrggbb, rrggbb, #rgb, rgb, rgb(r, g, b), rgb(r g b),
 * hsl(h, s%, l%), hsl(h s% l%). Returns null when invalid.
 */
export function parseColorToHex(value) {
  if (typeof value !== 'string') return null
  const s = value.trim()
  if (!s) return null

  // Hex: #rrggbb or rrggbb
  const hex6 = s.match(/^#?([0-9a-f]{6})$/i)
  if (hex6) return `#${hex6[1].toLowerCase()}`

  // Shorthand hex: #rgb or rgb
  const hex3 = s.match(/^#?([0-9a-f]{3})$/i)
  if (hex3) {
    const [r, g, b] = hex3[1].toLowerCase().split('')
    return `#${r}${r}${g}${g}${b}${b}`
  }

  // rgb(r, g, b) or rgb(r g b) — numeric or percentage
  const rgbMatch = s.match(/^rgb\(\s*([0-9.]+%?)\s*[,\s]\s*([0-9.]+%?)\s*[,\s]\s*([0-9.]+%?)\s*\)$/i)
  if (rgbMatch) {
    const channels = rgbMatch.slice(1, 4).map((part) => {
      const n = parseFloat(part)
      if (!Number.isFinite(n)) return NaN
      if (part.endsWith('%')) return clamp((n / 100) * 255, 0, 255)
      if (n < 0 || n > 255) return NaN
      return n
    })
    if (channels.every(Number.isFinite)) {
      return rgbToHex(channels[0], channels[1], channels[2])
    }
    return null
  }

  // hsl(h, s%, l%) or hsl(h s% l%)
  const hslMatch = s.match(/^hsl\(\s*(-?[0-9.]+)(?:deg)?\s*[,\s]\s*([0-9.]+)%\s*[,\s]\s*([0-9.]+)%\s*\)$/i)
  if (hslMatch) {
    const h = parseFloat(hslMatch[1])
    const sat = parseFloat(hslMatch[2])
    const lig = parseFloat(hslMatch[3])
    if (Number.isFinite(h) && Number.isFinite(sat) && Number.isFinite(lig) && sat <= 100 && lig <= 100) {
      const { r, g, b } = hslToRgb(h, sat, lig)
      return rgbToHex(r, g, b)
    }
  }

  return null
}

export function mixHex(hexA, hexB, weightB = 0.5) {
  const a = hexToRgb(hexA)
  const b = hexToRgb(hexB)
  if (!a || !b) return hexA || '#000000'
  const w = clamp(weightB, 0, 1)
  return rgbToHex(
    a.r + (b.r - a.r) * w,
    a.g + (b.g - a.g) * w,
    a.b + (b.b - a.b) * w,
  )
}

export function relativeLuminance(hex) {
  const rgb = hexToRgb(hex)
  if (!rgb) return 0
  const lin = (v) => {
    const c = v / 255
    return c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4
  }
  return 0.2126 * lin(rgb.r) + 0.7152 * lin(rgb.g) + 0.0722 * lin(rgb.b)
}

export function contrastRatio(hexA, hexB) {
  const la = relativeLuminance(hexA)
  const lb = relativeLuminance(hexB)
  const lighter = Math.max(la, lb)
  const darker = Math.min(la, lb)
  return (lighter + 0.05) / (darker + 0.05)
}

export function contrastGrade(ratio) {
  if (ratio >= 7) return 'AAA'
  if (ratio >= 4.5) return 'AA'
  if (ratio >= 3) return 'AA Large'
  return 'Low'
}

export function pickContrastInk(bgHex, lightCandidate = '#f8fafc', darkCandidate = '#111827') {
  const lightRatio = contrastRatio(bgHex, lightCandidate)
  const darkRatio = contrastRatio(bgHex, darkCandidate)
  if (lightRatio >= darkRatio) {
    if (lightRatio >= 4.5) return lightCandidate
    return contrastRatio(bgHex, '#ffffff') > lightRatio ? '#ffffff' : lightCandidate
  }
  if (darkRatio >= 4.5) return darkCandidate
  return contrastRatio(bgHex, '#000000') > darkRatio ? '#000000' : darkCandidate
}

// ── Theme token compilation & counterpart generation ─────────────────────

export function normalizeMode(mode) {
  return mode === 'dark' ? 'dark' : 'light'
}

export function normalizeColors(colors, mode = 'light') {
  const fallback = DEFAULT_PALETTES[normalizeMode(mode)]
  const src = colors && typeof colors === 'object' ? colors : {}
  const out = {}
  for (const slot of COLOR_SLOTS) {
    out[slot.key] = parseColorToHex(src[slot.key]) || fallback[slot.key]
  }
  return out
}

/**
 * Compile a 5-color custom theme into the full set of DaisyUI 5 CSS variables.
 * Safe to pass directly into Vue `:style` for live preview cards as well as
 * serializing into a stylesheet rule.
 */
export function deriveThemeTokens(theme) {
  const mode = normalizeMode(theme?.mode)
  const colors = normalizeColors(theme?.colors, mode)
  const { base, text, primary, secondary, accent } = colors

  const baseLum = relativeLuminance(base)
  let base200
  let base300
  let neutral

  if (mode === 'dark') {
    if (baseLum < 0.015) {
      // Pure/near black: lift slightly so sidebars and borders stay visible.
      base200 = mixHex(base, text, 0.055)
      base300 = mixHex(base, text, 0.14)
    } else {
      base200 = mixHex(base, '#000000', 0.22)
      base300 = mixHex(base, text, 0.13)
    }
    neutral = mixHex(base, text, 0.12)
  } else {
    base200 = mixHex(base, text, 0.045)
    base300 = mixHex(base, text, 0.12)
    neutral = mixHex(text, base, 0.12)
  }

  const lightInk = mode === 'dark' ? text : '#f8fafc'
  const darkInk = mode === 'light' ? text : '#111827'

  return {
    'color-scheme': mode,
    '--color-base-100': base,
    '--color-base-200': base200,
    '--color-base-300': base300,
    '--color-base-content': text,
    '--color-primary': primary,
    '--color-primary-content': pickContrastInk(primary, lightInk, darkInk),
    '--color-secondary': secondary,
    '--color-secondary-content': pickContrastInk(secondary, lightInk, darkInk),
    '--color-accent': accent,
    '--color-accent-content': pickContrastInk(accent, lightInk, darkInk),
    '--color-neutral': neutral,
    '--color-neutral-content': pickContrastInk(neutral, lightInk, darkInk),
    ...SEMANTIC_TOKENS[mode],
    ...GEOMETRY_TOKENS,
  }
}

function adaptBrandColorForMode(hex, targetMode) {
  const rgb = hexToRgb(hex)
  if (!rgb) return hex
  const { h, s, l } = rgbToHsl(rgb.r, rgb.g, rgb.b)
  let nextL = l
  let nextS = s
  if (targetMode === 'dark') {
    // Lift deep brand colors so they stay legible on dark surfaces without
    // turning neon.
    if (l < 56) nextL = clamp(62 + (l / 56) * 10, 58, 72)
    else if (l > 82) nextL = 78
    if (s > 80) nextS = 78
  } else {
    // Deepen bright dark-mode accents so they hold contrast on light paper.
    if (l > 48) nextL = clamp(36 + ((100 - l) / 52) * 10, 32, 46)
    else if (l < 18) nextL = 24
  }
  const adapted = hslToRgb(h, nextS, nextL)
  return rgbToHex(adapted.r, adapted.g, adapted.b)
}

function counterpartName(name, targetMode) {
  const trimmed = String(name || 'Custom').trim() || 'Custom'
  if (targetMode === 'dark') {
    if (/\blight\b/i.test(trimmed)) return trimmed.replace(/\blight\b/i, (m) => (m[0] === 'L' ? 'Dark' : 'dark'))
    return `${trimmed} Dark`
  }
  if (/\bdark\b/i.test(trimmed)) return trimmed.replace(/\bdark\b/i, (m) => (m[0] === 'D' ? 'Light' : 'light'))
  return `${trimmed} Light`
}

/**
 * Create a ready-to-edit Light or Dark counterpart from an existing theme,
 * keeping its brand hues while adapting surfaces and contrast for the opposite mode.
 */
export function deriveCounterpartTheme(source) {
  const sourceMode = normalizeMode(source?.mode)
  const targetMode = sourceMode === 'dark' ? 'light' : 'dark'
  const srcColors = normalizeColors(source?.colors, sourceMode)

  const primaryRgb = hexToRgb(srcColors.primary)
  const brandHue = primaryRgb ? rgbToHsl(primaryRgb.r, primaryRgb.g, primaryRgb.b).h : 220

  let base
  let text
  if (targetMode === 'dark') {
    const bg = hslToRgb(brandHue, 22, 13)
    const fg = hslToRgb(brandHue, 14, 92)
    base = rgbToHex(bg.r, bg.g, bg.b)
    text = rgbToHex(fg.r, fg.g, fg.b)
  } else {
    const bg = hslToRgb(brandHue, 16, 98.5)
    const fg = hslToRgb(brandHue, 24, 18)
    base = rgbToHex(bg.r, bg.g, bg.b)
    text = rgbToHex(fg.r, fg.g, fg.b)
  }

  return {
    id: '',
    name: counterpartName(source?.name, targetMode),
    mode: targetMode,
    pairId: source?.id || '',
    colors: {
      base,
      text,
      primary: adaptBrandColorForMode(srcColors.primary, targetMode),
      secondary: adaptBrandColorForMode(srcColors.secondary, targetMode),
      accent: adaptBrandColorForMode(srcColors.accent, targetMode),
    },
  }
}

// ── Storage, sanitization & reactive catalog ─────────────────────────────

function sanitizeThemeId(raw, existingIds = new Set()) {
  const baseSlug = String(raw || 'theme')
    .toLowerCase()
    .replace(/^custom-/, '')
    .replace(/[^a-z0-9]+/g, '-')
    .replace(/^-+|-+$/g, '')
    .slice(0, 36) || 'theme'
  let candidate = `custom-${baseSlug}`
  let n = 2
  while (existingIds.has(candidate) || candidate === PREVIEW_THEME_ID) {
    candidate = `custom-${baseSlug}-${n++}`
  }
  return candidate
}

function sanitizeStoredTheme(raw) {
  if (!raw || typeof raw !== 'object') return null
  const id = typeof raw.id === 'string' && /^custom-[a-z0-9-]+$/.test(raw.id) && raw.id !== PREVIEW_THEME_ID
    ? raw.id
    : null
  if (!id) return null
  const mode = normalizeMode(raw.mode)
  const name = String(raw.name || 'Custom theme').trim().slice(0, 48) || 'Custom theme'
  const pairId = typeof raw.pairId === 'string' && /^custom-[a-z0-9-]+$/.test(raw.pairId) && raw.pairId !== id
    ? raw.pairId
    : ''
  return {
    id,
    name,
    mode,
    pairId,
    colors: normalizeColors(raw.colors, mode),
  }
}

export function loadCustomThemes() {
  try {
    const raw = localStorage.getItem(CUSTOM_THEMES_KEY)
    if (!raw) return []
    const parsed = JSON.parse(raw)
    if (!Array.isArray(parsed)) return []
    const seen = new Set()
    const valid = []
    for (const item of parsed) {
      const clean = sanitizeStoredTheme(item)
      if (clean && !seen.has(clean.id)) {
        seen.add(clean.id)
        valid.push(clean)
      }
    }
    return valid
  } catch {
    return []
  }
}

export const customThemes = ref(loadCustomThemes())
export const activeThemeId = ref('clio')
export const activeThemeMode = ref('light')

let activeDraftPreview = null

function persistCustomThemes(list) {
  customThemes.value = list
  try {
    if (list.length) localStorage.setItem(CUSTOM_THEMES_KEY, JSON.stringify(list))
    else localStorage.removeItem(CUSTOM_THEMES_KEY)
  } catch { /* storage blocked: themes remain active in memory */ }
}

export function refreshCustomThemesFromStorage() {
  customThemes.value = loadCustomThemes()
  syncCustomThemeStyles(activeDraftPreview)
}

export function getCustomTheme(id) {
  return customThemes.value.find((t) => t.id === id) || null
}

// ── Stylesheet injection ─────────────────────────────────────────────────

function serializeThemeRule(themeId, theme) {
  const tokens = deriveThemeTokens(theme)
  const decls = Object.entries(tokens)
    .map(([k, v]) => `  ${k}: ${v};`)
    .join('\n')
  return `[data-theme="${themeId}"] {\n${decls}\n  background-color: var(--color-base-100);\n  color: var(--color-base-content);\n}`
}

export function syncCustomThemeStyles(draftPreview = null) {
  if (typeof document === 'undefined') return
  const rules = customThemes.value.map((t) => serializeThemeRule(t.id, t))
  if (draftPreview) {
    rules.push(serializeThemeRule(PREVIEW_THEME_ID, draftPreview))
  }
  let el = document.getElementById(STYLE_TAG_ID)
  if (!rules.length) {
    el?.remove()
    return
  }
  if (!el) {
    el = document.createElement('style')
    el.id = STYLE_TAG_ID
    document.head.appendChild(el)
  }
  // Wrap in @media not print so style.css's @media print paper overrides win.
  el.textContent = `@media not print {\n${rules.join('\n')}\n}`
}

// ── Active theme resolution & switching ──────────────────────────────────

export function systemThemeId() {
  if (typeof window !== 'undefined' && typeof window.matchMedia === 'function') {
    return window.matchMedia('(prefers-color-scheme: dark)').matches ? 'clio-dark' : 'clio'
  }
  return 'clio'
}

export function getThemeInfo(id) {
  if (!id || id === 'system') {
    const resolved = systemThemeId()
    return BUILTIN_BY_ID[resolved] || BUILTIN_BY_ID.clio
  }
  if (BUILTIN_BY_ID[id]) return BUILTIN_BY_ID[id]
  const custom = getCustomTheme(id)
  if (custom) return { id: custom.id, label: custom.name, mode: custom.mode, custom: true, pairId: custom.pairId }
  const fallback = systemThemeId()
  return BUILTIN_BY_ID[fallback] || BUILTIN_BY_ID.clio
}

export function getStoredThemePreference() {
  try {
    const saved = localStorage.getItem(THEME_STORAGE_KEY)
    if (!saved) return 'system'
    if (BUILTIN_BY_ID[saved] || getCustomTheme(saved)) return saved
    return 'system'
  } catch {
    return 'system'
  }
}

export function applyStoredTheme() {
  syncCustomThemeStyles(activeDraftPreview)
  if (activeDraftPreview) {
    const mode = normalizeMode(activeDraftPreview.mode)
    activeThemeId.value = PREVIEW_THEME_ID
    activeThemeMode.value = mode
    if (typeof document !== 'undefined') {
      document.documentElement.setAttribute('data-theme', PREVIEW_THEME_ID)
      document.documentElement.setAttribute('data-theme-mode', mode)
    }
    return { id: PREVIEW_THEME_ID, mode }
  }
  const pref = getStoredThemePreference()
  const info = getThemeInfo(pref)
  activeThemeId.value = info.id
  activeThemeMode.value = info.mode
  if (typeof document !== 'undefined') {
    document.documentElement.setAttribute('data-theme', info.id)
    document.documentElement.setAttribute('data-theme-mode', info.mode)
  }
  return info
}

export function setThemePreference(id) {
  activeDraftPreview = null
  try {
    if (!id || id === 'system') localStorage.removeItem(THEME_STORAGE_KEY)
    else localStorage.setItem(THEME_STORAGE_KEY, id)
  } catch { /* storage blocked */ }
  const info = applyStoredTheme()
  if (typeof window !== 'undefined') {
    window.dispatchEvent(new CustomEvent('theme-changed'))
  }
  return info
}

export function previewDraftTheme(draft) {
  activeDraftPreview = draft
    ? { mode: normalizeMode(draft.mode), colors: normalizeColors(draft.colors, draft.mode) }
    : null
  applyStoredTheme()
  if (typeof window !== 'undefined') {
    window.dispatchEvent(new CustomEvent('theme-changed'))
  }
}

export function clearDraftThemePreview() {
  if (!activeDraftPreview) return
  activeDraftPreview = null
  applyStoredTheme()
  if (typeof window !== 'undefined') {
    window.dispatchEvent(new CustomEvent('theme-changed'))
  }
}

/**
 * Find the natural light/dark toggle counterpart for the currently active theme.
 * Paired custom themes toggle between each other; built-in themes keep the
 * classic Clio Parchment <-> Clio Nocturne switch.
 */
export function getToggleTargetTheme() {
  const current = getThemeInfo(getStoredThemePreference())
  if (current.custom) {
    const currentCustom = getCustomTheme(current.id)
    if (currentCustom?.pairId) {
      const paired = getCustomTheme(currentCustom.pairId)
      if (paired) return { id: paired.id, label: paired.name, mode: paired.mode }
    }
    // Also match by shared name stem (e.g. "INL Light" <-> "INL Dark").
    const stem = (currentCustom?.name || '').replace(/\b(light|dark)\b/gi, '').trim().toLowerCase()
    if (stem) {
      const opposite = current.mode === 'dark' ? 'light' : 'dark'
      const sibling = customThemes.value.find(
        (t) => t.id !== current.id
          && t.mode === opposite
          && t.name.replace(/\b(light|dark)\b/gi, '').trim().toLowerCase() === stem,
      )
      if (sibling) return { id: sibling.id, label: sibling.name, mode: sibling.mode }
    }
  }
  return current.mode === 'dark'
    ? { id: 'clio', label: 'Clio Parchment', mode: 'light' }
    : { id: 'clio-dark', label: 'Clio Nocturne', mode: 'dark' }
}

// ── CRUD for custom themes ───────────────────────────────────────────────

export function saveCustomTheme(input, { activate = true } = {}) {
  const mode = normalizeMode(input?.mode)
  const name = String(input?.name || '').trim().slice(0, 48) || (mode === 'dark' ? 'Custom Dark' : 'Custom Light')
  const colors = normalizeColors(input?.colors, mode)
  const list = customThemes.value.map((t) => ({ ...t, colors: { ...t.colors } }))

  const existingIndex = input?.id ? list.findIndex((t) => t.id === input.id) : -1
  let saved
  if (existingIndex !== -1) {
    const existing = list[existingIndex]
    const pairId = typeof input.pairId === 'string' ? input.pairId : existing.pairId
    saved = { id: existing.id, name, mode, pairId: pairId && pairId !== existing.id ? pairId : '', colors }
    list[existingIndex] = saved
  } else {
    const existingIds = new Set(list.map((t) => t.id))
    const id = sanitizeThemeId(name, existingIds)
    const pairId = typeof input?.pairId === 'string' && list.some((t) => t.id === input.pairId)
      ? input.pairId
      : ''
    saved = { id, name, mode, pairId, colors }
    list.push(saved)
  }

  // Keep pairing symmetrical so Light <-> Dark toggles cleanly both ways.
  if (saved.pairId) {
    const partner = list.find((t) => t.id === saved.pairId)
    if (partner && partner.id !== saved.id) {
      partner.pairId = saved.id
    } else {
      saved.pairId = ''
    }
  }

  activeDraftPreview = null
  persistCustomThemes(list)
  syncCustomThemeStyles()

  if (activate) {
    setThemePreference(saved.id)
  } else {
    applyStoredTheme()
    if (typeof window !== 'undefined') window.dispatchEvent(new CustomEvent('theme-changed'))
  }
  return saved
}

export function deleteCustomTheme(id) {
  const list = customThemes.value
    .filter((t) => t.id !== id)
    .map((t) => (t.pairId === id ? { ...t, pairId: '' } : t))

  persistCustomThemes(list)
  syncCustomThemeStyles(activeDraftPreview)

  let wasActive = false
  try {
    if (localStorage.getItem(THEME_STORAGE_KEY) === id) {
      wasActive = true
      localStorage.removeItem(THEME_STORAGE_KEY)
    }
  } catch { /* ignore */ }

  applyStoredTheme()
  if (typeof window !== 'undefined') {
    window.dispatchEvent(new CustomEvent('theme-changed'))
  }
  return wasActive
}

// ── Shareable JSON import / export ───────────────────────────────────────

export function exportCustomThemesJson(themes) {
  const items = (Array.isArray(themes) ? themes : [themes])
    .filter(Boolean)
    .map((t) => ({
      name: t.name,
      mode: normalizeMode(t.mode),
      colors: normalizeColors(t.colors, t.mode),
    }))
  return JSON.stringify({ format: 'clio-theme', version: 1, themes: items }, null, 2)
}

export function parseImportedThemes(rawText) {
  if (typeof rawText !== 'string' || !rawText.trim()) {
    return { themes: [], error: 'Paste a theme JSON snippet first.' }
  }
  let parsed
  try {
    parsed = JSON.parse(rawText)
  } catch {
    return { themes: [], error: 'That is not valid JSON.' }
  }

  let rawList
  if (Array.isArray(parsed)) rawList = parsed
  else if (parsed && Array.isArray(parsed.themes)) rawList = parsed.themes
  else if (parsed && typeof parsed === 'object' && parsed.colors) rawList = [parsed]
  else return { themes: [], error: 'Expected a theme object with a "colors" field, or a "themes" list.' }

  if (!rawList.length) {
    return { themes: [], error: 'No themes found in that JSON.' }
  }

  const out = []
  for (const item of rawList.slice(0, 10)) {
    if (!item || typeof item !== 'object' || !item.colors || typeof item.colors !== 'object') {
      return { themes: [], error: 'Each theme needs a "colors" object with background, text, primary, secondary, and accent.' }
    }
    const mode = item.mode === 'dark' ? 'dark' : 'light'
    const normalized = {}
    for (const slot of COLOR_SLOTS) {
      const hex = parseColorToHex(item.colors[slot.key])
      if (!hex) {
        return { themes: [], error: `Invalid or missing "${slot.key}" color in "${item.name || 'theme'}".` }
      }
      normalized[slot.key] = hex
    }
    const name = String(item.name || (mode === 'dark' ? 'Imported Dark' : 'Imported Light')).trim().slice(0, 48)
    out.push({ name: name || 'Imported theme', mode, colors: normalized })
  }
  return { themes: out, error: '' }
}

/**
 * Import one or more themes from a JSON string. When exactly one light and one
 * dark theme are imported together, pairs them automatically so the header
 * light/dark toggle switches between them.
 */
export function importCustomThemesJson(rawText, { activate = true } = {}) {
  const { themes, error } = parseImportedThemes(rawText)
  if (error) return { saved: [], error }

  const saved = []
  for (const t of themes) {
    saved.push(saveCustomTheme(t, { activate: false }))
  }

  // Pair a light + dark duo imported together.
  if (saved.length === 2 && saved[0].mode !== saved[1].mode) {
    saveCustomTheme({ ...saved[0], pairId: saved[1].id }, { activate: false })
  }

  if (activate && saved.length) {
    const osDark = systemThemeId() === 'clio-dark'
    const preferred = saved.find((t) => t.mode === (osDark ? 'dark' : 'light')) || saved[0]
    setThemePreference(preferred.id)
  }

  return { saved, error: '' }
}

export function initThemes() {
  refreshCustomThemesFromStorage()
  return applyStoredTheme()
}
