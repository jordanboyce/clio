import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'

const http = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn() }))
vi.mock('../../utils/http', () => ({ default: http }))

import AdminPeoplePanel from '../AdminPeoplePanel.vue'

const ALICE = 'alice@example.com'
const BOB = 'bob@example.com'
const CAROL = 'carol@example.com'

let people
let canTransfer

const person = (identity, extra = {}) => ({
  identity, first_seen_at: '2026-10-01T09:00:00', last_seen_at: '2026-11-29T10:00:00', suspended: false,
  suspended_at: null, suspended_by: null, suspended_reason: null, admin: false, groups: [], groups_seen_at: null,
  token_count: 0, token_last_used_at: null, collections: [], collection_count: 0, storage_bytes: 0, ...extra,
})

beforeEach(() => {
  setActivePinia(createPinia())
  vi.clearAllMocks()
  canTransfer = true
  people = [
    person(ALICE, {
      token_count: 2, groups: ['research', 'staff', 'writers'], collection_count: 2, storage_bytes: 5120,
      collections: [
        { id: 'c1', name: 'Handbooks', document_count: 12, storage_bytes: 4096, sensitivity: 'restricted', published: false },
        { id: 'c2', name: 'Notes', document_count: 1, storage_bytes: 1024, sensitivity: 'internal', published: true },
      ],
    }),
    person(BOB, { admin: true }),
    person(CAROL, {
      last_seen_at: null, suspended: true, suspended_at: '2026-11-01T08:00:00', suspended_by: BOB,
      suspended_reason: 'left in March', collection_count: 1, storage_bytes: 2048,
      collections: [{ id: 'c3', name: 'Old plans', document_count: 3, storage_bytes: 2048, sensitivity: 'internal', published: false }],
    }),
  ]
  http.get.mockImplementation(() => Promise.resolve({ data: { people, can_transfer: canTransfer } }))
  http.post.mockImplementation(() => Promise.resolve({ data: {} }))
})

const rowOf = (w, identity) => w.get('[aria-label="People"]').findAll('tbody tr').find((r) => r.text().includes(identity))

describe('people for an admin', () => {
  it('lists each person with what they hold', async () => {
    const w = mount(AdminPeoplePanel)
    await flushPromises()

    expect(http.get).toHaveBeenCalledWith('/api/admin/people')
    const alice = rowOf(w, ALICE)
    expect(alice.text()).toContain('2 · 5 KB')
    expect(alice.text()).toContain('research, staff…')
    expect(alice.find('[aria-label="Offboard alice@example.com"]').exists()).toBe(true)
    expect(rowOf(w, BOB).text()).toContain('Admin')
    expect(rowOf(w, BOB).text()).toContain('None')

    const carol = rowOf(w, CAROL)
    expect(carol.text()).toContain('Suspended')
    expect(carol.text()).toContain('Never')
    expect(carol.get('.badge-warning').attributes('title')).toContain('left in March')
    expect(carol.find('[aria-label="Offboard carol@example.com"]').exists()).toBe(false)
    expect(carol.find('[aria-label="Reinstate carol@example.com"]').exists()).toBe(true)
  })

  it('opens a person to show their collections, and closes again', async () => {
    const w = mount(AdminPeoplePanel)
    await flushPromises()

    const toggle = w.get('[aria-label="2 collections of alice@example.com"]')
    expect(toggle.attributes('aria-expanded')).toBe('false')
    await toggle.trigger('click')
    const list = w.get('[aria-label="Collections of alice@example.com"]')
    expect(list.text()).toContain('Handbooks')
    expect(list.text()).toContain('restricted')
    expect(list.text()).toContain('12 sources')
    expect(list.text()).toContain('1 source ·')
    expect(list.text()).toContain('Published')
    // Looking is not acting: no form until Offboard is chosen.
    expect(w.find('form').exists()).toBe(false)

    await toggle.trigger('click')
    expect(w.find('[aria-label="Collections of alice@example.com"]').exists()).toBe(false)
  })

  it('offboards someone and gives their collections to the person named', async () => {
    http.post.mockResolvedValue({ data: {
      tokens_revoked: 2, transferred_to: BOB, transferred: [{ id: 'c1' }, { id: 'c2' }], collections_left: [],
    } })
    const w = mount(AdminPeoplePanel)
    await flushPromises()

    await w.get('[aria-label="Offboard alice@example.com"]').trigger('click')
    expect(http.post).not.toHaveBeenCalled()
    const form = w.get('form')
    expect(form.text()).toContain('their 2 agent tokens will stop working')
    expect(form.text()).toContain('Leave it empty to decide later')
    // Only people who can take it are suggested: not the leaver, not the suspended.
    expect(form.findAll('datalist option').map((o) => o.attributes('value'))).toEqual([BOB])

    await form.get('input[placeholder="someone who has signed in"]').setValue(` ${BOB} `)
    await form.get('input[placeholder="for the audit trail"]').setValue('left the company')
    await form.trigger('submit')
    await flushPromises()

    expect(http.post).toHaveBeenCalledWith('/api/admin/people/alice%40example.com/offboard',
      { transfer_to: BOB, reason: 'left the company' })
    expect(w.emitted('changed')).toHaveLength(1)
    expect(http.get).toHaveBeenCalledTimes(2)
    expect(w.find('form').exists()).toBe(false)
  })

  it('offboards without a new owner when none is named', async () => {
    http.post.mockResolvedValue({ data: {
      tokens_revoked: 0, transferred_to: null, transferred: [], collections_left: [{ id: 'c1' }, { id: 'c2' }],
    } })
    const w = mount(AdminPeoplePanel)
    await flushPromises()

    await w.get('[aria-label="Offboard alice@example.com"]').trigger('click')
    await w.get('form').trigger('submit')
    await flushPromises()

    expect(http.post).toHaveBeenCalledWith('/api/admin/people/alice%40example.com/offboard',
      { transfer_to: null, reason: '' })
  })

  it('keeps the form open and says why when the new owner is refused', async () => {
    http.post.mockRejectedValue(new Error('Nobody called bbo@example.com has signed in here.'))
    const w = mount(AdminPeoplePanel)
    await flushPromises()

    await w.get('[aria-label="Offboard alice@example.com"]').trigger('click')
    await w.get('form input[placeholder="someone who has signed in"]').setValue('bbo@example.com')
    await w.get('form').trigger('submit')
    await flushPromises()

    expect(w.get('form [role="alert"]').text()).toContain('has signed in here')
    expect(w.get('form input[placeholder="someone who has signed in"]').element.value).toBe('bbo@example.com')
    expect(w.emitted('changed')).toBeUndefined()
  })

  it('gives a suspended person\'s collections to someone', async () => {
    http.post.mockResolvedValue({ data: { transferred_to: BOB, transferred: [{ id: 'c3' }] } })
    const w = mount(AdminPeoplePanel)
    await flushPromises()

    await w.get('[aria-label="Give the collections of carol@example.com to someone"]').trigger('click')
    const form = w.get('form')
    const give = form.get('button[type="submit"]')
    expect(give.text()).toBe('Give')
    expect(give.attributes('disabled')).toBeDefined()
    expect(form.text()).not.toContain('Reason')

    await form.get('input').setValue(BOB)
    await form.trigger('submit')
    await flushPromises()

    expect(http.post).toHaveBeenCalledWith('/api/admin/people/carol%40example.com/transfer', { to: BOB })
    expect(w.emitted('changed')).toHaveLength(1)
  })

  it('reinstates a suspended person', async () => {
    const w = mount(AdminPeoplePanel)
    await flushPromises()

    await w.get('[aria-label="Reinstate carol@example.com"]').trigger('click')
    await flushPromises()

    expect(http.post).toHaveBeenCalledWith('/api/admin/users/carol%40example.com/reinstate')
    expect(w.emitted('changed')).toHaveLength(1)
  })

  it('offers no new owner where collections have no owners', async () => {
    canTransfer = false
    people = [person(ALICE, { token_count: 1 }), person(CAROL, { suspended: true })]
    const w = mount(AdminPeoplePanel)
    await flushPromises()

    expect(w.text()).not.toContain('out of everyone\'s reach')
    await w.get('[aria-label="Offboard alice@example.com"]').trigger('click')
    expect(w.get('form').text()).toContain('their 1 agent token will stop working')
    expect(w.find('form input[placeholder="someone who has signed in"]').exists()).toBe(false)
    expect(w.find('[aria-label="Give the collections of carol@example.com to someone"]').exists()).toBe(false)
  })

  it('says so when nobody is listed, and reports a failure to load', async () => {
    people = []
    const empty = mount(AdminPeoplePanel)
    await flushPromises()
    expect(empty.text()).toContain('Nobody is listed yet.')
    expect(empty.find('[aria-label="People"]').exists()).toBe(false)

    http.get.mockRejectedValue(new Error('Only an admin may view the people on this deployment.'))
    const failed = mount(AdminPeoplePanel)
    await flushPromises()
    expect(failed.get('[role="alert"]').text()).toContain('Only an admin')
  })
})
