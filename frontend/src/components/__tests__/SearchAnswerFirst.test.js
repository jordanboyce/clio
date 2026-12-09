import { describe, it, expect, vi, beforeEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'
import { reactive } from 'vue'

const passages = [
  { chunk_id: 'c1', document_id: 'doc-a', filename: 'policy.md', page_number: 1, text_snippet: 'Laptops go back to IT.',
    similarity_score: 0.8, pdf_url: '', page_url: '' },
]

// The model's answer is held until the test lets it go.
let releaseAnswer
vi.mock('../../utils/http', () => ({
  default: {
    get: vi.fn(() => Promise.resolve({ data: { documents: [] } })),
    post: vi.fn((url, body) => body.ai
      ? new Promise((resolve, reject) => { releaseAnswer = { resolve, reject } })
      : Promise.resolve({ data: { results: passages } })),
  },
}))
vi.mock('../../stores/providerStore', () => {
  const store = reactive({
    activeProviderId: 'ollama', activeModel: 'llama3.2:3b', version: 0,
    deploymentDefault: {}, loadServerProviders: async () => {},
  })
  return { useProviderStore: () => store }
})
vi.mock('../../utils/aiProviders', async (importOriginal) => ({
  ...(await importOriginal()),
  getConfiguredProviderIds: () => ['ollama'],
}))
import http from '../../utils/http'
import SearchTab from '../SearchTab.vue'
import { useStatsStore } from '../../stores/statsStore'
import { useSearchStore } from '../../stores/searchStore'

// Find with "AI answer" on: the passages are ready in under a second, the
// model's answer can take many seconds. The passages must not wait for it.
describe('Find with an AI answer', () => {
  beforeEach(() => {
    localStorage.clear()
    sessionStorage.clear()
    http.post.mockClear()
  })

  async function searchWithAnswer() {
    const pinia = createPinia()
    setActivePinia(pinia)
    useStatsStore().chunks = 10
    const w = mount(SearchTab, { global: { plugins: [pinia], stubs: { SearchSettings: true, SlashCommandPicker: true } } })
    await flushPromises()
    useSearchStore().setQuery('What happens to laptops?')
    await flushPromises()
    await w.findAll('button').find(b => b.text() === 'Search').trigger('click')
    await flushPromises()
    return w
  }

  it('shows the passages while the answer is still being written', async () => {
    const w = await searchWithAnswer()

    const bodies = http.post.mock.calls.map(([, body]) => body)
    expect(bodies.filter(b => b.ai)).toHaveLength(1)
    expect(bodies.filter(b => !b.ai)).toHaveLength(1)
    expect(w.text()).toContain('1 matching passage')
    expect(w.text()).toContain('Writing the AI answer')
    expect(w.text()).not.toContain('Ordered by')  // the model has ranked nothing yet

    releaseAnswer.resolve({ data: { results: passages, synthesis: 'They go back to IT. [Source 1]',
      ai_usage: { features_used: ['synthesis'] } } })
    await flushPromises()
    expect(w.text()).toContain('They go back to IT.')
    expect(w.text()).not.toContain('Writing the AI answer')
    // The local reranker ordered them; the server skipped the model's ranking.
    expect(w.text()).not.toContain('Ordered by')
  })

  it('says the model ordered the passages only when it did', async () => {
    const w = await searchWithAnswer()

    releaseAnswer.resolve({ data: { results: passages, synthesis: 'They go back to IT. [Source 1]',
      ai_usage: { features_used: ['reranking', 'synthesis'] } } })
    await flushPromises()
    expect(w.text()).toContain('Ordered by Ollama')
  })

  it('keeps the passages when the answer fails', async () => {
    const w = await searchWithAnswer()

    releaseAnswer.reject(new Error('model offline'))
    await flushPromises()
    expect(w.text()).toContain('1 matching passage')
    expect(w.text()).toContain('model offline')
    expect(w.find('[role="alert"]').exists()).toBe(false)
  })

  it('places the AI answer above the compact source map and surfaces server ai_error', async () => {
    const w = await searchWithAnswer()

    // While waiting for the answer, an in-place answer skeleton sits above the source map
    expect(w.find('[data-testid="find-ai-answer-pending"]').exists()).toBe(true)

    releaseAnswer.resolve({
      data: {
        results: passages,
        synthesis: 'Laptops must be returned to IT. [Source 1]',
        ai_usage: { features_used: ['synthesis'] },
      },
    })
    await flushPromises()

    const answerEl = w.get('[data-testid="find-ai-answer-section"]').element
    const mapEl = w.get('[data-testid="source-highlight-grid"]').element
    // Node.DOCUMENT_POSITION_FOLLOWING === 4 -> mapEl follows answerEl in DOM order
    expect(answerEl.compareDocumentPosition(mapEl) & 4).toBe(4)
    expect(w.get('[data-testid="source-highlight-grid"]').classes()).toContain('is-compact')
  })

  it('surfaces server ai_error clearly when synthesis cannot run', async () => {
    const w = await searchWithAnswer()
    releaseAnswer.resolve({
      data: {
        results: passages,
        synthesis: null,
        ai_error: 'This collection holds local-only data — choose a local model.',
      },
    })
    await flushPromises()
    expect(w.get('[data-testid="find-provider-warning"]').text()).toContain('local-only data')
  })
})
