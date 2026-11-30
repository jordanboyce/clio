import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'

const http = vi.hoisted(() => ({ get: vi.fn(), delete: vi.fn() }))
vi.mock('../../utils/http', () => ({ default: http }))

import AdminFleetPanel from '../AdminFleetPanel.vue'
import { useUiStore } from '../../stores/uiStore'

let tokens
let storage

beforeEach(() => {
  setActivePinia(createPinia())
  vi.clearAllMocks()
  tokens = [
    { id: 't1', user_id: 'bob@example.com', name: 'Build agent', token_prefix: 'asy_mcp_ab12', can_write: true,
      can_overwrite_uploads: false, collection_scope: ['c1', 'c2'], allowlist: true, last_used_at: '2026-11-29T10:00:00',
      use_count: 1204, expires_at: null, expired: false, exceeds_max_lifetime: true },
    { id: 't2', user_id: null, name: 'Kiosk', token_prefix: 'asy_mcp_cd34', can_write: false,
      can_overwrite_uploads: false, collection_scope: null, allowlist: false, last_used_at: null,
      use_count: 0, expires_at: '2026-01-01T00:00:00', expired: true, exceeds_max_lifetime: false },
  ]
  storage = {
    collections: [
      { id: 'big', name: 'Handbooks', owner_id: 'alice@example.com', team: false, document_count: 1240, storage_bytes: 4831838208, storage_percent: 90 },
      { id: 'default', name: 'Default', owner_id: 'default', team: true, document_count: 3, storage_bytes: 2048, storage_percent: 0 },
    ],
    total_bytes: 4831840256,
    collection_limit_bytes: 5368709120,
    free_disk_bytes: 1073741824,
    min_free_bytes: 2147483648,
  }
  http.get.mockImplementation((url) => {
    if (url === '/api/admin/mcp-tokens') return Promise.resolve({ data: { tokens, max_days: 90 } })
    if (url === '/api/admin/storage') return Promise.resolve({ data: storage })
    return Promise.resolve({ data: {} })
  })
  http.delete.mockImplementation(() => {
    tokens = tokens.filter((t) => t.id !== 't1')
    return Promise.resolve({ data: { revoked: true } })
  })
})

describe('agent tokens for an admin', () => {
  it('lists whose each token is, what it may do and reach, and when it was used', async () => {
    const w = mount(AdminFleetPanel)
    await flushPromises()

    const rows = w.get('[aria-label="Agent tokens"]').findAll('tbody tr')
    expect(rows).toHaveLength(2)
    expect(rows[0].text()).toContain('bob@example.com')
    expect(rows[0].text()).toContain('Build agent')
    expect(rows[0].text()).toContain('Read and write')
    expect(rows[0].text()).toContain('Only 2 collections')
    expect(rows[0].text()).toContain('1,204 calls')
    expect(rows[0].text()).toContain('Over the limit')
    // A token made with the shared password has no person behind it.
    expect(rows[1].text()).toContain('Shared sign-in')
    expect(rows[1].text()).toContain('All of theirs')
    expect(rows[1].text()).toContain('Never')
    expect(rows[1].text()).toContain('Expired')
  })

  it('revokes a token only after the admin confirms', async () => {
    const w = mount(AdminFleetPanel)
    await flushPromises()
    const ui = useUiStore()

    await w.get('[aria-label="Revoke Build agent of bob@example.com"]').trigger('click')
    expect(ui.confirmRequest.title).toContain('Build agent')
    ui.settleConfirm(false)
    await flushPromises()
    expect(http.delete).not.toHaveBeenCalled()

    await w.get('[aria-label="Revoke Build agent of bob@example.com"]').trigger('click')
    ui.settleConfirm(true)
    await flushPromises()

    expect(http.delete).toHaveBeenCalledWith('/api/admin/mcp-tokens/t1')
    expect(w.get('[aria-label="Agent tokens"]').findAll('tbody tr')).toHaveLength(1)
  })

  it('says so when nobody has a token', async () => {
    tokens = []
    const w = mount(AdminFleetPanel)
    await flushPromises()

    expect(w.text()).toContain('Nobody has an agent token.')
    expect(w.find('[aria-label="Agent tokens"]').exists()).toBe(false)
  })
})

describe('storage for an admin', () => {
  it('shows each collection against its limit, and warns when the volume is nearly full', async () => {
    const w = mount(AdminFleetPanel)
    await flushPromises()

    const rows = w.get('[aria-label="Storage by collection"]').findAll('tbody tr')
    expect(rows[0].text()).toContain('Handbooks')
    expect(rows[0].text()).toContain('alice@example.com')
    expect(rows[0].text()).toContain('90%')
    expect(rows[0].get('progress').classes()).toContain('progress-warning')
    expect(rows[1].text()).toContain('Team')
    expect(w.text()).toContain('2 collections')
    expect(w.text()).toContain('below the')
  })

  it('leaves out the limit column where no limit is set', async () => {
    storage = { ...storage, collection_limit_bytes: 0, free_disk_bytes: null }
    const w = mount(AdminFleetPanel)
    await flushPromises()

    expect(w.text()).toContain('No limit per collection is set.')
    expect(w.find('progress').exists()).toBe(false)
    expect(w.text()).not.toContain('free on the data volume')
  })

  it('reports a failure to load instead of an empty table', async () => {
    http.get.mockImplementation((url) => (
      url === '/api/admin/storage'
        ? Promise.reject(new Error('Only an admin may view storage by collection.'))
        : Promise.resolve({ data: { tokens: [] } })
    ))
    const w = mount(AdminFleetPanel)
    await flushPromises()

    expect(w.get('[role="alert"]').text()).toContain('Only an admin')
  })
})
