import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'

vi.mock('../../utils/http', () => ({ default: { get: vi.fn(), post: vi.fn(), delete: vi.fn() } }))
vi.mock('../../stores/providerStore', () => ({ useProviderStore: () => ({ activeProviderId: 'ollama' }) }))
import http from '../../utils/http'
import ResearchTab from '../ResearchTab.vue'
import ResearchPaperPanel from '../ResearchPaperPanel.vue'
import { useUiStore } from '../../stores/uiStore'

let wrapper

beforeEach(() => {
  setActivePinia(createPinia())
  http.get.mockReset()
  http.post.mockReset()
  http.delete.mockReset()
  HTMLDialogElement.prototype.showModal = function () { this.open = true }
  HTMLDialogElement.prototype.close = function () { this.open = false; this.dispatchEvent(new Event('close')) }
})

afterEach(() => {
  wrapper?.unmount()
  wrapper = null
})

describe('Library hardening: title renaming, presets, R&D reports & failure recovery', () => {
  it('offers "Rename from titles" on a document-only collection and defaults the modal to {title}', async () => {
    const docs = [
      {
        document_id: 'n1', filename: 'doc_001.md', title: 'Coolant Chemistry Procedure',
        title_filename: 'Coolant Chemistry Procedure.md', suggested_filename: null,
        authors: [], analyzed: true, form: 'document', uploaded: '2026-12-01', missing: [],
      },
      {
        document_id: 'n2', filename: 'doc_002.md', title: 'Primary Pump Maintenance',
        title_filename: 'Primary Pump Maintenance.md', suggested_filename: null,
        authors: [], analyzed: true, form: 'document', uploaded: '2026-12-02', missing: [],
      },
    ]
    http.get.mockImplementation(async (url) => {
      if (url.startsWith('/api/research/papers')) {
        return {
          data: {
            papers: docs,
            stats: { forms: { paper: 0, book: 0, document: 2 }, links: 1 },
            capabilities: {},
            can_write: true,
            naming: { default_pattern: '{year} - {authors} - {title}', fields: ['title', 'report_number'] },
          },
        }
      }
      if (url.startsWith('/api/research/jobs')) return { data: { jobs: [] } }
      return { data: { items: [], questions: [] } }
    })
    http.post.mockImplementation(async (url, body) => {
      if (url.startsWith('/api/research/rename')) {
        return {
          data: {
            renamed: (body.document_ids || []).map((id) => {
              const d = docs.find(x => x.document_id === id)
              return { document_id: id, previous_filename: d.filename, filename: d.title_filename }
            }),
            skipped: [],
          },
        }
      }
      return { data: {} }
    })

    wrapper = mount(ResearchTab, {
      global: { stubs: { ResearchPaperPanel: true, ResearchReviews: true, ResearchWriting: true, ResearchMap: true } },
      attachTo: document.body,
    })
    await flushPromises()

    const renameBtn = wrapper.get('[data-testid="rename-sources-button"]')
    expect(renameBtn.text()).toContain('Rename from titles (2)')
    await renameBtn.trigger('click')
    await flushPromises()

    const dryCall = http.post.mock.calls.find(([url]) => url.startsWith('/api/research/rename'))
    expect(dryCall[1]).toMatchObject({ pattern: '{title}', dry_run: true })
    expect(wrapper.get('[data-testid="rename-ready"]').findAll('input[type="checkbox"]').every(i => i.element.checked)).toBe(true)
  })

  it('switches naming pattern immediately when a preset button is clicked', async () => {
    const papers = [
      {
        document_id: 'r1', filename: 'ML052580075.pdf', title: 'Fire PRA Methodology',
        kind: 'report', report_number: 'NUREG/CR-6850', revision: 'Rev. 2',
        suggested_filename: '2005 - NRC - Fire PRA Methodology.pdf',
        title_filename: 'Fire PRA Methodology.pdf', rename_ready: true,
        authors: [], year: 2005, details: { organization: 'U.S. Nuclear Regulatory Commission', report_number: 'NUREG/CR-6850' },
        analyzed: true, form: 'paper', uploaded: '2026-12-01', missing: [],
      },
    ]
    http.get.mockImplementation(async (url) => {
      if (url.startsWith('/api/research/papers')) {
        return {
          data: {
            papers, stats: { forms: { paper: 1, book: 0, document: 0 } }, capabilities: {}, can_write: true,
            naming: { default_pattern: '{year} - {authors} - {title}', fields: ['year', 'authors', 'title', 'report_number'] },
          },
        }
      }
      if (url.startsWith('/api/research/jobs')) return { data: { jobs: [] } }
      return { data: { items: [], questions: [] } }
    })
    http.post.mockImplementation(async (url, body) => {
      if (url.startsWith('/api/research/rename')) {
        const name = body.pattern === '{report_number} - {title}'
          ? 'NUREG-CR-6850 - Fire PRA Methodology.pdf'
          : '2005 - NRC - Fire PRA Methodology.pdf'
        return { data: { renamed: [{ document_id: 'r1', previous_filename: 'ML052580075.pdf', filename: name }], skipped: [] } }
      }
      return { data: {} }
    })

    wrapper = mount(ResearchTab, {
      global: { stubs: { ResearchPaperPanel: true, ResearchReviews: true, ResearchWriting: true, ResearchMap: true } },
      attachTo: document.body,
    })
    await flushPromises()

    expect(wrapper.get('[data-testid="row-report-number"]').text()).toBe('NUREG/CR-6850')
    await wrapper.get('[data-testid="rename-sources-button"]').trigger('click')
    await flushPromises()

    await wrapper.get('[data-testid="rename-preset-report"]').trigger('click')
    await flushPromises()

    const calls = http.post.mock.calls.filter(([url]) => url.startsWith('/api/research/rename'))
    expect(calls[calls.length - 1][1]).toMatchObject({ pattern: '{report_number} - {title}', dry_run: true })
    expect(wrapper.get('[data-testid="rename-ready"]').text()).toContain('NUREG-CR-6850 - Fire PRA Methodology.pdf')
  })

  it('surfaces failed analysis jobs with Retry failed and Dismiss actions', async () => {
    const papers = [
      { document_id: 'd1', filename: 'ok.pdf', title: 'OK', analyzed: true, form: 'paper', missing: [] },
      { document_id: 'd2', filename: 'broken.pdf', title: null, analyzed: false, form: 'paper', missing: [] },
    ]
    const failedJob = {
      job_id: 'j-err', kind: 'analyze', status: 'done_with_errors', finished: true,
      total: 2, done: 1, failed: 1,
      errors: [{ document_id: 'd2', filename: 'broken.pdf', error: 'Corrupt PDF xref' }],
    }
    http.get.mockImplementation(async (url) => {
      if (url.startsWith('/api/research/papers')) {
        return { data: { papers, stats: { forms: { paper: 2, book: 0, document: 0 } }, capabilities: {}, can_write: true } }
      }
      if (url.startsWith('/api/research/jobs')) return { data: { jobs: [failedJob] } }
      return { data: { items: [], questions: [] } }
    })
    http.delete.mockResolvedValue({ data: { removed: 'j-err' } })
    http.post.mockResolvedValue({ data: { job: { job_id: 'j-retry', kind: 'analyze', status: 'running', finished: false, total: 1, done: 0, failed: 0 } } })

    wrapper = mount(ResearchTab, {
      global: { stubs: { ResearchPaperPanel: true, ResearchReviews: true, ResearchWriting: true, ResearchMap: true } },
      attachTo: document.body,
    })
    await flushPromises()

    const banner = wrapper.get('[data-testid="analysis-errors-banner"]')
    expect(banner.text()).toContain('Analysis had trouble reading 1 source')
    expect(banner.text()).toContain('broken.pdf')

    await wrapper.get('[data-testid="retry-failed-analysis"]').trigger('click')
    await flushPromises()

    const analyzeCall = http.post.mock.calls.find(([url]) => url.startsWith('/api/research/analyze'))
    expect(analyzeCall[1]).toMatchObject({ only_new: false, document_ids: ['d2'] })
  })

  it('filters mixed R&D libraries by source type and report number', async () => {
    const papers = [
      {
        document_id: 'r1', filename: 'nureg.pdf', title: 'Fire PRA Methodology', kind: 'report',
        report_number: 'NUREG/CR-6850', revision: 'Rev. 2', analyzed: true, form: 'paper', missing: [],
      },
      {
        document_id: 'a1', filename: 'paper.pdf', title: 'Attention Is All You Need', kind: 'article',
        analyzed: true, form: 'paper', missing: [],
      },
    ]
    http.get.mockImplementation(async (url) => {
      if (url.startsWith('/api/research/papers')) {
        return { data: { papers, stats: { forms: { paper: 2, book: 0, document: 0 } }, capabilities: {}, can_write: true } }
      }
      if (url.startsWith('/api/research/jobs')) return { data: { jobs: [] } }
      return { data: { items: [], questions: [] } }
    })

    wrapper = mount(ResearchTab, {
      global: { stubs: { ResearchPaperPanel: true, ResearchReviews: true, ResearchWriting: true, ResearchMap: true } },
      attachTo: document.body,
    })
    await flushPromises()

    const kindSelect = wrapper.get('[data-testid="kind-filter"]')
    await kindSelect.setValue('report')
    expect(wrapper.get('[data-testid="research-paper-list"]').findAll('li')).toHaveLength(1)
    expect(wrapper.get('[data-testid="research-paper-list"]').text()).toContain('NUREG/CR-6850')

    await kindSelect.setValue('')
    await wrapper.get('input[aria-label="Filter sources"]').setValue('6850')
    expect(wrapper.get('[data-testid="research-paper-list"]').findAll('li')).toHaveLength(1)
  })
})

describe('ResearchPaperPanel hardening: title rename, sidebar sync & stale-response guard', () => {
  it('offers 1-click Rename to title even when rename_ready is false and notifies SourcesSidebar', async () => {
    http.get.mockResolvedValue({
      data: {
        document_id: 'r1', filename: 'ML052580075.pdf', title: 'Fire PRA Methodology',
        kind: 'report', report_number: 'NUREG/CR-6850', revision: 'Rev. 2',
        suggested_filename: '2005 - Fire PRA Methodology.pdf',
        title_filename: 'Fire PRA Methodology.pdf',
        rename_ready: false, needs_checking: { authors: 'needs checking' },
        authors: [], analyzed: true, form: 'paper',
        reference_list: [], link_list: [], cited_by_list: [], screenings: [], reviews: [],
        provenance: {}, details: { report_number: 'NUREG/CR-6850', revision: 'Rev. 2' }, missing: [],
        capabilities: {}, can_write: true,
      },
    })
    http.post.mockResolvedValue({ data: { document_id: 'r1', filename: 'Fire PRA Methodology.pdf' } })

    wrapper = mount(ResearchPaperPanel, {
      props: { documentId: 'r1', collectionId: 'c1' },
      global: { stubs: { ResearchEvidence: true, ResearchBrief: true, ResearchCitePanel: true, SourceLinks: true } },
    })
    await flushPromises()

    expect(wrapper.get('[data-testid="paper-report-number"]').text()).toContain('NUREG/CR-6850')
    expect(wrapper.get('[data-testid="paper-revision"]').text()).toBe('Rev. 2')
    expect(wrapper.get('[data-testid="paper-open-original"]').exists()).toBe(true)

    const ui = useUiStore()
    const beforeVersion = ui.sourcesVersion
    await wrapper.get('[data-testid="rename-to-title"]').trigger('click')
    await flushPromises()

    expect(http.post).toHaveBeenCalledWith(
      expect.stringContaining('/api/research/papers/r1/rename'),
      { filename: 'Fire PRA Methodology.pdf' },
    )
    expect(ui.sourcesVersion).toBe(beforeVersion + 1)
  })

  it('ignores stale out-of-order paper responses when switching documents quickly', async () => {
    let resolveFirst
    const firstPromise = new Promise((resolve) => { resolveFirst = resolve })
    http.get.mockImplementation((url) => {
      if (url.includes('/papers/d1?')) return firstPromise
      return Promise.resolve({
        data: {
          document_id: 'd2', filename: 'second.pdf', title: 'Second Source',
          authors: [], analyzed: true, form: 'paper',
          reference_list: [], link_list: [], cited_by_list: [], screenings: [], reviews: [],
          provenance: {}, details: {}, missing: [], capabilities: {}, can_write: true,
        },
      })
    })

    wrapper = mount(ResearchPaperPanel, {
      props: { documentId: 'd1', collectionId: 'c1' },
      global: { stubs: { ResearchEvidence: true, ResearchBrief: true, ResearchCitePanel: true, SourceLinks: true } },
    })
    await wrapper.setProps({ documentId: 'd2' })
    await flushPromises()
    expect(wrapper.text()).toContain('Second Source')

    // Late response for d1 arrives after d2 is already open — must be ignored.
    resolveFirst({
      data: {
        document_id: 'd1', filename: 'first.pdf', title: 'Stale First Source',
        authors: [], analyzed: true, form: 'paper',
        reference_list: [], link_list: [], cited_by_list: [], screenings: [], reviews: [],
        provenance: {}, details: {}, missing: [], capabilities: {}, can_write: true,
      },
    })
    await flushPromises()
    expect(wrapper.text()).toContain('Second Source')
    expect(wrapper.text()).not.toContain('Stale First Source')
  })
})
