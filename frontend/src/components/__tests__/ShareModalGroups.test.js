import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'

const http = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn(), put: vi.fn(), delete: vi.fn() }))
vi.mock('../../utils/http', () => ({ default: http }))

import ShareModal from '../ShareModal.vue'

let granted
let available

const open = async () => {
  const wrapper = mount(ShareModal, {
    props: { visible: false, collectionId: 'c1', collectionName: 'Research notes' },
  })
  await wrapper.setProps({ visible: true })
  await flushPromises()
  return wrapper
}

beforeEach(() => {
  setActivePinia(createPinia())
  vi.clearAllMocks()
  // jsdom has no native <dialog> modal behaviour
  HTMLDialogElement.prototype.showModal = function () { this.open = true }
  HTMLDialogElement.prototype.close = function () { this.open = false; this.dispatchEvent(new Event('close')) }
  granted = [{ group_name: 'research', permission: 'read' }]
  available = true
  http.get.mockImplementation((url) => {
    if (url.endsWith('/groups')) {
      return Promise.resolve({ data: { groups: granted, your_groups: ['research', 'staff'], available } })
    }
    return Promise.resolve({ data: { shares: [] } })
  })
  http.put.mockImplementation((url, body) => {
    granted = [...granted.filter((g) => g.group_name !== body.group), { group_name: body.group, permission: body.permission }]
    return Promise.resolve({ data: { group_name: body.group, permission: body.permission } })
  })
  http.delete.mockImplementation((url, config) => {
    granted = granted.filter((g) => g.group_name !== config.params.group)
    return Promise.resolve({ data: { success: true } })
  })
})

describe('sharing a collection with a group', () => {
  it('lists the groups it is shared with and suggests the rest of your own', async () => {
    const w = await open()

    const list = w.get('[aria-label="Groups this collection is shared with"]')
    expect(list.text()).toContain('research')
    // "research" is already shared with, so only "staff" is still on offer.
    expect(w.findAll('#share-group-suggestions option').map((o) => o.attributes('value'))).toEqual(['staff'])
  })

  it('shares with a typed group at the chosen permission', async () => {
    const w = await open()

    await w.get('#share-group-name').setValue('  Platform Team ')
    await w.get('#share-group-permission').setValue('readwrite')
    await w.get('#share-group-name').element.form.dispatchEvent(new Event('submit'))
    await flushPromises()

    expect(http.put).toHaveBeenCalledWith('/api/collections/c1/groups', { group: 'Platform Team', permission: 'readwrite' })
    expect(w.get('[aria-label="Groups this collection is shared with"]').text()).toContain('Platform Team')
    expect(w.get('#share-group-name').element.value).toBe('')
    expect(w.emitted('shared')).toBeTruthy()
  })

  it('changes what a group may do from its row', async () => {
    const w = await open()

    await w.get('[aria-label="Permission for research"]').setValue('readwrite')
    await flushPromises()

    expect(http.put).toHaveBeenCalledWith('/api/collections/c1/groups', { group: 'research', permission: 'readwrite' })
  })

  it('asks once more before it stops sharing with a group', async () => {
    const w = await open()

    await w.get('[aria-label="Stop sharing with research"]').trigger('click')
    expect(http.delete).not.toHaveBeenCalled()

    await w.get('[aria-label="Confirm: stop sharing with research"]').trigger('click')
    await flushPromises()

    expect(http.delete).toHaveBeenCalledWith('/api/collections/c1/groups', { params: { group: 'research' } })
    expect(w.find('[aria-label="Groups this collection is shared with"]').exists()).toBe(false)
  })

  it('shows the reason when the server refuses', async () => {
    http.put.mockRejectedValue(new Error('This collection is labelled restricted and cannot be shared.'))
    const w = await open()

    await w.get('#share-group-name').setValue('staff')
    await w.get('#share-group-name').element.form.dispatchEvent(new Event('submit'))
    await flushPromises()

    expect(w.get('[role="alert"]').text()).toContain('labelled restricted')
    expect(w.get('#share-group-name').element.value).toBe('staff')
  })

  it('says so, and offers no form, where the server reads no groups', async () => {
    granted = []
    available = false
    const w = await open()

    expect(w.text()).toContain('does not read groups from its sign-in')
    expect(w.find('#share-group-name').exists()).toBe(false)
  })
})
