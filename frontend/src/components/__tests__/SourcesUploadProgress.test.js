import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'

vi.mock('../../utils/http', () => ({ default: { get: vi.fn(), post: vi.fn(), put: vi.fn(), patch: vi.fn(), delete: vi.fn() } }))
import http from '../../utils/http'
import SourcesSidebar from '../SourcesSidebar.vue'
import { useCollectionStore } from '../../stores/collectionStore'
import { useBackgroundJobsStore } from '../../stores/backgroundJobsStore'
import { useUiStore } from '../../stores/uiStore'

// C6: dropped files are added at once, the transfer shows bytes sent, and
// Cancel stops it with nothing added.
const tenFiles = () => Array.from({ length: 10 }, (_, i) => new File(['x'.repeat(1000)], `note${i}.txt`))

let wrapper
beforeEach(() => {
  localStorage.clear()
  setActivePinia(createPinia())
  const collections = useCollectionStore()
  collections.currentCollectionId = 'lab'
  collections.collections = [{ id: 'lab', name: 'Lab', permission: 'owner' }]
  http.get.mockImplementation(async (url) => {
    if (url === '/documents') return { data: { documents: [], total_documents: 0, kind_counts: {} } }
    if (url === '/documents/sync-folders') return { data: { folders: [] } }
    if (url === '/api/expertise/packs') return { data: [] }
    if (url.endsWith('/expertise')) return { data: { packs: [] } }
    return { data: {} }
  })
})
afterEach(() => { wrapper?.unmount(); wrapper = null; vi.clearAllMocks() })

async function mountPanel() {
  wrapper = mount(SourcesSidebar, { attachTo: document.body })
  await flushPromises()
  return wrapper
}

function drop(target, files) {
  const dataTransfer = { files, types: ['Files'], dropEffect: '' }
  return target.trigger('drop', { dataTransfer })
}

describe('adding files by dropping them', () => {
  it('shows bytes sent while the transfer runs, then hands the files to indexing', async () => {
    let progress
    let finish
    http.post.mockImplementation((url, body, config) => {
      if (url === '/documents/upload-staged') {
        progress = config.onUploadProgress
        return new Promise((resolve) => { finish = () => resolve({ data: { staged: [{ path: '/staged/a' }], failed: [] } }) })
      }
      if (url === '/documents/index-local-async') return Promise.resolve({ data: { job_id: 7, total_files: 10 } })
      return Promise.resolve({ data: {} })
    })
    const w = await mountPanel()

    await drop(w.find('div'), tenFiles())
    await flushPromises()
    const bar = w.get('[data-testid="upload-progress"]')
    expect(bar.attributes('max')).toBe('10000')
    progress({ loaded: 4000 })
    await flushPromises()
    expect(bar.attributes('value')).toBe('4000')
    expect(w.text()).toContain('Uploading 10 files')

    finish()
    await flushPromises()
    expect(http.post.mock.calls.map(c => c[0])).toContain('/documents/index-local-async')
  })

  it('Cancel stops the transfer and adds nothing', async () => {
    let signal
    http.post.mockImplementation((url, body, config) => {
      if (url === '/documents/upload-staged') {
        signal = config.signal
        return new Promise((resolve, reject) => {
          signal.addEventListener('abort', () => reject(Object.assign(new Error('canceled'), { code: 'ERR_CANCELED' })))
        })
      }
      return Promise.resolve({ data: {} })
    })
    const w = await mountPanel()
    await drop(w.find('div'), tenFiles())
    await flushPromises()

    await w.get('[data-testid="upload-cancel"]').trigger('click')
    await flushPromises()

    expect(signal.aborted).toBe(true)
    expect(http.post.mock.calls.map(c => c[0])).not.toContain('/documents/index-local-async')
    expect(w.text()).toContain('Upload cancelled')
  })

  it('takes files dropped on Ask', async () => {
    http.post.mockImplementation(() => new Promise(() => {}))
    await mountPanel()
    const detail = { files: tenFiles(), handled: false }
    window.dispatchEvent(new CustomEvent('clio:files-dropped', { detail }))
    await flushPromises()
    expect(detail.handled).toBe(true)
    expect(http.post.mock.calls[0][0]).toBe('/documents/upload-staged')
  })
})

// Found by using it: the collection went in the form, where the server did
// not read it, so every file was staged under Default.
describe('adding picked files', () => {
  // A server in a container has no native picker: the browser's own inputs are used.
  beforeEach(() => {
    const base = http.get.getMockImplementation()
    http.get.mockImplementation(async (url, ...rest) => (
      url === '/api/capabilities' ? { data: { native_file_picker: false } } : base(url, ...rest)))
  })
  const pick = async (w, files) => {
    const input = w.get('#sb-file-input')
    Object.defineProperty(input.element, 'files', { value: files, configurable: true })
    await input.trigger('change')
    await flushPromises()
  }
  const openAdd = async (w) => {
    if (!w.find('#sb-file-input').exists()) {
      await w.findAll('button').find(b => b.text().includes('Add sources')).trigger('click')
      await flushPromises()
    }
  }

  it('names the collection in the address of the transfer', async () => {
    http.post.mockImplementation((url) => {
      if (url === '/documents/upload-staged') return Promise.resolve({ data: { staged: [{ path: '/staged/a' }], failed: [] } })
      if (url === '/documents/index-local-async') return Promise.resolve({ data: { job_id: 7, total_files: 1 } })
      return Promise.resolve({ data: {} })
    })
    const w = await mountPanel()
    await drop(w.find('div'), [new File(['x'], 'a.txt')])
    await flushPromises()

    const [, , config] = http.post.mock.calls.find(c => c[0] === '/documents/upload-staged')
    expect(config.params).toEqual({ collection_id: 'lab' })
  })

  it('the X beside a picked file removes that file, not the first one', async () => {
    const w = await mountPanel()
    await openAdd(w)
    await pick(w, [new File(['1'], 'one.txt'), new File(['2'], 'two.txt'), new File(['3'], 'three.txt')])

    await w.get('button[aria-label="Remove two.txt from selection"]').trigger('click')
    await flushPromises()

    expect(w.find('button[aria-label="Remove one.txt from selection"]').exists()).toBe(true)
    expect(w.find('button[aria-label="Remove two.txt from selection"]').exists()).toBe(false)
    expect(w.find('button[aria-label="Remove three.txt from selection"]').exists()).toBe(true)
  })

  it('a file the server refuses is kept in the list of what could not be added', async () => {
    http.post.mockImplementation((url) => {
      if (url === '/documents/upload-staged') {
        return Promise.resolve({ data: {
          staged: [{ path: '/staged/a' }],
          failed: [{ filename: 'setup.exe', error: 'unsupported', reason: 'Clio cannot read this kind of file.', fix: 'Save it as PDF.' }],
        } })
      }
      if (url === '/documents/index-local-async') return Promise.resolve({ data: { job_id: 7, total_files: 1 } })
      return Promise.resolve({ data: {} })
    })
    const w = await mountPanel()
    await drop(w.find('div'), [new File(['x'], 'a.txt'), new File(['MZ'], 'setup.exe')])
    await flushPromises()

    const failed = useBackgroundJobsStore().failedFor('lab')
    expect(failed.map(f => [f.filename, f.reason, f.fix])).toEqual([['setup.exe', 'Clio cannot read this kind of file.', 'Save it as PDF.']])
  })

  it('files whose transfer failed stay picked, so adding again sends exactly those', async () => {
    http.post.mockImplementation((url) => {
      if (url === '/documents/upload-staged') return Promise.reject({ message: 'Network Error' })
      return Promise.resolve({ data: {} })
    })
    const w = await mountPanel()
    await openAdd(w)
    await pick(w, [new File(['1'], 'one.txt'), new File(['2'], 'two.txt')])
    await w.findAll('button').find(b => b.text().includes('Add to Collection')).trigger('click')
    await flushPromises()

    expect(w.text()).toContain('could not be sent')
    expect(w.find('button[aria-label="Remove one.txt from selection"]').exists()).toBe(true)
    expect(w.find('button[aria-label="Remove two.txt from selection"]').exists()).toBe(true)
  })
})

describe('pruning a synced folder', () => {
  it('asks first, and removes nothing until the answer is yes', async () => {
    const base = http.get.getMockImplementation()
    http.get.mockImplementation(async (url, ...rest) => (
      url === '/documents/sync-folders'
        ? { data: { folders: [{ path: '/srv/share/handbooks', exists: true, recursive: true }] } }
        : base(url, ...rest)))
    http.post.mockResolvedValue({ data: {} })
    const w = await mountPanel()
    if (!w.findAll('button').some(b => b.text() === 'Prune')) {
      await w.findAll('button').find(b => b.text().includes('Add sources')).trigger('click')
      await flushPromises()
    }

    w.findAll('button').find(b => b.text() === 'Prune').trigger('click')
    await flushPromises()

    const ui = useUiStore()
    expect(ui.confirmRequest.title).toBe('Remove sources whose files are gone?')
    expect(ui.confirmRequest.message).toContain('/srv/share/handbooks')
    expect(http.post.mock.calls.map(c => c[0])).not.toContain('/documents/sync-folder')

    ui.settleConfirm(true)
    await flushPromises()
    const [, body] = http.post.mock.calls.find(c => c[0] === '/documents/sync-folder')
    expect(body.prune_missing).toBe(true)
  })
})

describe('recording a meeting', () => {
  beforeEach(() => {
    class FakeRecorder {
      static isTypeSupported() { return true }
      constructor() { this.state = 'inactive'; this.mimeType = 'audio/webm' }
      start() { this.state = 'recording' }
      stop() {
        this.state = 'inactive'
        this.ondataavailable?.({ data: new Blob(['sound'], { type: 'audio/webm' }) })
        this.onstop?.()
      }
    }
    vi.stubGlobal('MediaRecorder', FakeRecorder)
    Object.defineProperty(navigator, 'mediaDevices', {
      value: { getUserMedia: async () => ({ getTracks: () => [] }) }, configurable: true,
    })
  })
  afterEach(() => { vi.unstubAllGlobals() })

  const record = async (w) => {
    if (!w.find('button[title="Record a meeting"]').exists()) {
      await w.findAll('button').find(b => b.text().includes('Add sources')).trigger('click')
      await flushPromises()
    }
    await w.get('button[title="Record a meeting"]').trigger('click')
    await flushPromises()
    await w.get('button[title="Stop recording"]').trigger('click')
    await flushPromises()
  }

  it('keeps the recording when it cannot be sent, and sends the same one again', async () => {
    let fail = true
    http.post.mockImplementation((url) => {
      if (url === '/documents/upload-staged') {
        return fail ? Promise.reject({ message: 'Request failed' })
          : Promise.resolve({ data: { staged: [{ path: '/staged/m' }], failed: [] } })
      }
      if (url === '/documents/index-local-async') return Promise.resolve({ data: { job_id: 9, total_files: 1 } })
      return Promise.resolve({ data: {} })
    })
    const w = await mountPanel()
    await record(w)

    expect(w.get('[data-testid="record-error"]').text()).toContain('It is still here')
    const first = http.post.mock.calls.find(c => c[0] === '/documents/upload-staged')[1].get('files')

    fail = false
    await w.get('[data-testid="record-retry"]').trigger('click')
    await flushPromises()

    const sent = http.post.mock.calls.filter(c => c[0] === '/documents/upload-staged')
    expect(sent).toHaveLength(2)
    expect(sent[1][1].get('files').name).toBe(first.name)
    expect(sent[1][2].params).toEqual({ collection_id: 'lab' })
    expect(http.post.mock.calls.map(c => c[0])).toContain('/documents/index-local-async')
    expect(w.find('[data-testid="record-error"]').exists()).toBe(false)
  })

  it('asks before discarding a recording that was not added', async () => {
    http.post.mockImplementation(() => Promise.reject({ message: 'Request failed' }))
    const w = await mountPanel()
    await record(w)

    w.get('[data-testid="record-discard"]').trigger('click')
    await flushPromises()
    const ui = useUiStore()
    expect(ui.confirmRequest.title).toBe('Discard this recording?')
    ui.settleConfirm(false)
    await flushPromises()

    expect(w.find('[data-testid="record-retry"]').exists()).toBe(true)
  })
})
