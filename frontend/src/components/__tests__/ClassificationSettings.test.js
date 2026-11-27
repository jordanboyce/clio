import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'

vi.mock('../../utils/http', () => ({ default: { get: vi.fn(), post: vi.fn(), put: vi.fn(), patch: vi.fn(), delete: vi.fn() } }))
import http from '../../utils/http'
import ClassificationSettings from '../ClassificationSettings.vue'

// The list here starts empty and Save sends the whole list. When the
// server's markings could not be read, saving deleted every one of them, and
// with them the rule that keeps local-only data on this network.
let wrapper
beforeEach(() => { setActivePinia(createPinia()) })
afterEach(() => { wrapper?.unmount(); wrapper = null; vi.clearAllMocks() })

const save = () => wrapper.get('[data-testid="classification-save"]')

describe('classification settings that could not be read', () => {
  it('cannot be saved, and say so', async () => {
    http.get.mockRejectedValue({ message: 'The request timed out' })
    wrapper = mount(ClassificationSettings)
    await flushPromises()

    expect(save().attributes('disabled')).toBeDefined()
    expect(wrapper.text()).toContain('cannot be changed yet')
    await save().trigger('click')
    expect(http.post).not.toHaveBeenCalled()
  })

  it('can be saved once reading them again works', async () => {
    http.get.mockRejectedValueOnce({ message: 'The request timed out' })
    wrapper = mount(ClassificationSettings)
    await flushPromises()

    http.get.mockResolvedValue({ data: { data_classifications: [{ label: 'cui', name: 'CUI', local_only: true }], controlled_data_hosts: '' } })
    await wrapper.get('[data-testid="classification-retry"]').trigger('click')
    await flushPromises()

    expect(save().attributes('disabled')).toBeUndefined()
    expect(wrapper.findAll('[data-testid="classification-row"]')).toHaveLength(1)
  })
})
