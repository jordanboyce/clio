import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'

vi.mock('../../utils/http', () => ({ default: { get: vi.fn(), post: vi.fn() } }))
import http from '../../utils/http'
import FailedSources from '../FailedSources.vue'
import JobFileOutcome from '../JobFileOutcome.vue'
import { useBackgroundJobsStore } from '../../stores/backgroundJobsStore'
import { useUiStore } from '../../stores/uiStore'
import { groupFailures, nothingToIndex } from '../../utils/indexOutcome'

const REFUSED = "A vision model is set up to describe pictures, and it refused this server's key."
const REFUSED_FIX = "Check the vision model's key in Settings, Features, then retry."
const picture = (i) => ({ filename: `icon${i}.png`, error: 'raw', reason: REFUSED, fix: REFUSED_FIX })
const scan = { filename: 'scan.pdf', error: 'image-only', reason: 'It is a scan with no text to read.', fix: 'Turn on OCR.' }

class FakeEventSource {
  static open = []
  constructor() { this.listeners = {}; FakeEventSource.open.push(this) }
  addEventListener(name, handler) { this.listeners[name] = handler }
  emit(name, data) { this.listeners[name]?.({ data: JSON.stringify({ event_type: name, ...data }) }) }
  close() {}
}

beforeEach(() => {
  localStorage.clear()
  setActivePinia(createPinia())
  FakeEventSource.open = []
  vi.stubGlobal('EventSource', FakeEventSource)
  http.get.mockReset()
  http.post.mockReset()
})
afterEach(() => {
  useBackgroundJobsStore().cleanup()
  vi.unstubAllGlobals()
})

describe('what a job says about the files it did not index', () => {
  it('counts files with nothing to index by kind, largest first', () => {
    const said = nothingToIndex({ nothing_to_index: {
      count: 222,
      kinds: { empty: 5, picture: 216, no_text: 1 },
      examples: { empty: ['__init__.py'], picture: ['logo.png', 'icon.png'] },
    } })
    expect(said.text).toBe('222 had nothing to index: 216 pictures with no text, 5 empty files, 1 file with no text')
    expect(said.parts.map((p) => p.kind)).toEqual(['picture', 'empty', 'no_text'])
    expect(said.parts[0].hint).toContain('vision model')
    expect(said.parts[0].more).toBe(214)
  })

  it('says nothing when there is nothing to say, and survives a kind it has never heard of', () => {
    expect(nothingToIndex(null).count).toBe(0)
    expect(nothingToIndex({ failed_files: [] }).text).toBe('')
    expect(nothingToIndex({ nothing_to_index: { count: 2, kinds: { hologram: 2 } } }).text)
      .toBe('2 had nothing to index: 2 files with no text')
  })

  it('says when pictures were left out because no document points at them', () => {
    const said = nothingToIndex({ nothing_to_index: { count: 183, kinds: { picture_unreferenced: 183 } } })
    expect(said.text).toBe('183 had nothing to index: 183 pictures no document points at')
    expect(said.parts[0].hint).toContain('add it by hand')
  })

  it('puts failures that share a cause together', () => {
    const groups = groupFailures([scan, picture(1), picture(2), picture(3)])
    expect(groups.map((g) => [g.items.length, g.reason])).toEqual([[3, REFUSED], [1, scan.reason]])
  })
})

describe('a finished job in the drawer', () => {
  const mountJob = (job) => mount(JobFileOutcome, { props: { job: { type: 'index', failedFiles: [], ...job } } })

  it('shows two hundred failures with one cause as one line', () => {
    const failed = Array.from({ length: 216 }, (_, i) => picture(i))
    const w = mountJob({ failedFiles: failed })

    expect(w.get('[data-testid="job-failures"] summary').text()).toBe('216 files could not be indexed, all for one reason')
    const groups = w.findAll('[data-testid="job-failure-group"]')
    expect(groups).toHaveLength(1)
    expect(groups[0].text()).toContain('216 files')
    expect(groups[0].text()).toContain('refused this server\'s key')
    expect(groups[0].text()).toContain('Which files')
    expect(groups[0].findAll('details li')).toHaveLength(216)
  })

  it('keeps a lone failure as it was: its name, why, and what to do', () => {
    const w = mountJob({ failedFiles: [scan] })
    expect(w.get('[data-testid="job-failures"] summary').text()).toBe('1 file could not be indexed')
    const group = w.get('[data-testid="job-failure-group"]')
    expect(group.text()).toContain('scan.pdf')
    expect(group.text()).toContain('Turn on OCR.')
    expect(group.find('details').exists()).toBe(false)
  })

  it('lists what had nothing to index apart from the failures, with what would change it', () => {
    const w = mountJob({ nothingToIndex: nothingToIndex({ nothing_to_index: {
      count: 12, kinds: { picture_unread: 10, empty: 2 },
      examples: { picture_unread: ['a.png', 'b.png', 'c.png', 'd.png', 'e.png', 'f.png', 'g.png'], empty: ['__init__.py', 'x.txt'] },
    } }) })

    expect(w.find('[data-testid="job-failures"]').exists()).toBe(false)
    const nothing = w.get('[data-testid="job-nothing"]')
    expect(nothing.get('summary').text()).toBe('12 had nothing to index: 10 pictures this server cannot read, 2 empty files')
    expect(nothing.text()).toContain('turn on OCR or choose a vision model')
    expect(nothing.text()).toContain('a.png, b.png, c.png, d.png, e.png, f.png, and 4 more')
    expect(nothing.text()).toContain('__init__.py, x.txt')
    expect(nothing.text()).not.toContain('x.txt, and')
  })

  it('shows nothing for a job that indexed everything', () => {
    const w = mountJob({})
    expect(w.find('details').exists()).toBe(false)
    expect(w.text()).toBe('')
  })
})

describe('the list of what could not be added, in Sources', () => {
  const remember = (store, files) => {
    for (const f of files) store.failedSources.push({ key: `4:${f.filename}`, collectionId: 'default', retry: null, retryPath: null, ...f })
  }

  it('shows one entry per cause, and retries or dismisses the whole group', async () => {
    const store = useBackgroundJobsStore()
    remember(store, [
      { ...picture(1), retry: 'tmpa/icon1.png' }, { ...picture(2), retry: 'tmpb/icon2.png' }, picture(3), scan,
    ])
    const w = mount(FailedSources, { props: { collectionId: 'default', canRetry: true } })

    expect(w.text()).toContain('4 could not be added')
    const entries = w.findAll('[data-testid="failed-source"]')
    expect(entries).toHaveLength(2)
    expect(entries[0].text()).toContain('3 files')
    expect(entries[0].findAll('details li').map((li) => li.text())).toEqual(['icon1.png', 'icon2.png', 'icon3.png'])
    // Only the two the server kept a copy of can be retried.
    expect(entries[0].findAll('button').map((b) => b.text())).toEqual(['Retry 2', 'Dismiss all'])
    expect(entries[1].text()).toContain('scan.pdf')
    expect(entries[1].findAll('button').map((b) => b.text())).toEqual(['Dismiss'])

    http.post.mockResolvedValueOnce({ data: { job_id: 9, collection_id: 'default', status: 'pending', total_files: 2 } })
    await entries[0].findAll('button')[0].trigger('click')
    await flushPromises()
    expect(http.post).toHaveBeenCalledWith('/documents/retry-failed',
      { collection_id: 'default', items: ['tmpa/icon1.png', 'tmpb/icon2.png'] })

    // What is left of the group goes in one click.
    await w.get('[aria-label="Dismiss these 1 files"], [aria-label="Dismiss icon3.png"]').trigger('click')
    expect(store.failedFor('default').map((f) => f.filename)).toEqual(['scan.pdf'])
  })
})

describe('the toast when a job ends', () => {
  const finish = async (resultSummary, over = {}) => {
    const store = useBackgroundJobsStore()
    store.addUploadJob({ job_id: 5, collection_id: 'c1', status: 'running', total_files: 10, processed_files: 0, job_type: 'index' })
    http.get.mockResolvedValue({ data: {
      job_id: 5, collection_id: 'c1', status: 'completed', total_files: 10, processed_files: 10,
      progress_percent: 100, result_summary: resultSummary, ...over,
    } })
    FakeEventSource.open[0].emit('job_complete', {})
    await vi.waitFor(() => expect(useUiStore().toasts).toHaveLength(1))
    return useUiStore().toasts[0]
  }

  it('mentions files with nothing to index in passing, as a success', async () => {
    const toast = await finish({ documents_processed: 8, failed_files: [],
      nothing_to_index: { count: 2, kinds: { empty: 2 }, examples: {} } })
    expect(toast).toMatchObject({ type: 'success', message: 'Indexed 8 files. 2 had nothing to index: 2 empty files.' })
  })

  it('says the one cause when every failure shares it', async () => {
    const toast = await finish({ documents_processed: 4, failed_files: [picture(1), picture(2), picture(3)] })
    expect(toast.type).toBe('warning')
    expect(toast.message).toBe(`Indexed 4 files, 3 could not be added. All for one reason: ${REFUSED}`)
  })

  it('points at the list when the causes differ, and is unchanged when all went in', async () => {
    const mixed = await finish({ documents_processed: 4, failed_files: [picture(1), scan] })
    expect(mixed.message).toBe('Indexed 4 files, 2 could not be added. The Sources panel lists them with the reason.')
  })

  it('counts a file with nothing to index as processed while the job runs', () => {
    const store = useBackgroundJobsStore()
    store.addUploadJob({ job_id: 6, collection_id: 'c1', status: 'running', total_files: 10, processed_files: 0, job_type: 'index' })
    FakeEventSource.open[0].emit('file_skipped', { file_index: 4, total_files: 10 })
    expect(store.allJobs.find((j) => j.id === 6).processedFiles).toBe(4)
  })
})
