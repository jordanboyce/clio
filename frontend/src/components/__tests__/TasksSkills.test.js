import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'

const http = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn(), put: vi.fn(), delete: vi.fn() }))
vi.mock('../../utils/http', () => ({ default: http }))

import TasksSkills from '../TasksSkills.vue'
import { useCollectionStore } from '../../stores/collectionStore'

const SKILLS = [
  { id: 7, name: 'Torque control', description: 'Bolts.', created_by: 'default', created_at: '2026-12-02',
    documents: [{ document_id: 'd1', filename: '01-equipment-policy.md' }] },
]
const TASKS = [
  { id: 3, name: 'Replace pump seal', description: 'The evolution.', created_by: 'default', created_at: '2026-12-02',
    documents: [{ document_id: 'd1', filename: '01-equipment-policy.md' }],
    skills: [{ id: 7, name: 'Torque control' }] },
]
const DOCUMENTS = { documents: [
  { document_id: 'd1', filename: '01-equipment-policy.md' },
  { document_id: 'd2', filename: '02-equipment-amendment.md' },
] }

function serve(over = {}) {
  http.get.mockImplementation((url) => {
    if (url.endsWith('/tasks')) return Promise.resolve({ data: { tasks: over.tasks ?? TASKS, skills: over.skills ?? SKILLS } })
    if (url === '/documents') return Promise.resolve({ data: DOCUMENTS })
    return Promise.reject({ message: 'unexpected ' + url })
  })
}

async function mountPage() {
  const collections = useCollectionStore()
  collections.collections = [{ id: 'c1', name: 'One', permission: 'owner' }]
  collections.currentCollectionId = 'c1'
  const wrapper = mount(TasksSkills)
  await flushPromises()
  return wrapper
}

function button(wrapper, text, last = true) {
  const found = wrapper.findAll('button').filter(b => b.text().includes(text))
  expect(found.length, `a "${text}" button`).toBeGreaterThan(0)
  return last ? found.at(-1) : found[0]
}

beforeEach(() => {
  setActivePinia(createPinia())
  vi.resetAllMocks()
  serve()
  vi.spyOn(window, 'confirm').mockReturnValue(true)
})

describe('TasksSkills', () => {
  it('shows the collection\'s tasks with their resolved skills and cited sources', async () => {
    const wrapper = await mountPage()
    const card = wrapper.get('[data-testid="task-card"]')
    expect(card.text()).toContain('Replace pump seal')
    expect(card.text()).toContain('Torque control')
    expect(card.text()).toContain('01-equipment-policy.md')
    expect(wrapper.text()).toContain('1 in this collection')
  })

  it('an owner creates a skill citing the sources the picker offers', async () => {
    const wrapper = await mountPage()
    http.post.mockResolvedValue({ data: { id: 9, name: 'Rigging', description: '',
      documents: [{ document_id: 'd2', filename: '02-equipment-amendment.md' }] } })
    await button(wrapper, 'New skill').trigger('click')
    await wrapper.get('input[placeholder="Torque control"]').setValue('Rigging')
    await wrapper.get('[data-testid="source-picker"]').findAll('label')[1].find('input').setValue(true)
    await button(wrapper, 'Save').trigger('click')
    await flushPromises()
    expect(http.post).toHaveBeenCalledWith('/api/collections/c1/skills', {
      name: 'Rigging', description: '',
      documents: [{ document_id: 'd2', filename: '02-equipment-amendment.md' }],
    })
  })

  it('creating a task links the skills and cites its sources', async () => {
    const wrapper = await mountPage()
    http.post.mockResolvedValue({ data: { id: 4 } })
    await button(wrapper, 'New task').trigger('click')
    await wrapper.get('input[placeholder="Replace pump seal"]').setValue('Stage the rig')
    // The one skill this collection has.
    await wrapper.get('[aria-pressed]').trigger('click')
    await wrapper.get('[data-testid="source-picker"]').findAll('label')[0].find('input').setValue(true)
    await button(wrapper, 'Save').trigger('click')
    await flushPromises()
    expect(http.post).toHaveBeenCalledWith('/api/collections/c1/tasks', {
      name: 'Stage the rig', description: '',
      documents: [{ document_id: 'd1', filename: '01-equipment-policy.md' }],
      skills: [7],
    })
  })

  it('deleting a skill asks first and calls the API', async () => {
    const wrapper = await mountPage()
    http.delete.mockResolvedValue({ data: { deleted: 7 } })
    await wrapper.get('button[aria-label="Delete skill Torque control"]').trigger('click')
    await flushPromises()
    expect(window.confirm).toHaveBeenCalled()
    expect(http.delete).toHaveBeenCalledWith('/api/collections/c1/skills/7')
  })

  it('a reader sees the lists but no edit buttons', async () => {
    const collections = useCollectionStore()
    collections.collections = [{ id: 'c1', name: 'One', permission: 'read' }]
    collections.currentCollectionId = 'c1'
    const wrapper = mount(TasksSkills)
    await flushPromises()
    expect(wrapper.get('[data-testid="task-card"]').text()).toContain('Replace pump seal')
    expect(wrapper.find('button[aria-label="New skill"]').exists()).toBe(false)
    expect(wrapper.find('button[aria-label="Delete task Replace pump seal"]').exists()).toBe(false)
  })
})
