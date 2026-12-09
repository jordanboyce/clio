import { describe, it, expect, vi, beforeEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'

vi.mock('../../utils/http', () => ({ default: { get: vi.fn(), post: vi.fn() } }))
import http from '../../utils/http'
import EmbeddingMismatchNotice from '../EmbeddingMismatchNotice.vue'
import { useBackgroundJobsStore } from '../../stores/backgroundJobsStore'
import { useStatsStore } from '../../stores/statsStore'
import { useUiStore } from '../../stores/uiStore'

const mismatch = (over = {}) => ({
  ok: false, code: 'embedding_mismatch', collection_id: 'docs',
  message: 'The loaded model ...', model: 'llama-nemotron-embed',
  model_dim: 2048, index_dim: 384, fix: 'reindex', can_reindex: true, ...over,
})

async function mountNotice() {
  const w = mount(EmbeddingMismatchNotice, { props: { collectionId: 'docs' } })
  await flushPromises()
  return w
}

describe('EmbeddingMismatchNotice', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    http.get.mockReset()
    http.post.mockReset()
  })

  it('renders nothing when the model fits the index', async () => {
    http.get.mockResolvedValueOnce({ data: { ok: true } })
    const w = await mountNotice()
    expect(w.find('[data-testid="embedding-notice"]').exists()).toBe(false)
    expect(http.get).toHaveBeenCalledWith('/api/collections/docs/embedding-health')
  })

  it('renders nothing when the probe itself fails', async () => {
    http.get.mockRejectedValueOnce(new Error('network'))
    const w = await mountNotice()
    expect(w.find('[data-testid="embedding-notice"]').exists()).toBe(false)
  })

  it('names both dimensions and the model', async () => {
    http.get.mockResolvedValueOnce({ data: mismatch() })
    const w = await mountNotice()
    const text = w.get('[data-testid="mismatch-detail"]').text()
    expect(text).toContain('384-dimensional')
    expect(text).toContain('2,048-dimensional')
    expect(text).toContain('llama-nemotron-embed')
  })

  it('asks for confirmation before re-indexing, then tracks the job', async () => {
    http.get.mockResolvedValueOnce({ data: mismatch() })
    http.post.mockResolvedValueOnce({ data: { job_id: 42 } })
    const w = await mountNotice()
    const jobs = useBackgroundJobsStore()
    const poll = vi.spyOn(jobs, 'startPolling').mockImplementation(() => {})

    await w.get('button.btn-warning').trigger('click')
    expect(http.post).not.toHaveBeenCalled()          // first click only asks
    await w.get('[data-testid="confirm-reindex"]').trigger('click')
    await flushPromises()

    expect(http.post).toHaveBeenCalledWith('/api/collections/docs/reindex')
    expect(jobs.reindexJob).toMatchObject({ id: 42, collection_id: 'docs', status: 'pending' })
    expect(poll).toHaveBeenCalled()
    expect(w.emitted('reindex-started')[0]).toEqual([42])
  })

  it('shows the server reason when re-indexing cannot start', async () => {
    http.get.mockResolvedValueOnce({ data: mismatch() })
    http.post.mockRejectedValueOnce({ status: 409, message: 'Re-indexing job 3 is already running' })
    const w = await mountNotice()
    await w.get('button.btn-warning').trigger('click')
    await w.get('[data-testid="confirm-reindex"]').trigger('click')
    await flushPromises()
    expect(w.text()).toContain('Re-indexing job 3 is already running')
    expect(w.emitted('reindex-started')).toBeUndefined()
  })

  it('does not offer re-indexing to someone who cannot run it', async () => {
    http.get.mockResolvedValueOnce({ data: mismatch({ can_reindex: false }) })
    const w = await mountNotice()
    expect(w.find('button').exists()).toBe(false)
    expect(w.text()).toContain("owner to re-index")
  })

  it('explains an unavailable model without a re-index button', async () => {
    http.get.mockResolvedValueOnce({ data: { ok: false, code: 'embedding_unavailable', fix: 'model', message: 'hub unreachable' } })
    const w = await mountNotice()
    expect(w.text()).toContain('hub unreachable')
    expect(w.text()).not.toContain('Re-index')
  })

  it('carries the fixes itself, so no second banner has to', async () => {
    useStatsStore().embedding = { status: 'missing', model: 'all-MiniLM-L6-v2', can_download: true }
    http.get.mockResolvedValueOnce({ data: { ok: false, code: 'embedding_unavailable', fix: 'model', message: 'hub unreachable' } })
    http.post.mockResolvedValueOnce({ data: { status: 'downloading', model: 'all-MiniLM-L6-v2' } })
    const w = await mountNotice()
    await w.get('[data-testid="download-search-model"]').trigger('click')
    await flushPromises()
    expect(http.post).toHaveBeenCalledWith('/api/embedding/warm')

    await w.get('[data-testid="choose-provider"]').trigger('click')
    expect(useUiStore().settingsRequest.id).toBe('providers')
  })

  it('says why when the model cannot be downloaded, and offers no download', async () => {
    useStatsStore().embedding = { status: 'missing', model: 'all-MiniLM-L6-v2', can_download: false }
    http.get.mockResolvedValueOnce({ data: { ok: false, code: 'embedding_unavailable', fix: 'model', message: 'offline' } })
    const w = await mountNotice()
    expect(w.text()).toContain('this network cannot download it')
    expect(w.find('[data-testid="download-search-model"]').exists()).toBe(false)
  })

  it('keeps an unavailable model to one quiet line, the reason folded away', async () => {
    http.get.mockResolvedValueOnce({ data: { ok: false, code: 'embedding_unavailable', fix: 'model', message: 'hub unreachable' } })
    const w = await mountNotice()
    const notice = w.get('[data-testid="embedding-notice"]')
    // Degraded, not broken: a collapsed disclosure, not an alert.
    expect(notice.element.tagName).toBe('DETAILS')
    expect(notice.attributes('open')).toBeUndefined()
    expect(notice.attributes('role')).toBeUndefined()
    expect(notice.get('summary').text()).toBe('Search is using keywords only')
  })

  it('keeps a mismatch loud, because it blocks adding sources', async () => {
    http.get.mockResolvedValueOnce({ data: mismatch() })
    const w = await mountNotice()
    const notice = w.get('[data-testid="embedding-notice"]')
    expect(notice.element.tagName).toBe('DIV')
    expect(notice.attributes('role')).toBe('alert')
  })

  it('re-checks when a re-index finishes and the warning clears', async () => {
    http.get.mockResolvedValueOnce({ data: mismatch() }).mockResolvedValueOnce({ data: { ok: true } })
    const w = await mountNotice()
    expect(w.find('[data-testid="embedding-notice"]').exists()).toBe(true)
    const jobs = useBackgroundJobsStore()
    jobs.setReindexJob({ id: 1, collection_id: 'docs', status: 'running', total_documents: 1, processed_documents: 0 })
    await flushPromises()
    jobs.setReindexJob({ id: 1, collection_id: 'docs', status: 'completed', total_documents: 1, processed_documents: 1 })
    await flushPromises()
    expect(http.get).toHaveBeenCalledTimes(2)
    expect(w.find('[data-testid="embedding-notice"]').exists()).toBe(false)
  })
})

describe('a collection whose own model is not on this server (B8)', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    http.get.mockReset()
    http.post.mockReset()
  })

  const missing = {
    ok: false, code: 'embedding_unavailable', collection_id: 'docs', message: 'not here', fix: 'copy',
    collection_model: 'all-MiniLM-L6-v2', server_model: 'BAAI/bge-small-en-v1.5', can_copy: true, can_reindex: true,
  }

  it('says so where the person is and copies it to the current model without a terminal', async () => {
    http.get.mockResolvedValue({ data: missing })
    const w = await mountNotice()
    const notice = w.get('[data-testid="model-missing-notice"]')
    expect(notice.text()).toContain('searched by keyword')
    expect(notice.text()).toContain('all-MiniLM-L6-v2')
    http.post.mockResolvedValueOnce({ data: { id: 'docs-copy', name: 'Copy of Docs', job_id: 9 } })
    await w.get('[data-testid="copy-to-current-model"]').trigger('click')
    await flushPromises()
    expect(http.post).toHaveBeenCalledWith('/api/collections/docs/clone', { embedding_model: 'BAAI/bge-small-en-v1.5' })
    expect(w.text()).toContain('Copy of Docs')
  })

  it('re-indexes in place with the server model in one request', async () => {
    http.get.mockResolvedValue({ data: missing })
    const w = await mountNotice()
    await w.findAll('button').find(b => b.text() === 'Re-index in place').trigger('click')
    http.post.mockResolvedValueOnce({ data: { job_id: 3 } })
    await w.get('[data-testid="confirm-reindex"]').trigger('click')
    await flushPromises()
    expect(http.post).toHaveBeenCalledWith('/api/collections/docs/reindex', { embedding_model: 'BAAI/bge-small-en-v1.5' })
  })

  it('names both models when the vectors came from another model of the same size', async () => {
    http.get.mockResolvedValue({ data: { ok: false, code: 'embedding_model_mismatch', stored_model: 'all-MiniLM-L6-v2', model: 'BAAI/bge-small-en-v1.5', fix: 'reindex', can_reindex: true } })
    const w = await mountNotice()
    const detail = w.get('[data-testid="model-mismatch-detail"]').text()
    expect(detail).toContain('all-MiniLM-L6-v2')
    expect(detail).toContain('BAAI/bge-small-en-v1.5')
  })
})

// The owner's B2 decision: an older collection is offered a re-index that
// rebuilds it the better way; "Not now" is remembered.
describe('the offer to re-index an older collection', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    localStorage.clear()
    http.get.mockReset()
    http.post.mockReset()
  })

  const old = { ok: true, collection_id: 'docs', recipe: 1, recipe_upgrade: true, can_reindex: true, chunks: 1200 }

  it('offers it, and starts a re-index of the collection', async () => {
    http.get.mockResolvedValue({ data: old })
    http.post.mockResolvedValueOnce({ data: { job_id: 9 } })
    const w = await mountNotice()
    expect(w.get('[data-testid="recipe-upgrade-notice"]').text()).toContain('Search can find more')
    expect(w.text()).toContain('1,200 passages')

    await w.get('[data-testid="recipe-upgrade-start"]').trigger('click')
    await flushPromises()
    expect(http.post).toHaveBeenCalledWith('/api/collections/docs/reindex')
    expect(useBackgroundJobsStore().reindexJob.id).toBe(9)
  })

  it('remembers Not now', async () => {
    http.get.mockResolvedValue({ data: old })
    const w = await mountNotice()
    await w.get('[data-testid="recipe-upgrade-later"]').trigger('click')
    expect(w.find('[data-testid="recipe-upgrade-notice"]').exists()).toBe(false)
    const again = await mountNotice()
    expect(again.find('[data-testid="recipe-upgrade-notice"]').exists()).toBe(false)
  })

  it('is not offered to someone who may not re-index', async () => {
    http.get.mockResolvedValue({ data: { ...old, can_reindex: false } })
    const w = await mountNotice()
    expect(w.find('[data-testid="recipe-upgrade-notice"]').exists()).toBe(false)
  })

  it('explains when original files are missing and offers skip-unavailable when needed', async () => {
    http.get.mockResolvedValue({
      data: { ...old, missing_files: 10, missing_with_text: 9, missing_no_text: 1 },
    })
    http.post.mockResolvedValueOnce({ data: { job_id: 14 } })
    const w = await mountNotice()

    expect(w.get('[data-testid="reindex-stored-text-note"]').text()).toContain('9 sources')
    expect(w.get('[data-testid="reindex-stored-text-note"]').text()).toContain('saved text')
    expect(w.get('[data-testid="reindex-unrecoverable-note"]').text()).toContain('1 source')

    await w.get('[data-testid="reindex-skip-unavailable"]').trigger('click')
    await flushPromises()
    expect(http.post).toHaveBeenCalledWith('/api/collections/docs/reindex', { missing_strategy: 'skip' })
  })
})
