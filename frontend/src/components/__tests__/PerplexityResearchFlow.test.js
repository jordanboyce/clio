import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import AnswerEvidence from '../AnswerEvidence.vue'
import SourceReaderPane from '../SourceReaderPane.vue'
import ChatTab from '../ChatTab.vue'
import { useChatStore } from '../../stores/chatStore'
import { useCollectionStore } from '../../stores/collectionStore'
import { useProviderStore } from '../../stores/providerStore'
import { useStatsStore } from '../../stores/statsStore'
import { useSelectionStore } from '../../stores/selectionStore'
import { isCompareCommand, buildComparePrompt } from '../../utils/slashCommands'

const httpMocks = vi.hoisted(() => ({
  get: vi.fn(),
  post: vi.fn(),
}))

vi.mock('../../utils/http', () => ({
  default: httpMocks,
  validationMessage: (d) => String(d),
}))

vi.mock('../../utils/aiProviders.js', () => ({
  getConfiguredProviderIds: () => ['ollama', 'llamacpp'],
  buildProviderHeaders: () => ({}),
  getAPIProviderName: (id) => id,
  getProviderDisplayName: (id) => (id === 'llamacpp' ? 'Local model' : 'Ollama'),
  resolveProvider: () => 'ollama',
  fetchServerProviderIds: async () => ['ollama', 'llamacpp'],
  fetchDeploymentDefault: async () => ({ provider: 'ollama', model: 'llama3.2' }),
  getDeploymentDefault: () => ({ provider: 'ollama', model: 'llama3.2' }),
  getActiveProviderConfig: () => ({ model: 'llama3.2' }),
  onProviderChange: () => {},
  isLocalProvider: () => true,
}))

vi.mock('../../utils/warmModel', () => ({
  warmAnswerModel: () => {},
}))

const sampleSources = [
  {
    filename: 'NUREG-0800-Ch15.pdf',
    document_id: 'doc-1',
    page_number: 12,
    text_snippet: 'Peak cladding temperature shall not exceed 2200 degrees F.',
    page_url: 'https://host.local/documents/doc-1/pdf?collection_id=lab#page=12',
    preview_url: 'https://host.local/documents/doc-1/preview?collection_id=lab&page=12',
    source_format: 'pdf',
    sensitivity: 'CUI',
    figures: [
      {
        figure_number: 1,
        page_number: 12,
        caption: 'Figure 15-1: Peak cladding temperature transient',
        url: 'https://host.local/documents/doc-1/figures/1?collection_id=lab',
      },
    ],
  },
  {
    filename: 'INL-EXT-24-001.pdf',
    document_id: 'doc-2',
    page_number: 4,
    text_snippet: 'Measured steady-state cladding temperature was 1950 F.',
    page_url: 'https://host.local/documents/doc-2/pdf?collection_id=lab#page=4',
    source_format: 'pdf',
    superseded_by: { document_id: 'doc-3', filename: 'INL-EXT-25-002.pdf' },
  },
]

function sseResponse(events) {
  const payload = events.map(e => `data: ${JSON.stringify(e)}\n\n`).join('')
  const encoder = new TextEncoder()
  const bytes = encoder.encode(payload)
  let sent = false
  return {
    ok: true,
    status: 200,
    body: {
      getReader() {
        return {
          async read() {
            if (sent) return { done: true, value: undefined }
            sent = true
            return { done: false, value: bytes }
          },
        }
      },
    },
  }
}

describe('Phase 1 — Hover citation popover, cited figures rail, and SourceReaderPane', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
  })

  it('shows a citation preview popover on hover and closes on Escape', async () => {
    const wrapper = mount(AnswerEvidence, {
      props: {
        content: 'The limit is 2200 F [Source 1]. Measured was 1950 F [Source 2].',
        sources: sampleSources,
        answer: true,
      },
      attachTo: document.body,
    })

    expect(wrapper.find('[data-testid="citation-popover"]').exists()).toBe(false)
    await wrapper.get('button[data-source-number="1"]').trigger('mouseover')
    const pop = wrapper.get('[data-testid="citation-popover"]')
    expect(pop.text()).toContain('NUREG-0800-Ch15.pdf')
    expect(pop.text()).toContain('2200 degrees F')
    expect(pop.text()).toContain('CUI')

    // Hovering a superseded source shows the older-version note in the popover
    await wrapper.get('button[data-source-number="2"]').trigger('mouseover')
    expect(wrapper.get('[data-testid="citation-popover"]').text()).toContain('Older version')
    expect(wrapper.get('[data-testid="citation-popover"]').text()).toContain('INL-EXT-25-002.pdf')

    await wrapper.trigger('keydown', { key: 'Escape' })
    expect(wrapper.find('[data-testid="citation-popover"]').exists()).toBe(false)
    wrapper.unmount()
  })

  it('renders a cited figures rail directly below finished answers that have figures', () => {
    const wrapper = mount(AnswerEvidence, {
      props: {
        content: 'See transient profile [Source 1].',
        sources: sampleSources,
        answer: true,
      },
    })
    const rail = wrapper.get('[data-testid="cited-figures-rail"]')
    expect(rail.text()).toContain('Figures from cited sources')
    expect(rail.text()).toContain('Peak cladding temperature transient')
    expect(rail.get('img').attributes('src')).toBe('/documents/doc-1/figures/1?collection_id=lab')
  })

  it('emits inspect-source in readerMode while keeping keyboard focus without scrolling away', async () => {
    const scrollSpy = vi.fn()
    Element.prototype.scrollIntoView = scrollSpy
    const wrapper = mount(AnswerEvidence, {
      props: {
        content: 'Peak is 2200 F [Source 1].',
        sources: sampleSources,
        answer: true,
        readerMode: true,
      },
      attachTo: document.body,
    })
    await wrapper.get('button[data-source-number="1"]').trigger('click')
    expect(wrapper.emitted('inspect-source')).toBeTruthy()
    expect(wrapper.emitted('inspect-source')[0][0].index).toBe(0)
    expect(wrapper.get('details').element.open).toBe(true)
    expect(scrollSpy).not.toHaveBeenCalled()
    wrapper.unmount()
  })

  it('navigates between cited sources in SourceReaderPane and closes on Escape', async () => {
    const wrapper = mount(SourceReaderPane, {
      props: { open: true, sources: sampleSources, activeIndex: 0 },
    })
    expect(wrapper.get('[data-testid="source-reader-pane"]').text()).toContain('NUREG-0800-Ch15.pdf')
    expect(wrapper.get('[data-testid="source-reader-pane"]').text()).toContain('1 / 2')

    await wrapper.get('[data-testid="reader-next"]').trigger('click')
    expect(wrapper.emitted('select')[0]).toEqual([1])

    await wrapper.get('[data-testid="reader-tab-2"]').trigger('click')
    expect(wrapper.emitted('select')[1]).toEqual([1])

    window.dispatchEvent(new KeyboardEvent('keydown', { key: 'Escape' }))
    expect(wrapper.emitted('close')).toBeTruthy()
    wrapper.unmount()
  })
})

describe('Phase 2 & 3 — Focus pill, Rewrite menu, /compare, live sources, and Save as report', () => {
  let fetchMock

  beforeEach(() => {
    localStorage.clear()
    setActivePinia(createPinia())
    vi.clearAllMocks()
    window.matchMedia = vi.fn().mockImplementation((query) => ({
      matches: query.includes('min-width: 1024px'),
      media: query,
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
    }))
    Element.prototype.scrollIntoView = vi.fn()
    httpMocks.get.mockResolvedValue({ data: { enabled: false } })
    httpMocks.post.mockResolvedValue({
      data: { id: 'abc123def456', title: 'Cladding thermal limits', artifact_type: 'briefing', status: 'done' },
    })
    fetchMock = vi.fn().mockResolvedValue(
      sseResponse([
        { type: 'sources', sources: sampleSources },
        { type: 'text_delta', delta: 'The limit is 2200 F [Source 1].' },
        {
          type: 'done',
          sources: sampleSources,
          usage: { input_tokens: 100, output_tokens: 20, model: 'llama3.2' },
          depth: 'deep',
        },
      ]),
    )
    vi.stubGlobal('fetch', fetchMock)
  })

  afterEach(() => {
    vi.unstubAllGlobals()
  })

  function mountChat() {
    const pinia = createPinia()
    setActivePinia(pinia)
    const collectionStore = useCollectionStore()
    collectionStore.currentCollectionId = 'lab'
    collectionStore.collections = [{ id: 'lab', name: 'Lab Reports' }]
    const statsStore = useStatsStore()
    statsStore.loaded = true
    statsStore.documents = 5
    const providerStore = useProviderStore()
    providerStore.serverLoaded = true
    return {
      wrapper: mount(ChatTab, { global: { plugins: [pinia] } }),
      chatStore: useChatStore(),
      selectionStore: useSelectionStore(),
    }
  }

  it('sends Focus filters (source_formats + include_superseded) in the chat stream payload', async () => {
    const { wrapper } = mountChat()
    await flushPromises()

    await wrapper.get('[data-testid="focus-format-pdf"]').trigger('click')
    await wrapper.get('[data-testid="focus-include-superseded"]').setValue(true)
    expect(wrapper.get('[data-testid="active-focus-summary"]').text()).toContain('PDFs & reports')
    expect(wrapper.get('[data-testid="active-focus-summary"]').text()).toContain('including older versions')

    await wrapper.get('#chat-input').setValue('What is the peak temperature?')
    await wrapper.get('[data-testid="chat-send"]').trigger('click')
    await flushPromises()

    expect(fetchMock).toHaveBeenCalledTimes(1)
    const body = JSON.parse(fetchMock.mock.calls[0][1].body)
    expect(body.filters).toEqual({ source_formats: ['pdf'], include_superseded: true })
  })

  it('parses /compare and runs a deep comparison matrix request', async () => {
    expect(isCompareCommand('/compare thermal margins')).toBe(true)
    expect(buildComparePrompt('/compare thermal margins', 2)).toContain('2 selected sources')
    expect(buildComparePrompt('/compare thermal margins', 2)).toContain('thermal margins')

    const { wrapper } = mountChat()
    await flushPromises()

    await wrapper.get('#chat-input').setValue('/compare cladding limits, dates')
    await wrapper.get('[data-testid="chat-send"]').trigger('click')
    await flushPromises()

    const body = JSON.parse(fetchMock.mock.calls[0][1].body)
    expect(body.answer_style).toBe('compare')
    expect(body.depth).toBe('deep')
    expect(body.use_cache).toBe(false)
    expect(body.messages[0].content).toContain('cladding limits, dates')
  })

  it('rewrites the latest answer with a different format or provider', async () => {
    const { wrapper } = mountChat()
    await flushPromises()

    await wrapper.get('#chat-input').setValue('Summarize limits')
    await wrapper.get('[data-testid="chat-send"]').trigger('click')
    await flushPromises()

    await wrapper.get('[data-testid="rewrite-style-table"]').trigger('click')
    await flushPromises()

    const tableBody = JSON.parse(fetchMock.mock.calls[1][1].body)
    expect(tableBody.answer_style).toBe('table')
    expect(tableBody.use_cache).toBe(false)

    await wrapper.get('[data-testid="rewrite-provider-llamacpp"]').trigger('click')
    await flushPromises()

    const swapBody = JSON.parse(fetchMock.mock.calls[2][1].body)
    expect(swapBody.provider).toBe('llamacpp')
  })

  it('promotes an answered Ask thread directly into a saved Report via /api/artifacts/from-thread', async () => {
    const { wrapper } = mountChat()
    await flushPromises()

    expect(wrapper.find('[data-testid="promote-to-report"]').exists()).toBe(false)

    await wrapper.get('#chat-input').setValue('Cladding thermal limits')
    await wrapper.get('[data-testid="chat-send"]').trigger('click')
    await flushPromises()

    const btn = wrapper.get('[data-testid="promote-to-report"]')
    await btn.trigger('click')
    await flushPromises()

    expect(httpMocks.post).toHaveBeenCalledWith(
      '/api/artifacts/from-thread?collection_id=lab',
      expect.objectContaining({
        artifact_type: 'briefing',
        turns: expect.arrayContaining([
          expect.objectContaining({
            question: 'Cladding thermal limits',
            answer: 'The limit is 2200 F [Source 1].',
          }),
        ]),
      }),
    )
  })
})
