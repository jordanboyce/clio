import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'

vi.mock('../../utils/http', () => ({ default: { get: vi.fn(), post: vi.fn() } }))
import http from '../../utils/http'
import BackgroundJobsDrawer from '../BackgroundJobsDrawer.vue'
import { useBackgroundJobsStore } from '../../stores/backgroundJobsStore'
import { useCollectionStore } from '../../stores/collectionStore'

class FakeEventSource {
  static open = []
  constructor(url) {
    this.url = url
    this.listeners = {}
    FakeEventSource.open.push(this)
  }
  addEventListener(name, handler) { this.listeners[name] = handler }
  emit(name, data) { this.listeners[name]?.({ data: JSON.stringify({ event_type: name, ...data }) }) }
  close() { FakeEventSource.open = FakeEventSource.open.filter(s => s !== this) }
}

beforeEach(() => {
  localStorage.clear()
  setActivePinia(createPinia())
  FakeEventSource.open = []
  vi.stubGlobal('EventSource', FakeEventSource)
  http.get.mockReset()
  http.post.mockReset()
  const collections = useCollectionStore()
  collections.collections = [
    { id: 'default', name: 'Default' },
    { id: 'inl-ops', name: 'INL Reactor Ops' },
  ]
})

afterEach(() => {
  useBackgroundJobsStore().cleanup()
  vi.unstubAllGlobals()
})

describe('BackgroundJobsDrawer & store hardening', () => {
  it('shows live connection status, collection badge, 4-stage pipeline stepper, and promotes SSE slots', async () => {
    const jobs = useBackgroundJobsStore()
    jobs.addUploadJob({
      job_id: 1, collection_id: 'inl-ops', status: 'running', total_files: 10, processed_files: 4,
      progress_percent: 40, current_file: 'safety_sar.pdf', phase: 'embedding',
      phase_detail: 'Embedding 64 passages', chunks_processed: 32, chunks_total: 64, job_type: 'index',
    })
    jobs.addUploadJob({
      job_id: 2, collection_id: 'default', status: 'running', total_files: 5, processed_files: 1,
      progress_percent: 20, job_type: 'upload',
    })
    jobs.addUploadJob({
      job_id: 3, collection_id: 'default', status: 'pending', total_files: 3, processed_files: 0,
      queue_position: 1, job_type: 'index',
    })

    expect(FakeEventSource.open.map(s => s.url)).toEqual([
      '/documents/upload/1/stream',
      '/documents/upload/2/stream',
    ])

    const w = mount(BackgroundJobsDrawer, { props: { open: true } })
    expect(w.get('[data-testid="jobs-connection-status"]').text()).toContain('Live')
    expect(w.get('[data-testid="job-card-index-1"] [data-testid="job-collection-badge"]').text()).toContain('INL Reactor Ops')
    expect(w.get('[data-testid="job-card-index-1"] [data-testid="job-phase-stepper"]').text()).toContain('Embed')

    // Clicking collection badge jumps to that collection and closes drawer
    await w.get('[data-testid="job-card-index-1"] [data-testid="job-collection-badge"]').trigger('click')
    expect(w.emitted('select-collection')).toEqual([['inl-ops']])
    expect(w.emitted('close')).toBeTruthy()

    // Finishing job 1 frees an SSE slot and promotes job 3 automatically!
    http.get.mockResolvedValue({
      data: {
        job_id: 1, collection_id: 'inl-ops', status: 'completed', total_files: 10,
        processed_files: 10, progress_percent: 100, can_rerun: false,
        result_summary: { documents_processed: 10, failed_files: [] },
      },
    })
    FakeEventSource.open[0].emit('job_complete', {})
    await flushPromises()
    expect(FakeEventSource.open.map(s => s.url)).toContain('/documents/upload/3/stream')
  })

  it('surfaces Run again immediately when a running job fails with can_rerun=true', async () => {
    const jobs = useBackgroundJobsStore()
    jobs.addUploadJob({
      job_id: 12, collection_id: 'inl-ops', status: 'running', total_files: 4, processed_files: 1,
      job_type: 'index',
    })
    http.get.mockResolvedValueOnce({
      data: {
        job_id: 12, collection_id: 'inl-ops', status: 'failed', total_files: 4,
        processed_files: 1, progress_percent: 25, error: 'Stopped: stalled', can_rerun: true,
        result_summary: { documents_processed: 1, failed_files: [] },
      },
    })

    const w = mount(BackgroundJobsDrawer, { props: { open: true } })
    FakeEventSource.open[0].emit('job_error', { error: 'Stopped: stalled' })
    await flushPromises()

    const rerunBtn = w.get('[data-testid="job-card-index-12"] [data-testid="job-rerun"]')
    expect(rerunBtn.text()).toContain('Run again')

    http.post.mockResolvedValueOnce({
      data: {
        job_id: 13, rerun_of: 12, status: 'pending', collection_id: 'inl-ops',
        total_files: 3, processed_files: 0, job_type: 'index',
      },
    })
    await rerunBtn.trigger('click')
    await flushPromises()

    const fresh = jobs.allJobs.find(j => j.id === 13)
    expect(fresh).toMatchObject({ totalFiles: 3, collectionId: 'inl-ops' })
  })

  it('allows cancelling a running re-index job and dismissing a finished one', async () => {
    const jobs = useBackgroundJobsStore()
    jobs.setReindexJob({
      id: 9, collection_id: 'inl-ops', status: 'running', total_documents: 20,
      processed_documents: 5, current_file: 'spec.pdf', phase: 'embedding', phase_progress: 40,
    })

    const w = mount(BackgroundJobsDrawer, { props: { open: true } })
    const cancelBtn = w.get('[data-testid="job-card-reindex-9"] [data-testid="job-cancel"]')
    http.post.mockResolvedValueOnce({ data: { job_id: 9, status: 'cancelled', message: 'Re-index job 9 cancelled' } })

    await cancelBtn.trigger('click')
    await flushPromises()
    expect(http.post).toHaveBeenCalledWith('/api/reindex/cancel', null, { params: { job_id: 9 } })
    expect(jobs.reindexJob.status).toBe('cancelled')

    await w.get('[data-testid="job-card-reindex-9"] [data-testid="job-dismiss"]').trigger('click')
    expect(jobs.reindexJob).toBeNull()
  })

  it('filters by Active and Issues and offers one-click Retry failed on job cards', async () => {
    const jobs = useBackgroundJobsStore()
    jobs.addUploadJob({
      job_id: 21, collection_id: 'inl-ops', status: 'completed', total_files: 3, processed_files: 3,
      progress_percent: 100, job_type: 'upload',
      result_summary: {
        documents_processed: 2,
        failed_files: [{ filename: 'scan.pdf', error: 'timeout', reason: 'Timed out', retry: 'tok/scan.pdf' }],
      },
    })
    jobs.addUploadJob({
      job_id: 22, collection_id: 'default', status: 'running', total_files: 5, processed_files: 2,
      progress_percent: 40, job_type: 'index',
    })

    const w = mount(BackgroundJobsDrawer, { props: { open: true } })
    expect(w.findAll('article')).toHaveLength(2)

    await w.get('[data-testid="jobs-filter-issues"]').trigger('click')
    expect(w.findAll('article')).toHaveLength(1)
    expect(w.find('[data-testid="job-card-upload-21"]').exists()).toBe(true)

    http.post.mockResolvedValueOnce({
      data: { job_id: 23, collection_id: 'inl-ops', status: 'pending', total_files: 1, processed_files: 0 },
    })
    await w.get('[data-testid="job-retry-failed"]').trigger('click')
    await flushPromises()
    expect(http.post).toHaveBeenCalledWith('/documents/retry-failed', {
      collection_id: 'inl-ops',
      items: ['tok/scan.pdf'],
    })
  })

  it('offers one-click recovery on failed or cancelled re-index jobs', async () => {
    const jobs = useBackgroundJobsStore()
    jobs.setReindexJob({
      id: 31, collection_id: 'inl-ops', status: 'failed', total_documents: 10, processed_documents: 0,
      error: 'Re-index stopped before changing anything: 10 source file(s) could not be found.',
    })

    const w = mount(BackgroundJobsDrawer, { props: { open: true } })
    expect(w.get('[data-testid="reindex-recovery"]').text()).toContain('Rebuild search vectors from saved text')

    http.post.mockResolvedValueOnce({ data: { job_id: 32 } })
    await w.get('[data-testid="reindex-recover-stored"]').trigger('click')
    await flushPromises()
    expect(http.post).toHaveBeenCalledWith('/api/collections/inl-ops/reindex', { missing_strategy: 'stored_text' })

    // Skip-unavailable option sends missing_strategy: 'skip'
    jobs.setReindexJob({
      id: 33, collection_id: 'inl-ops', status: 'failed', total_documents: 10, processed_documents: 0,
      error: '1 source file has no saved text and is missing from disk.',
    })
    await flushPromises()
    http.post.mockResolvedValueOnce({ data: { job_id: 34 } })
    await w.get('[data-testid="reindex-recover-skip"]').trigger('click')
    await flushPromises()
    expect(http.post).toHaveBeenCalledWith('/api/collections/inl-ops/reindex', { missing_strategy: 'skip' })

    // Cancelled re-index offers Resume re-index
    jobs.setReindexJob({
      id: 35, collection_id: 'inl-ops', status: 'cancelled', total_documents: 10, processed_documents: 4,
      error: 'Cancelled',
    })
    await flushPromises()
    expect(w.get('[data-testid="reindex-recover-resume"]').text()).toContain('Resume re-index')
  })

  it('persists Clear finished jobs across a simulated page refresh', async () => {
    const recent = new Date(Date.now() - 5 * 60 * 1000).toISOString()
    http.get.mockImplementation(async (url) => {
      if (url === '/api/reindex/status') return { data: null }
      if (url === '/documents/jobs') {
        return {
          data: [
            {
              job_id: 41, collection_id: 'default', status: 'completed', total_files: 3, processed_files: 3,
              progress_percent: 100, job_type: 'upload', completed_at: recent,
            },
          ],
        }
      }
      return { data: {} }
    })

    const jobs = useBackgroundJobsStore()
    await jobs.checkActiveJobs()
    const w = mount(BackgroundJobsDrawer, { props: { open: true } })
    expect(w.find('[data-testid="job-card-upload-41"]').exists()).toBe(true)

    await w.get('[data-testid="jobs-clear-finished"]').trigger('click')
    expect(w.find('[data-testid="job-card-upload-41"]').exists()).toBe(false)

    // Simulate a full page reload with a fresh Pinia store
    jobs.cleanup()
    setActivePinia(createPinia())
    const reloaded = useBackgroundJobsStore()
    await reloaded.checkActiveJobs()
    expect(reloaded.allJobs).toHaveLength(0)
  })
})

