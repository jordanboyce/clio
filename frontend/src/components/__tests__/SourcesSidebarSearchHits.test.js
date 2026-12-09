import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'

vi.mock('../../utils/http', () => ({
  default: { get: vi.fn(), post: vi.fn(), put: vi.fn(), patch: vi.fn(), delete: vi.fn() },
}))

import http from '../../utils/http'
import SourcesSidebar from '../SourcesSidebar.vue'
import { useCollectionStore } from '../../stores/collectionStore'
import { useLayoutStore } from '../../stores/layoutStore'
import { useSearchStore } from '../../stores/searchStore'
import { useSelectionStore } from '../../stores/selectionStore'

const sampleDocs = [
  { document_id: 'd1', filename: 'Procedures_msiv.pdf', source_type: 'folder_sync', source_path: '/plant/Procedures/msiv.pdf', total_pages: 10, total_chunks: 12 },
  { document_id: 'd2', filename: 'Procedures_pump.pdf', source_type: 'folder_sync', source_path: '/plant/Procedures/pump.pdf', total_pages: 6, total_chunks: 8 },
  { document_id: 'd3', filename: 'OE_event-42.pdf', source_type: 'folder_sync', source_path: '/plant/OE/event-42.pdf', total_pages: 4, total_chunks: 5 },
]

function mockSidebarApi() {
  http.get.mockImplementation(async (url) => {
    if (url === '/documents') return { data: { documents: sampleDocs, total_documents: sampleDocs.length, kind_counts: { docs: sampleDocs.length } } }
    if (url === '/documents/sync-folders') return { data: { folders: [{ path: '/plant' }] } }
    if (url === '/api/expertise/packs') return { data: [] }
    if (url.endsWith('/expertise')) return { data: { packs: [] } }
    return { data: {} }
  })
}

let wrapper

beforeEach(() => {
  localStorage.clear()
  sessionStorage.clear()
  const pinia = createPinia()
  setActivePinia(pinia)
  const collections = useCollectionStore()
  collections.currentCollectionId = 'inl'
  collections.collections = [{ id: 'inl', name: 'INL Ops', permission: 'owner' }]
  mockSidebarApi()
})

afterEach(() => {
  wrapper?.unmount()
  wrapper = null
  vi.clearAllMocks()
})

describe('SourcesSidebar live search hit highlights', () => {
  it('highlights matching files and folders in tree view and selects them on click', async () => {
    useLayoutStore().sourcesView = 'tree'
    useSearchStore().setSearchResults({
      collectionId: 'inl',
      query: 'msiv stroke time',
      results: [
        { chunk_id: 'c1', document_id: 'd1', filename: 'Procedures_msiv.pdf', page_number: 2, similarity_score: 0.9 },
        { chunk_id: 'c2', document_id: 'd1', filename: 'Procedures_msiv.pdf', page_number: 5, similarity_score: 0.85 },
        { chunk_id: 'c3', document_id: 'd3', filename: 'OE_event-42.pdf', page_number: 1, similarity_score: 0.78 },
      ],
    }, { cache: false })

    wrapper = mount(SourcesSidebar, { attachTo: document.body })
    await flushPromises()
    await flushPromises()

    expect(wrapper.get('[data-testid="sidebar-search-hits"]').text()).toContain('2 sources matched in Find')
    expect(wrapper.findAll('[data-search-hit="true"]')).toHaveLength(2)
    // Folder "OE" sorts before "Procedures": event-42.pdf (1 hit), msiv.pdf (2 hits).
    expect(wrapper.findAll('[data-testid="tree-hit-badge"]').map(el => el.text())).toEqual(['1', '2'])
    // Root folder ("plant": 2) plus "OE" (1) and "Procedures" (1) show matching source counts.
    expect(wrapper.findAll('[data-testid="tree-folder-hit-badge"]').map(el => el.text())).toEqual(['2', '1', '1'])

    await wrapper.get('[data-testid="sidebar-select-search-hits"]').trigger('click')
    expect(useSelectionStore().currentIds).toEqual(['d1', 'd3'])
  })

  it('highlights matching rows with match badges in detailed list view', async () => {
    useLayoutStore().sourcesView = 'list'
    useSearchStore().setSearchResults({
      collectionId: 'inl',
      query: 'msiv stroke time',
      results: [
        { chunk_id: 'c1', document_id: 'd1', filename: 'Procedures_msiv.pdf', page_number: 2, similarity_score: 0.9 },
        { chunk_id: 'c2', document_id: 'd1', filename: 'Procedures_msiv.pdf', page_number: 5, similarity_score: 0.85 },
      ],
    }, { cache: false })

    wrapper = mount(SourcesSidebar, { attachTo: document.body })
    await flushPromises()
    await flushPromises()

    expect(wrapper.findAll('[data-search-hit="true"]')).toHaveLength(1)
    expect(wrapper.get('[data-testid="list-hit-badge"]').text()).toBe('2 matches')
  })
})
