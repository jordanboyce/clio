import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'

const collectionDocs = [
  { document_id: 'd1', filename: '01-equipment-policy.md', source_format: 'md' },
  { document_id: 'd2', filename: 'msiv-stroke-time.pdf', source_format: 'pdf' },
  { document_id: 'd3', filename: '03-desk-note.md', source_format: 'md' },
  { document_id: 'd4', filename: 'oe-valve-lessons.pdf', source_format: 'pdf' },
]

const searchResults = [
  { chunk_id: 'c1', document_id: 'd2', filename: 'msiv-stroke-time.pdf', page_number: 4, text_snippet: 'MSIV stroke time limit is 5 seconds.', similarity_score: 0.92, source_format: 'pdf' },
  { chunk_id: 'c2', document_id: 'd4', filename: 'oe-valve-lessons.pdf', page_number: 2, text_snippet: 'Operating experience on slow valve closure.', similarity_score: 0.85, source_format: 'pdf' },
  { chunk_id: 'c3', document_id: 'd2', filename: 'msiv-stroke-time.pdf', page_number: 8, text_snippet: 'Surveillance test interval is quarterly.', similarity_score: 0.81, source_format: 'pdf' },
]

vi.mock('../../utils/http', () => ({
  default: {
    get: vi.fn(() => Promise.resolve({ data: { documents: collectionDocs, total_documents: collectionDocs.length } })),
    post: vi.fn(() => Promise.resolve({ data: { results: searchResults } })),
  },
}))

import SearchTab from '../SearchTab.vue'
import { useStatsStore } from '../../stores/statsStore'
import { useSearchStore } from '../../stores/searchStore'
import { useSelectionStore } from '../../stores/selectionStore'

import { useChatStore } from '../../stores/chatStore'
import { useUiStore } from '../../stores/uiStore'

describe('Visual source-highlight grid in Find', () => {
  beforeEach(() => {
    localStorage.clear()
    sessionStorage.clear()
  })

  async function runFind() {
    const pinia = createPinia()
    setActivePinia(pinia)
    useStatsStore().chunks = 20
    const w = mount(SearchTab, {
      global: { plugins: [pinia], stubs: { SearchSettings: true, SlashCommandPicker: true } },
    })
    await flushPromises()
    useSearchStore().setQuery('main steam isolation valve stroke time')
    await flushPromises()
    await w.findAll('button').find(b => b.text() === 'Search').trigger('click')
    await flushPromises()
    return w
  }

  it('lights up matched sources in place alongside unmatched collection sources', async () => {
    const w = await runFind()

    expect(w.get('[data-testid="source-highlight-summary"]').text()).toContain('2 of 4 sources matched')
    const matched = w.findAll('[data-testid="source-tile-matched"]')
    const unmatched = w.findAll('[data-testid="source-tile-unmatched"]')
    expect(matched).toHaveLength(2)
    expect(unmatched).toHaveLength(2)
    expect(matched.map(el => el.attributes('data-source-id'))).toEqual(['d2', 'd4'])
  })

  it('filters passages below when clicking a highlighted source tile and resets on second click', async () => {
    const w = await runFind()

    expect(w.text()).toContain('MSIV stroke time limit is 5 seconds.')
    expect(w.text()).toContain('Operating experience on slow valve closure.')

    await w.get('[data-source-id="d2"]').trigger('click')
    await flushPromises()
    expect(w.text()).toContain('2 of 3 matching passages')
    expect(w.text()).toContain('MSIV stroke time limit is 5 seconds.')
    expect(w.text()).not.toContain('Operating experience on slow valve closure.')

    await w.get('[data-testid="clear-source-filter"]').trigger('click')
    await flushPromises()
    expect(w.text()).toContain('3 matching passages')
    expect(w.text()).toContain('Operating experience on slow valve closure.')
  })

  it('switches to matched-only tiles and scopes selection to matched sources', async () => {
    const w = await runFind()

    await w.get('[data-testid="map-mode-matched"]').trigger('click')
    await flushPromises()
    expect(w.findAll('[data-testid="source-tile-matched"]')).toHaveLength(2)
    expect(w.findAll('[data-testid="source-tile-unmatched"]')).toHaveLength(0)

    await w.get('[data-testid="scope-to-matches"]').trigger('click')
    await flushPromises()
    expect(useSelectionStore().currentIds).toEqual(['d2', 'd4'])

    await w.get('[data-testid="scope-to-matches"]').trigger('click')
    await flushPromises()
    expect(useSelectionStore().currentIds).toEqual([])
  })

  it('shows hover passage peek and hands off matches to Ask, Compare, Graph, and Export', async () => {
    const w = await runFind()

    // Hovering a matched tile surfaces its top passage snippet inline
    await w.get('[data-source-id="d2"]').trigger('mouseenter')
    await flushPromises()
    const peek = w.get('[data-testid="tile-passage-peek"]')
    expect(peek.text()).toContain('msiv-stroke-time.pdf')
    expect(peek.text()).toContain('MSIV stroke time limit is 5 seconds.')

    // Ask about matches scopes selection, pre-fills Ask draft, and opens chat
    await w.get('[data-testid="ask-matches"]').trigger('click')
    expect(useSelectionStore().currentIds).toEqual(['d2', 'd4'])
    expect(useChatStore().getDraft('default')).toContain('main steam isolation valve stroke time')
    expect(useUiStore().viewRequest?.tab).toBe('chat')

    // Compare pre-fills a comparison prompt
    await w.get('[data-testid="compare-matches"]').trigger('click')
    expect(useChatStore().getDraft('default')).toContain('Compare these 2 matching sources')

    // See on graph sets graphHighlightFind and jumps to Library -> Map
    await w.get('[data-testid="open-graph-from-find"]').trigger('click')
    expect(useUiStore().researchView).toBe('map')
    expect(useUiStore().graphHighlightFind).toBe(true)
    expect(useUiStore().viewRequest?.tab).toBe('research')

    // Export opens portable export modal scoped to the matching sources
    await w.get('[data-testid="export-matches"]').trigger('click')
    expect(useUiStore().exportRequest).toMatchObject({ mode: 'portable', scoped: true })
  })
})
