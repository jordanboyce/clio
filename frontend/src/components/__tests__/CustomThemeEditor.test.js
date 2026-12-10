import { beforeEach, describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'
import CustomThemeEditor from '../CustomThemeEditor.vue'
import {
  DEFAULT_PALETTES,
  PREVIEW_THEME_ID,
  STYLE_TAG_ID,
  clearDraftThemePreview,
  initThemes,
  setThemePreference,
} from '../../utils/themes'

beforeEach(() => {
  localStorage.clear()
  document.documentElement.removeAttribute('data-theme')
  document.documentElement.removeAttribute('data-theme-mode')
  document.getElementById(STYLE_TAG_ID)?.remove()
  clearDraftThemePreview()
  initThemes()
  setThemePreference('clio')
})

describe('CustomThemeEditor', () => {
  const baseInitial = () => ({
    id: '',
    name: '',
    mode: 'light',
    pairId: '',
    colors: { ...DEFAULT_PALETTES.light },
  })

  it('accepts picker selections and typed hex/rgb values, updates live preview, and emits normalized theme on save', async () => {
    const wrapper = mount(CustomThemeEditor, {
      props: { initial: baseInitial(), isEditing: false },
    })

    // Live page preview is active while editing.
    expect(document.documentElement.getAttribute('data-theme')).toBe(PREVIEW_THEME_ID)

    await wrapper.get('[data-testid="custom-theme-name"]').setValue('INL Light')
    // Enter a hex color via text input (without leading #)
    await wrapper.get('[data-testid="color-input-primary"]').setValue('005195')
    expect(wrapper.get('[data-testid="color-picker-primary"]').element.value).toBe('#005195')

    // Enter an rgb() value via text input
    await wrapper.get('[data-testid="color-input-secondary"]').setValue('rgb(0, 118, 206)')
    expect(wrapper.get('[data-testid="color-picker-secondary"]').element.value).toBe('#0076ce')

    // Pick a color directly via the color picker input
    await wrapper.get('[data-testid="color-picker-accent"]').setValue('#d97706')
    expect(wrapper.get('[data-testid="color-input-accent"]').element.value).toBe('#d97706')

    expect(wrapper.get('[data-testid="custom-theme-contrast"]').text()).toContain('AAA')

    await wrapper.get('[data-testid="custom-theme-save"]').trigger('click')
    const emitted = wrapper.emitted('save')
    expect(emitted).toHaveLength(1)
    expect(emitted[0][0]).toMatchObject({
      name: 'INL Light',
      mode: 'light',
      colors: {
        base: DEFAULT_PALETTES.light.base,
        text: DEFAULT_PALETTES.light.text,
        primary: '#005195',
        secondary: '#0076ce',
        accent: '#d97706',
      },
    })

    wrapper.unmount()
  })

  it('swaps default light/dark surfaces when toggling appearance on a new theme', async () => {
    const wrapper = mount(CustomThemeEditor, {
      props: { initial: baseInitial(), isEditing: false },
    })

    await wrapper.get('[data-testid="custom-theme-mode-dark"]').trigger('click')
    expect(wrapper.get('[data-testid="color-input-base"]').element.value).toBe(DEFAULT_PALETTES.dark.base)
    expect(wrapper.get('[data-testid="color-input-text"]').element.value).toBe(DEFAULT_PALETTES.dark.text)
    expect(document.documentElement.getAttribute('data-theme-mode')).toBe('dark')

    wrapper.unmount()
  })

  it('blocks saving when a color input is invalid and restores the active theme on cancel', async () => {
    const wrapper = mount(CustomThemeEditor, {
      props: { initial: baseInitial(), isEditing: false },
    })

    await wrapper.get('[data-testid="color-input-primary"]').setValue('not-a-color')
    expect(wrapper.get('[data-testid="custom-theme-save"]').attributes('disabled')).toBeDefined()

    await wrapper.findAll('button').find((b) => b.text() === 'Cancel').trigger('click')
    expect(wrapper.emitted('cancel')).toHaveLength(1)
    expect(document.documentElement.getAttribute('data-theme')).toBe('clio')

    wrapper.unmount()
  })
})
