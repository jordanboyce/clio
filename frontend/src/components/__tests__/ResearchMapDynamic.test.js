import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'

const apiMock = vi.hoisted(() => ({
  graph: vi.fn(),
  network: vi.fn(),
  readingList: vi.fn(),
}))

const mockForceGraph = vi.hoisted(() => {
  const handlers = {}
  const makeInstance = () => {
    const forceObj = new Proxy({}, {
      get(_t, _p) {
        return vi.fn(() => forceObj)
      },
    })
    const base = {
      onNodeHover: vi.fn((fn) => { handlers.onNodeHover = fn; return proxy }),
      onNodeClick: vi.fn((fn) => { handlers.onNodeClick = fn; return proxy }),
      onNodeDragEnd: vi.fn((fn) => { handlers.onNodeDragEnd = fn; return proxy }),
      onBackgroundClick: vi.fn((fn) => { handlers.onBackgroundClick = fn; return proxy }),
      d3Force: vi.fn(() => forceObj),
      graphData: vi.fn((arg) => (arg ? proxy : { nodes: [], links: [] })),
      zoom: vi.fn((arg) => (arg !== undefined ? proxy : 1)),
      screen2GraphCoords: vi.fn(() => ({ x: 0, y: 0 })),
      graph2ScreenCoords: vi.fn(() => ({ x: 100, y: 100 })),
      _destructor: vi.fn(),
    }
    const proxy = new Proxy(base, {
      get(target, prop) {
        if (prop in target) return target[prop]
        return vi.fn(() => proxy)
      },
    })
    return proxy
  }
  const factory = vi.fn(() => makeInstance)
  factory.handlers = handlers
  return factory
})

vi.mock('force-graph', () => ({ default: mockForceGraph }))
vi.mock('../../utils/researchApi', async (importOriginal) => {
  const actual = await importOriginal()
  return { ...actual, researchApi: apiMock }
})
vi.mock('../../utils/http', () => ({ default: { get: vi.fn(), post: vi.fn() } }))

import ResearchMap from '../ResearchMap.vue'
import { useCollectionStore } from '../../stores/collectionStore'
import { useSearchStore } from '../../stores/searchStore'
import { useSelectionStore } from '../../stores/selectionStore'

const sampleGraph = {
  nodes: [
    { id: 'd1', type: 'paper', label: 'Salt Loop 2019', title: 'Salt Loop 2019', year: 2019, filename: 'salt.pdf', cited_by: 1, cites: 1 },
    { id: 'd2', type: 'paper', label: 'Core Safety 2022', title: 'Core Safety 2022', year: 2022, filename: 'safety.pdf', cited_by: 1, cites: 1 },
    { id: 'd3', type: 'paper', label: 'Inspection 2025', title: 'Inspection 2025', year: 2025, filename: 'inspect.pdf', cited_by: 0, cites: 1 },
  ],
  edges: [
    { source: 'd2', target: 'd1', kind: 'citation', says: 'cites' },
    { source: 'd3', target: 'd2', kind: 'link', says: 'references' },
  ],
  stats: { analyzed: 3, papers: 3, edges: 2 },
}

const sampleNetworks = {
  citation: {
    nodes: [
      { id: 'd1', community: 0, pagerank: 0.45, betweenness: 0.1 },
      { id: 'd2', community: 0, pagerank: 0.35, betweenness: 0.8 },
      { id: 'd3', community: 1, pagerank: 0.2, betweenness: 0.0 },
    ],
    edges: [
      { source: 'd2', target: 'd1', weight: 1 },
      { source: 'd3', target: 'd2', weight: 1 },
    ],
    communities: [
      { id: 0, label: 'Thermal & Core', size: 2 },
      { id: 1, label: 'Inspection', size: 1 },
    ],
    brokers: [{ id: 'd2', betweenness: 0.8, connects: [0, 1], sentence: 'Bridges core and inspection.' }],
    summary: { reliable: true, nodes: 3, edges: 2 },
  },
  entities: {
    nodes: [
      { id: 'e1', label: 'molten salt', community: 0, pagerank: 0.6, betweenness: 0.5, degree: 1, sources: [{ document_id: 'd1', title: 'Salt Loop 2019' }, { document_id: 'd2', title: 'Core Safety 2022' }] },
      { id: 'e2', label: 'valve seal', community: 0, pagerank: 0.4, betweenness: 0.0, degree: 1, sources: [{ document_id: 'd3', title: 'Inspection 2025' }] },
    ],
    edges: [{ source: 'e1', target: 'e2', weight: 2 }],
    communities: [{ id: 0, label: 'Hardware', size: 2 }],
    brokers: [],
    key_nodes: [],
  },
  authors: {
    nodes: [
      { id: 'a1', label: 'J. Vance', community: 0, pagerank: 0.5, degree: 1, sources: [{ document_id: 'd1', title: 'Salt Loop 2019' }] },
      { id: 'a2', label: 'M. Patel', community: 0, pagerank: 0.5, degree: 1, sources: [{ document_id: 'd2', title: 'Core Safety 2022' }] },
    ],
    edges: [{ source: 'a1', target: 'a2', weight: 1 }],
    communities: [{ id: 0, label: 'Lab team', size: 2 }],
    brokers: [],
    key_nodes: [],
  },
}

let wrapper

beforeEach(() => {
  setActivePinia(createPinia())
  vi.clearAllMocks()
  localStorage.clear()
  sessionStorage.clear()
  globalThis.ResizeObserver = class {
    observe() {}
    disconnect() {}
  }
  const collections = useCollectionStore()
  collections.currentCollectionId = 'col-1'
  apiMock.graph.mockResolvedValue(sampleGraph)
  apiMock.network.mockImplementation(async (_cid, opts) => sampleNetworks[opts?.graph || 'citation'])
  apiMock.readingList.mockResolvedValue({ questions: [], items: [] })
})

afterEach(() => {
  wrapper?.unmount()
  wrapper = null
})

async function mountMap() {
  wrapper = mount(ResearchMap, {
    props: { collectionId: 'col-1', canDownload: false },
    attachTo: document.body,
  })
  await flushPromises()
  return wrapper
}

describe('ResearchMap dynamic knowledge graph', () => {
  it('switches across Sources, Concepts, and People lenses and selects concept sources', async () => {
    const w = await mountMap()
    const switcher = w.get('[data-testid="graph-lens-switcher"]')
    expect(switcher.text()).toContain('Sources')
    expect(switcher.text()).toContain('Concepts')
    expect(switcher.text()).toContain('People')

    await w.get('[data-testid="graph-lens-concepts"]').trigger('click')
    await flushPromises()
    expect(w.get('[data-testid="graph-lens-concepts"]').attributes('aria-selected')).toBe('true')

    // Click concept node e1 via captured ForceGraph handler
    mockForceGraph.handlers.onNodeClick({ id: 'e1' })
    await flushPromises()
    expect(w.get('[data-testid="graph-quickview-title"]').text()).toBe('molten salt')
    expect(w.get('[data-testid="concept-sources"]').text()).toContain('Salt Loop 2019')

    await w.get('[data-testid="select-node-sources"]').trigger('click')
    expect(useSelectionStore().idsFor('col-1')).toEqual(['d1', 'd2'])
  })

  it('surfaces the live Find-matches overlay when searchStore has hits in this collection', async () => {
    const searchStore = useSearchStore()
    searchStore.setSearchResults({
      query: 'salt valve',
      collectionId: 'col-1',
      results: [
        { document_id: 'd1', filename: 'salt.pdf', text: 'molten salt loop', score: 0.9 },
        { document_id: 'd3', filename: 'inspect.pdf', text: 'valve inspection', score: 0.8 },
      ],
    }, { cache: false })
    const w = await mountMap()
    const pill = w.get('[data-testid="graph-find-overlay"]')
    expect(pill.text()).toContain('Find matches')
    expect(pill.text()).toContain('2')
    expect(pill.attributes('aria-pressed')).toBe('false')

    await pill.trigger('click')
    expect(pill.attributes('aria-pressed')).toBe('true')
  })

  it('opens the chronological timeline scrubber and filters the graph by year', async () => {
    const w = await mountMap()
    await w.get('[data-testid="graph-timeline-toggle"]').trigger('click')
    const bar = w.get('[data-testid="graph-timeline-bar"]')
    expect(bar.text()).toContain('2019')
    expect(bar.text()).toContain('≤ 2025')

    const slider = bar.get('input[type="range"]')
    await slider.setValue(2022)
    expect(bar.text()).toContain('≤ 2022')
  })

  it('traces the shortest path between two clicked nodes and lists each hop', async () => {
    const w = await mountMap()
    mockForceGraph.handlers.onNodeClick({ id: 'd1' })
    await flushPromises()

    await w.get('[data-testid="trace-path-btn"]').trigger('click')
    expect(w.find('[data-testid="graph-path-picking"]').exists()).toBe(true)

    mockForceGraph.handlers.onNodeClick({ id: 'd3' })
    await flushPromises()

    expect(w.get('[data-testid="graph-path-active"]').text()).toContain('2 hops')
    const panel = w.get('[data-testid="graph-path-panel"]')
    expect(panel.text()).toContain('Salt Loop 2019')
    expect(panel.text()).toContain('Core Safety 2022')
    expect(panel.text()).toContain('Inspection 2025')
  })

  it('filters by clicking a legend item and offers one-click source selection', async () => {
    const w = await mountMap()
    // Open the overview panel if collapsed in narrow jsdom container
    const showOverview = w.find('[data-testid="show-overview"]')
    if (showOverview.exists()) {
      await showOverview.trigger('click')
      await flushPromises()
    }
    const legendBtn = w.get('[data-testid="interactive-legend"] button')
    await legendBtn.trigger('click')
    const chip = w.get('[data-testid="graph-group-chip"]')
    expect(chip.exists()).toBe(true)

    await w.get('[data-testid="select-group-sources"]').trigger('click')
    expect(useSelectionStore().idsFor('col-1').length).toBeGreaterThan(0)
  })

  it('shows hover peek with Find excerpt, inline Find evidence in quickview, and searchable path target picker', async () => {
    const searchStore = useSearchStore()
    searchStore.setSearchResults({
      query: 'molten salt loop',
      collectionId: 'col-1',
      results: [
        { document_id: 'd1', filename: 'salt.pdf', page_number: 4, text_snippet: 'Primary molten salt loop operates at 650 C.', similarity_score: 0.94 },
      ],
    }, { cache: false })

    const w = await mountMap()

    // Hovering d1 shows floating peek card with its matched excerpt
    mockForceGraph.handlers.onNodeHover({ id: 'd1' })
    await flushPromises()
    const peek = w.get('[data-testid="graph-hover-peek"]')
    expect(peek.text()).toContain('Salt Loop 2019')
    expect(peek.text()).toContain('Primary molten salt loop operates at 650 C.')

    // Clicking d1 opens quickview with inline Find evidence + View in Find button
    mockForceGraph.handlers.onNodeClick({ id: 'd1' })
    await flushPromises()
    const evidence = w.get('[data-testid="graph-find-evidence"]')
    expect(evidence.text()).toContain('Matched Find')
    expect(evidence.text()).toContain('Primary molten salt loop operates at 650 C.')

    // Trace path via searchable combobox instead of hunting on the canvas
    await w.get('[data-testid="trace-path-btn"]').trigger('click')
    const input = w.get('[data-testid="graph-path-search"]')
    await input.setValue('Inspection')
    await flushPromises()
    const candBtn = w.get('[data-testid="graph-path-candidates"] button')
    expect(candBtn.text()).toContain('Inspection 2025')
    await candBtn.trigger('click')
    await flushPromises()

    expect(w.get('[data-testid="graph-path-active"]').text()).toContain('2 hops')
  })
})
