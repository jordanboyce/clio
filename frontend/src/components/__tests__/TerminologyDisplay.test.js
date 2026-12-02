// The display-terminology switch: the same surface renders "SI" in
// superintelligence mode and keeps the original words in AI (default) mode.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'

vi.mock('../../utils/http', () => ({ default: { get: vi.fn() } }))

import http from '../../utils/http'
import AboutDialog from '../AboutDialog.vue'
import { setTerminology } from '../../utils/terminology'

beforeEach(() => {
  vi.clearAllMocks()
  http.get.mockImplementation((url) => {
    if (url === '/api/about') return Promise.resolve({ data: { version: '1.0', embedding_model: 'm', mcp_enabled: true, offline_mode: true, profile: 'secure' } })
    return Promise.resolve({ data: { ready: true, profile: 'secure', offline_mode: true, counts: { pass: 10, warn: 1, fail: 0 }, checks: [], egress: [] } })
  })
})

afterEach(() => {
  setTerminology('ai')
})

const tagline = (wrapper) => wrapper.get('#about-title + p').text()

describe('display terminology switch', () => {
  it('renders the tagline in superintelligence terms when SI is chosen', async () => {
    setTerminology('si')
    const wrapper = mount(AboutDialog, { props: { open: true } })
    await flushPromises()
    expect(tagline(wrapper)).toBe('Ask your sources. Check the evidence. Connect your SI tools.')
  })

  it('renders the original words in default AI mode', async () => {
    setTerminology('ai')
    const wrapper = mount(AboutDialog, { props: { open: true } })
    await flushPromises()
    expect(tagline(wrapper)).toBe('Ask your sources. Check the evidence. Connect your AI tools.')
  })
})
