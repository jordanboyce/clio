import { beforeEach, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'

const http = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn(), put: vi.fn(), delete: vi.fn(() => Promise.resolve({})) }))
vi.mock('../../utils/http', () => ({ default: http }))
import ExportCollectionModal from '../ExportCollectionModal.vue'
import ImportCollectionModal from '../ImportCollectionModal.vue'

const deferred = () => {
  let resolve
  const promise = new Promise(r => { resolve = r })
  return { promise, resolve }
}
const embedding = { recorded: false, label: 'unknown model' }
const bundle = { documents: 1, chunks: 1, sources_bytes: 0, embedding }
const site = { ready: true, documents: 1, passages: 1, vectors_bytes: 0, passages_bytes: 10, passage_files: 1,
  embedding, blockers: [], addresses: { total: 1, with_address: 0 } }
const preview = { ...bundle, upload_id: 'a'.repeat(32), name: 'Example', bytes: 10, action: 'reuse' }

beforeEach(() => {
  setActivePinia(createPinia())
  vi.resetAllMocks()
  http.delete.mockResolvedValue({})
  HTMLDialogElement.prototype.showModal = function () { this.open = true }
  HTMLDialogElement.prototype.close = function () { this.open = false; this.dispatchEvent(new Event('close')) }
})

async function selectFile(w) {
  const input = w.get('input[type="file"]')
  Object.defineProperty(input.element, 'files', { value: [new File(['test'], 'example.zip')], configurable: true })
  await input.trigger('change')
}

it('does not put the previous collection addresses into a reopened export dialog', async () => {
  const old = deferred()
  http.get.mockImplementation(url => {
    if (url.includes('/first/') && url.endsWith('/addresses')) return old.promise
    if (url.endsWith('/addresses')) return Promise.resolve({ data: { files_base_url: null, documents: [], total: 1, with_address: 0 } })
    return Promise.resolve({ data: url.includes('/static/') ? site : bundle })
  })
  const w = mount(ExportCollectionModal)
  await w.vm.open({ id: 'first', name: 'First' })
  await w.findAll('[role="tab"]').find(b => b.text() === 'For a website').trigger('click')
  await flushPromises()
  const details = w.get('[data-testid="result-links"]')
  details.element.open = true
  await details.trigger('toggle')
  await w.vm.open({ id: 'second', name: 'Second' })
  await w.findAll('[role="tab"]').find(b => b.text() === 'For a website').trigger('click')
  await flushPromises()
  old.resolve({ data: { files_base_url: '/FIRST-ONLY/', documents: [], total: 1, with_address: 1 } })
  await flushPromises()
  const input = w.find('input[name="files-base-url"]')
  if (input.exists()) expect(input.element.value).not.toBe('/FIRST-ONLY/')
  expect(w.text()).not.toContain('1 of 1 sources link')
})

it('discards a preview that finishes after its import dialog was closed', async () => {
  const pending = deferred()
  http.post.mockReturnValue(pending.promise)
  const w = mount(ImportCollectionModal)
  await selectFile(w)
  w.get('dialog').element.close()
  pending.resolve({ data: preview })
  await flushPromises()
  expect(http.delete).toHaveBeenCalledWith(`/api/collections/import/preview/${preview.upload_id}`)
})

it('prevents Escape from closing an import while its request is running', async () => {
  http.post.mockResolvedValueOnce({ data: preview })
  const w = mount(ImportCollectionModal)
  await selectFile(w)
  await flushPromises()
  const pending = deferred()
  http.post.mockReturnValueOnce(pending.promise)
  await w.findAll('button').find(b => b.text() === 'Import').trigger('click')
  const event = new Event('cancel', { cancelable: true })
  w.get('dialog').element.dispatchEvent(event)
  expect(event.defaultPrevented).toBe(true)
  expect(http.delete).not.toHaveBeenCalled()
  pending.resolve({ data: { id: 'new' } })
  await flushPromises()
})

it('shows the local-only marking in both transfer previews', async () => {
  const markings = { local_only: true, documents: [{ label: 'CUI', count: 1 }] }
  http.get.mockResolvedValue({ data: { ...bundle, markings } })
  const exportDialog = mount(ExportCollectionModal)
  await exportDialog.vm.open({ id: 'a', name: 'A' })
  expect(exportDialog.get('[data-testid="export-markings"]').text()).toContain('local-only data')
  http.post.mockResolvedValue({ data: { ...preview, markings } })
  const importDialog = mount(ImportCollectionModal)
  await selectFile(importDialog)
  await flushPromises()
  expect(importDialog.get('[data-testid="import-markings"]').text()).toContain('1 source is marked CUI')
})
