import { beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'

const http = vi.hoisted(() => ({ get: vi.fn(), post: vi.fn(), delete: vi.fn(() => Promise.resolve({})) }))
vi.mock('../../utils/http', () => ({ default: http }))

import ExportCollectionModal from '../ExportCollectionModal.vue'
import ImportCollectionModal from '../ImportCollectionModal.vue'
import { useCollectionStore } from '../../stores/collectionStore'
import { useSelectionStore } from '../../stores/selectionStore'

const model = { model: 'bge-small', label: 'bge-small · on this machine · 384 dimensions', recorded: true }

beforeEach(() => {
  setActivePinia(createPinia())
  vi.clearAllMocks()
  // jsdom has no native <dialog> modal behaviour
  HTMLDialogElement.prototype.showModal = function () { this.open = true }
  HTMLDialogElement.prototype.close = function () { this.open = false; this.dispatchEvent(new Event('close')) }
})

describe('Export dialog', () => {
  it('states which model indexed the collection and what that means for the importer', async () => {
    http.get.mockResolvedValue({ data: {
      name: 'Handbooks', documents: 2, chunks: 1200, quarantined_excluded: 1,
      embedding: model, vectors_included: true, sources_bytes: 5 * 1024 * 1024,
    } })
    const wrapper = mount(ExportCollectionModal)
    wrapper.vm.open({ id: 'c1', name: 'Handbooks' })
    await flushPromises()

    expect(http.get).toHaveBeenCalledWith('/api/collections/c1/export/preview')
    const text = wrapper.text()
    expect(text).toContain('bge-small · on this machine · 384 dimensions')
    expect(text).toContain('2 sources')
    expect(text).toContain('1 held source left out')
    expect(text).toContain('embeds the text again')
    expect(text).toContain('5 MB')

    const link = wrapper.get('a.btn-primary')
    expect(link.attributes('href')).toBe('/api/collections/c1/export?include_sources=false')
    await wrapper.get('input[type="checkbox"]').setValue(true)
    expect(link.attributes('href')).toBe('/api/collections/c1/export?include_sources=true')
  })

  it('warns when the model was never recorded', async () => {
    http.get.mockResolvedValue({ data: {
      documents: 1, chunks: 3, quarantined_excluded: 0, vectors_included: false, sources_bytes: 0,
      embedding: { label: 'unknown model', recorded: false },
    } })
    const wrapper = mount(ExportCollectionModal)
    wrapper.vm.open({ id: 'c1', name: 'Old' })
    await flushPromises()
    expect(wrapper.text()).toContain('before Clio recorded its model')
    expect(wrapper.text()).toContain("can't be vouched for")
  })

  it('shows the server reason when the collection cannot be exported', async () => {
    http.get.mockRejectedValue({ status: 400, message: 'This collection has nothing indexed to export yet.' })
    const wrapper = mount(ExportCollectionModal)
    wrapper.vm.open({ id: 'c1', name: 'Empty' })
    await flushPromises()
    expect(wrapper.text()).toContain('nothing indexed to export yet')
    expect(wrapper.get('a.btn-primary').classes()).toContain('btn-disabled')
  })
})

describe('Export dialog, for a website', () => {
  const ready = {
    name: 'Handbooks', ready: true, blockers: [], documents: 2, passages: 1200, held_excluded: 1, not_public_excluded: 0,
    embedding: model, browser_model: 'Xenova/bge-small-en-v1.5',
    vectors_bytes: 1200 * 384, passages_bytes: 3 * 1024 * 1024, passage_files: 1,
  }
  const bundle = { documents: 2, chunks: 1200, quarantined_excluded: 0, embedding: model, vectors_included: true, sources_bytes: 0 }
  const tab = (wrapper, name) => wrapper.findAll('[role="tab"]').find(t => t.text() === name)

  async function openSite(sitePreview) {
    http.get.mockImplementation((url) => Promise.resolve({ data: url.endsWith('/export/static/preview') ? sitePreview : bundle }))
    const wrapper = mount(ExportCollectionModal)
    wrapper.vm.open({ id: 'c1', name: 'Handbooks' })
    await flushPromises()
    await tab(wrapper, 'For a website').trigger('click')
    await flushPromises()
    return wrapper
  }

  it('names the model the site must use and downloads only once release is confirmed', async () => {
    const wrapper = await openSite(ready)
    expect(http.get).toHaveBeenCalledWith('/api/collections/c1/export/static/preview')
    const text = wrapper.text()
    expect(text).toContain('Xenova/bge-small-en-v1.5')
    expect(text).toContain('1,200 passages')
    expect(text).toContain('1 held source left out')
    expect(text).toContain('3 MB of text')

    const link = wrapper.get('a.btn-primary')
    expect(link.classes()).toContain('btn-disabled')
    expect(link.attributes('href')).toBe('#')
    expect(wrapper.find('input[name="include-model"]').exists()).toBe(false)
    await wrapper.get('input[name="confirm-public"]').setValue(true)
    expect(link.classes()).not.toContain('btn-disabled')
    expect(link.attributes('href')).toBe('/api/collections/c1/export/static?confirm_public=true')
  })

  it('offers the model and its runtime when the server has them, on by default', async () => {
    const wrapper = await openSite({
      ...ready, site: { available: true, model: 'BAAI/bge-small-en-v1.5', bytes: 95 * 1024 * 1024 },
    })
    expect(wrapper.text()).toContain('Include the model')
    expect(wrapper.text()).toContain('95 MB more')
    await wrapper.get('input[name="confirm-public"]').setValue(true)
    const link = wrapper.get('a.btn-primary')
    expect(link.attributes('href')).toBe('/api/collections/c1/export/static?confirm_public=true&site=true')
    await wrapper.get('input[name="include-model"]').setValue(false)
    expect(link.attributes('href')).toBe('/api/collections/c1/export/static?confirm_public=true')
  })

  it('says why the model cannot be included', async () => {
    const wrapper = await openSite({
      ...ready, site: { available: false, reason: 'This server has no copy of the browser runtime (transformers.js).' },
    })
    expect(wrapper.find('input[name="include-model"]').exists()).toBe(false)
    expect(wrapper.text()).toContain('no copy of the browser runtime')
    await wrapper.get('input[name="confirm-public"]').setValue(true)
    expect(wrapper.get('a.btn-primary').attributes('href')).toBe('/api/collections/c1/export/static?confirm_public=true')
  })

  it('offers additions with their size, says why one cannot be made, and names the chosen ones', async () => {
    const wrapper = await openSite({
      ...ready,
      site: { available: true, model: 'BAAI/bge-small-en-v1.5', bytes: 95 * 1024 * 1024 },
      additions: [
        { id: 'reader', label: 'A page for each source', available: true, reason: null, bytes: 2 * 1024 * 1024, site_only: false },
        { id: 'related', label: 'Related passages', available: true, reason: null, bytes: 40 * 1024, site_only: true },
        { id: 'tables', label: 'Tables', available: false, reason: 'No source in this collection has a table.', bytes: 0, site_only: false },
      ],
    })
    const box = wrapper.get('[data-testid="additions"]')
    expect(box.text()).toContain('A page for each source (about 2 MB)')
    expect(box.text()).toContain('No source in this collection has a table.')
    expect(wrapper.get('input[name="include-tables"]').attributes('disabled')).toBeDefined()
    await wrapper.get('input[name="confirm-public"]').setValue(true)
    await wrapper.get('input[name="include-reader"]').setValue(true)
    await wrapper.get('input[name="include-related"]').setValue(true)
    const link = wrapper.get('a.btn-primary')
    expect(link.attributes('href')).toBe('/api/collections/c1/export/static?confirm_public=true&site=true&include=reader%2Crelated')
    // Without the whole site, an addition that needs it is not sent.
    await wrapper.get('input[name="include-model"]').setValue(false)
    expect(link.attributes('href')).toBe('/api/collections/c1/export/static?confirm_public=true&include=reader')
    expect(wrapper.text()).toContain('Needs the site ready to serve.')
  })

  it('sends the Library\'s citation style with the references', async () => {
    localStorage.setItem('clio.research.citationStyle', 'chicago')
    const wrapper = await openSite({
      ...ready,
      additions: [{ id: 'references', label: 'A reference list for the papers, with BibTeX', available: true, reason: null, bytes: 1024, site_only: false }],
    })
    await wrapper.get('input[name="confirm-public"]').setValue(true)
    await wrapper.get('input[name="include-references"]').setValue(true)
    expect(wrapper.get('a.btn-primary').attributes('href'))
      .toBe('/api/collections/c1/export/static?confirm_public=true&include=references&citation_style=chicago')
    localStorage.removeItem('clio.research.citationStyle')
  })

  it('lists answers to publish with why each is or is not ready, and approves one', async () => {
    const list = {
      ready: 0, threshold: 0.58,
      answers: [{ id: 'a1', question: 'When must equipment be returned?', approved_at: null, status: 'waiting',
        status_text: 'Waiting for approval.' }],
    }
    const wrapper = await openSite(ready)
    http.get.mockImplementation((url) => Promise.resolve({ data: url.endsWith('/answers') ? list : ready }))
    http.post = vi.fn(() => Promise.resolve({ data: {} }))
    const details = wrapper.get('[data-testid="published-answers"]')
    details.element.open = true
    await details.trigger('toggle')
    await flushPromises()
    expect(details.text()).toContain('Waiting for approval.')
    const approve = wrapper.get('button[aria-label="Approve When must equipment be returned?"]')
    list.answers[0] = { ...list.answers[0], approved_at: '2026-11-20T10:00:00+00:00', status: 'ready', status_text: 'Ready to publish.' }
    list.ready = 1
    await approve.trigger('click')
    await flushPromises()
    expect(http.post).toHaveBeenCalledWith('/api/collections/c1/export/static/answers/a1/approval', { approved: true })
    expect(details.text()).toContain('Ready to publish.')
    expect(details.text()).toContain('1 ready')
  })

  it('keeps addresses on the web apart from pages in the export when the reader is chosen', async () => {
    const wrapper = await openSite({
      ...ready, addresses: { with_address: 1, total: 3, files_base_url: null },
      additions: [{ id: 'reader', label: 'A page for each source', available: true, reason: null, bytes: 1024, site_only: false }],
    })
    const summary = () => wrapper.get('[data-testid="result-links"] summary').text()
    expect(summary()).toContain('1 of 3 sources link to a page')
    expect(summary()).not.toContain('in the export')
    await wrapper.get('input[name="include-reader"]').setValue(true)
    expect(summary()).toContain('1 of 3 sources link to a page on the web; the rest to their page in the export')
  })

  it('says why a collection cannot be published, and offers no confirmation', async () => {
    const wrapper = await openSite({
      ...ready, ready: false, browser_model: null,
      blockers: [{ code: 'not_public', message: 'This collection is labelled Internal. Only a collection labelled Public can be exported for a website.' }],
    })
    expect(wrapper.get('[role="alert"]').text()).toContain('labelled Internal')
    expect(wrapper.find('input[type="checkbox"]').exists()).toBe(false)
    expect(wrapper.get('a.btn-primary').classes()).toContain('btn-disabled')
  })

  it('exports a collection with no browser model for keyword search, and says why', async () => {
    const wrapper = await openSite({
      ...ready, browser_model: null, vectors_bytes: 0, search: 'keywords',
      keywords_reason: 'This collection was embedded with nomic-embed-text (ollama), so the website will search by keyword.',
      site: { available: true, model: null, bytes: 30 * 1024 },
    })
    expect(wrapper.get('[data-testid="keyword-search"]').text()).toContain('will search by keyword')
    expect(wrapper.text()).toContain('As a site ready to serve')
    expect(wrapper.text()).not.toContain('Include the model')
    await wrapper.get('input[name="confirm-public"]').setValue(true)
    expect(wrapper.get('a.btn-primary').attributes('href')).toBe('/api/collections/c1/export/static?confirm_public=true&site=true')
  })

  it('reads where results link when asked, and saves only what changed', async () => {
    const addresses = {
      files_base_url: null, with_address: 1, total: 2,
      documents: [
        { id: 'a', name: 'leave.pdf', source_type: 'upload', own_url: null, url: null, from: null },
        { id: 'b', name: 'expenses page', source_type: 'url', own_url: null, url: 'https://example.org/expenses', from: 'link' },
      ],
    }
    const wrapper = await openSite({ ...ready, addresses: { with_address: 1, total: 2, files_base_url: null } })
    http.get.mockImplementation((url) => Promise.resolve({ data: url.endsWith('/addresses') ? addresses : ready }))
    const details = wrapper.get('[data-testid="result-links"]')
    expect(details.text()).toContain('1 of 2 sources link to a page')
    details.element.open = true
    await details.trigger('toggle')
    await flushPromises()
    expect(http.get).toHaveBeenCalledWith('/api/collections/c1/export/static/addresses')
    // A link source shows where it already goes.
    expect(wrapper.get('input[aria-label="Address of expenses page"]').attributes('placeholder')).toBe('https://example.org/expenses')

    const save = wrapper.findAll('button').find((b) => b.text() === 'Save addresses')
    expect(save.attributes('disabled')).toBeDefined()
    await wrapper.get('input[name="files-base-url"]').setValue(' /files/handbook/ ')
    expect(wrapper.find('input[name="site-url"]').exists()).toBe(true)
    http.put = vi.fn(() => Promise.resolve({ data: { ...addresses, files_base_url: '/files/handbook/', with_address: 2 } }))
    await save.trigger('click')
    await flushPromises()
    expect(http.put).toHaveBeenCalledWith('/api/collections/c1/export/static/addresses',
      { files_base_url: '/files/handbook/', site_url: null, documents: {} })
    expect(details.text()).toContain('2 of 2 sources link to a page')
    expect(wrapper.text()).toContain('Saved')
  })

  it('shows why an address was refused', async () => {
    const addresses = { files_base_url: null, with_address: 0, total: 1,
      documents: [{ id: 'a', name: 'leave.pdf', source_type: 'upload', own_url: null, url: null, from: null }] }
    const wrapper = await openSite(ready)
    http.get.mockImplementation((url) => Promise.resolve({ data: url.endsWith('/addresses') ? addresses : ready }))
    const details = wrapper.get('[data-testid="result-links"]')
    details.element.open = true
    await details.trigger('toggle')
    await flushPromises()
    await wrapper.get('input[aria-label="Address of leave.pdf"]').setValue('javascript:alert(1)')
    http.put = vi.fn(() => Promise.reject(new Error('javascript:alert(1) is not a web address')))
    await wrapper.findAll('button').find((b) => b.text() === 'Save addresses').trigger('click')
    await flushPromises()
    expect(http.put.mock.calls[0][1]).toEqual({ files_base_url: null, site_url: null, documents: { a: 'javascript:alert(1)' } })
    expect(details.get('[role="alert"]').text()).toContain('is not a web address')
  })

  it('returns to the bundle export, and forgets a confirmation when reopened', async () => {
    const wrapper = await openSite(ready)
    await wrapper.get('input[type="checkbox"]').setValue(true)
    await tab(wrapper, 'For another Clio').trigger('click')
    expect(wrapper.get('a.btn-primary').attributes('href')).toBe('/api/collections/c1/export?include_sources=false')

    wrapper.vm.open({ id: 'c1', name: 'Handbooks' })
    await flushPromises()
    await tab(wrapper, 'For a website').trigger('click')
    await flushPromises()
    expect(wrapper.get('input[type="checkbox"]').element.checked).toBe(false)
  })
})

describe('Import dialog', () => {
  const summary = {
    upload_id: 'a'.repeat(32), name: 'Handbooks', description: '', documents: 2, chunks: 1200,
    bytes: 2048, sources_included: 0, quarantined_excluded: 0, blocked_here: 1, exported_by: 'sam@example.com',
    embedding: model, action: 'reuse', reason: 'This server embeds with the same model, so the vectors are reused as they are.',
  }

  async function pickFile(wrapper) {
    const input = wrapper.get('input[type="file"]')
    Object.defineProperty(input.element, 'files', { value: [new File(['x'], 'Handbooks.clio.zip')] })
    await input.trigger('change')
    await flushPromises()
  }

  it('previews first, then imports the staged upload by id, with the chosen name', async () => {
    http.post.mockResolvedValueOnce({ data: summary })
    const store = useCollectionStore()
    store.collections = [{ id: 'x', name: 'Handbooks' }]
    const wrapper = mount(ImportCollectionModal)
    await pickFile(wrapper)

    expect(http.post.mock.calls[0][0]).toBe('/api/collections/import/preview')
    const text = wrapper.text()
    expect(text).toContain('bge-small · on this machine · 384 dimensions')
    expect(text).toContain('Ready almost at once.')
    expect(text).toContain('1 source is on this server')
    expect(text).toContain('already have a collection with this name')

    http.post.mockResolvedValueOnce({ data: { id: 'new', name: 'Handbooks 2', job_id: 7, vectors: 'reused' } })
    await wrapper.get('input.input').setValue('Handbooks 2')
    await wrapper.findAll('button').find(b => b.text() === 'Import').trigger('click')
    await flushPromises()

    const [url, form] = http.post.mock.calls[1]
    expect(url).toBe('/api/collections/import')
    expect(form.get('upload_id')).toBe(summary.upload_id)
    expect(form.get('name')).toBe('Handbooks 2')
    expect(form.get('file')).toBeNull() // not uploaded a second time
    expect(wrapper.emitted('imported')[0][0].id).toBe('new')
    expect(http.delete).not.toHaveBeenCalled() // consumed, nothing to discard
  })

  it('says when the text will be embedded again, and discards a preview that is cancelled', async () => {
    http.post.mockResolvedValueOnce({ data: { ...summary, blocked_here: 0, action: 're-embed', reason: 'This server uses a different model (x).' } })
    const wrapper = mount(ImportCollectionModal)
    await pickFile(wrapper)
    expect(wrapper.text()).toContain('Will be embedded again here.')
    expect(wrapper.text()).toContain('1,200 passages, in the background')

    await wrapper.findAll('button').find(b => b.text() === 'Cancel').trigger('click')
    expect(http.delete).toHaveBeenCalledWith(`/api/collections/import/preview/${summary.upload_id}`)
  })

  it('explains a bad file and offers another', async () => {
    http.post.mockRejectedValueOnce({ status: 400, message: 'That file is not a Clio collection export (.clio.zip).' })
    const wrapper = mount(ImportCollectionModal)
    await pickFile(wrapper)
    expect(wrapper.text()).toContain('not a Clio collection export')
    expect(wrapper.text()).toContain('Choose another file')
  })
})

describe('Export dialog, portable & data', () => {
  const bundle = { documents: 3, chunks: 90, quarantined_excluded: 0, embedding: model, vectors_included: true, sources_bytes: 0 }
  const portableBase = {
    name: 'Handbooks',
    documents: 3,
    total_documents: 3,
    passages: 90,
    text_bytes: 48 * 1024,
    held_excluded: 1,
    scoped: false,
    markings: null,
    graph: { nodes: 3, edges: 4 },
    skill: { available: true, reason: '' },
  }

  async function openPortable(portableData = portableBase) {
    http.get.mockImplementation((url) => {
      if (url.includes('/export/portable/preview')) {
        const scoped = url.includes('document_ids=')
        return Promise.resolve({
          data: typeof portableData === 'function' ? portableData(url) : { ...portableData, scoped, documents: scoped ? 2 : portableData.documents },
        })
      }
      return Promise.resolve({ data: bundle })
    })
    const wrapper = mount(ExportCollectionModal)
    wrapper.vm.open({ id: 'c1', name: 'Handbooks' })
    await flushPromises()
    await wrapper.get('[data-testid="export-tab-portable"]').trigger('click')
    await flushPromises()
    return wrapper
  }

  it('loads portable preview and builds URLs for vault, knowledge graph, dataset, and agent skill', async () => {
    const wrapper = await openPortable()
    expect(http.get).toHaveBeenCalledWith('/api/collections/c1/export/portable/preview')
    expect(wrapper.get('[data-testid="portable-summary"]').text()).toContain('3 sources')
    expect(wrapper.get('[data-testid="portable-summary"]').text()).toContain('4 graph links')
    expect(wrapper.get('[data-testid="portable-summary"]').text()).toContain('1 held left out')

    const download = () => wrapper.get('[data-testid="portable-download"]')
    expect(download().attributes('href')).toBe('/api/collections/c1/export/portable?format=markdown_vault&include_frontmatter=true&include_graph=true')

    // Toggle vault front matter off
    const checkboxes = wrapper.findAll('[data-testid="portable-vault-options"] input[type="checkbox"]')
    await checkboxes[0].setValue(false)
    expect(download().attributes('href')).toBe('/api/collections/c1/export/portable?format=markdown_vault&include_frontmatter=false&include_graph=true')

    // Knowledge graph JSON -> GraphML
    await wrapper.get('[data-testid="portable-card-graph"]').trigger('click')
    expect(download().attributes('href')).toBe('/api/collections/c1/export/portable?format=graph_json')
    await wrapper.get('[data-testid="portable-graph-graphml"]').trigger('click')
    expect(download().attributes('href')).toBe('/api/collections/c1/export/portable?format=graph_graphml')

    // Dataset JSONL -> CSV
    await wrapper.get('[data-testid="portable-card-dataset"]').trigger('click')
    expect(download().attributes('href')).toBe('/api/collections/c1/export/portable?format=jsonl')
    await wrapper.get('[data-testid="portable-dataset-csv"]').trigger('click')
    expect(download().attributes('href')).toBe('/api/collections/c1/export/portable?format=csv')

    // Standalone agent skill
    await wrapper.get('[data-testid="portable-card-skill"]').trigger('click')
    expect(download().attributes('href')).toBe('/api/collections/c1/export/skill')
  })

  it('scopes portable preview and download to the active source selection when toggled', async () => {
    const selection = useSelectionStore()
    selection.set(['d1', 'd2'], 'c1')

    const wrapper = await openPortable()
    expect(wrapper.find('[data-testid="portable-scope"]').exists()).toBe(true)
    await wrapper.get('[data-testid="portable-scope-selected"]').trigger('click')
    await flushPromises()

    expect(http.get).toHaveBeenCalledWith('/api/collections/c1/export/portable/preview?document_ids=d1%2Cd2')
    expect(wrapper.get('[data-testid="portable-summary"]').text()).toContain('2 sources')
    expect(wrapper.get('[data-testid="portable-download"]').attributes('href'))
      .toBe('/api/collections/c1/export/portable?format=markdown_vault&include_frontmatter=true&include_graph=true&document_ids=d1%2Cd2')
  })

  it('disables the standalone agent skill card and shows markings for local-only data', async () => {
    const wrapper = await openPortable({
      ...portableBase,
      markings: { local_only: true, collection: { label: 'CUI' }, documents: [] },
      skill: { available: false, reason: 'Blocked: this collection holds sources marked local only.' },
    })
    expect(wrapper.get('[data-testid="portable-card-skill"]').attributes('disabled')).toBeDefined()
    expect(wrapper.get('[data-testid="portable-card-skill"]').text()).toContain('local only')
    expect(wrapper.get('[data-testid="portable-markings"]').text()).toContain('local-only data')
    expect(wrapper.get('[data-testid="portable-markings"]').text()).toContain('CUI')
  })

  it('previews output structure across formats and supports opening directly scoped to selection', async () => {
    const selection = useSelectionStore()
    selection.set(['d1', 'd2'], 'c1')

    const withSamples = {
      ...portableBase,
      slug: 'handbooks',
      documents: 2,
      scoped: true,
      samples: {
        vault_files: ['handbooks/sources/salt-loop.md', 'handbooks/sources/safety-guide.md'],
        csv_headers: ['filename', 'title', 'year'],
        csv_rows: [['salt-loop.pdf', 'Salt Loop', '2024']],
        jsonl_sample: { source: 'salt-loop.pdf', page: 1, text: 'Coolant temperature limits…' },
      },
    }
    http.get.mockImplementation(() => Promise.resolve({ data: withSamples }))

    const wrapper = mount(ExportCollectionModal)
    wrapper.vm.open({ id: 'c1', name: 'Handbooks' }, { mode: 'portable', scoped: true })
    await flushPromises()

    expect(http.get).toHaveBeenCalledWith('/api/collections/c1/export/portable/preview?document_ids=d1%2Cd2')
    const preview = wrapper.get('[data-testid="portable-output-preview"]')
    expect(preview.text()).toContain('handbooks/INDEX.md')
    expect(preview.text()).toContain('handbooks/sources/salt-loop.md')

    // Switch to CSV dataset and verify sample table updates live
    await wrapper.get('[data-testid="portable-card-dataset"]').trigger('click')
    await wrapper.get('[data-testid="portable-dataset-csv"]').trigger('click')
    expect(preview.text()).toContain('Salt Loop')

    // Switch to JSONL and verify sample JSON renders
    await wrapper.get('[data-testid="portable-dataset-jsonl"]').trigger('click')
    expect(preview.text()).toContain('Coolant temperature limits')

    // Switch to Insights & showcase bundle and verify download URL + schema preview
    await wrapper.get('[data-testid="portable-card-showcase"]').trigger('click')
    expect(wrapper.get('[data-testid="portable-download"]').attributes('href'))
      .toBe('/api/collections/c1/export/portable?format=showcase_json&document_ids=d1%2Cd2')
    expect(preview.text()).toContain('clio-static-insights/1')
  })

  it('applies site presets, updates live embed snippets & total size, and composes a Q&A answer in-UI', async () => {
    const sitePreview = {
      name: 'Handbooks', ready: true, blockers: [], documents: 4, passages: 200,
      held_excluded: 0, not_public_excluded: 0,
      embedding: model, browser_model: 'Xenova/bge-small-en-v1.5',
      vectors_bytes: 76800, passages_bytes: 200000, passage_files: 1,
      site: { available: true, model: 'BAAI/bge-small-en-v1.5', bytes: 1024 * 1024 },
      additions: [
        { id: 'showcase', label: 'Insights, source highlights and simulated chat data', available: true, reason: null, bytes: 16000, site_only: false },
        { id: 'graph', label: 'Knowledge graph (sources, concepts and people)', available: true, reason: null, bytes: 12000, site_only: false },
        { id: 'reader', label: 'A page for each source', available: true, reason: null, bytes: 50000, site_only: false },
        { id: 'tools', label: 'Passages and vectors for other tools (JSON lines, NumPy)', available: true, reason: null, bytes: 300000, site_only: false },
      ],
    }
    http.get.mockImplementation((url) => {
      if (url.endsWith('/export/static/preview')) return Promise.resolve({ data: sitePreview })
      if (url.endsWith('/export/static/answers')) return Promise.resolve({ data: { answers: [], ready: 0 } })
      return Promise.resolve({ data: {} })
    })
    http.post.mockImplementation((url) => {
      if (url === '/api/search') {
        return Promise.resolve({
          data: { results: [{ chunk_id: 'c_1', filename: 'leave.pdf', page_number: 2, text_snippet: 'Staff get 25 days of annual leave.' }] },
        })
      }
      return Promise.resolve({ data: { id: 'a1' } })
    })

    const wrapper = mount(ExportCollectionModal)
    wrapper.vm.open({ id: 'c1', name: 'Handbooks' }, { mode: 'site' })
    await flushPromises()

    // Apply "Interactive showcase" preset
    await wrapper.get('[data-testid="preset-showcase"]').trigger('click')
    await wrapper.get('input[name="confirm-public"]').setValue(true)
    const link = wrapper.get('a.btn-primary')
    expect(link.attributes('href')).toContain('include=showcase%2Cgraph%2Creader')
    expect(wrapper.get('[data-testid="embed-snippets"]').text()).toContain('<clio-source-map')
    expect(wrapper.get('[data-testid="embed-snippets"]').text()).toContain('<clio-chat')
    expect(wrapper.get('[data-testid="embed-snippets"]').text()).toContain('<clio-graph')
    expect(wrapper.get('[data-testid="site-total-size"]').text()).toContain('Est. total:')

    // Compose a Q&A answer inline with passage search + follow-up questions
    await wrapper.get('[data-testid="toggle-answer-composer"]').trigger('click')
    await wrapper.get('[data-testid="draft-question"]').setValue('How many leave days?')
    await wrapper.get('[data-testid="draft-passage-search"]').setValue('annual leave')
    await wrapper.get('[data-testid="draft-passage-search"]').trigger('keydown.enter')
    await flushPromises()
    expect(http.post).toHaveBeenCalledWith('/api/search', { query: 'annual leave', collection_id: 'c1', top_k: 6 })
    await wrapper.findAll('[data-testid="answer-composer"] button').find(b => b.text() === 'Cite').trigger('click')
    await wrapper.get('[data-testid="draft-answer"]').setValue('Staff get 25 days [Source 1].')
    await wrapper.get('[data-testid="draft-followups"]').setValue('Can leave roll over?')
    await wrapper.get('[data-testid="draft-save"]').trigger('click')
    await flushPromises()
    expect(http.post).toHaveBeenCalledWith('/api/collections/c1/export/static/answers', {
      question: 'How many leave days?',
      answer: 'Staff get 25 days [Source 1].',
      citations: ['c_1'],
      followups: ['Can leave roll over?'],
    })
  })
})


