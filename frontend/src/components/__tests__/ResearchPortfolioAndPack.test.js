import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { flushPromises, mount } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'

vi.mock('../../utils/http', () => ({
  default: {
    get: vi.fn(),
    post: vi.fn(),
    put: vi.fn(),
    patch: vi.fn(),
    delete: vi.fn(),
  },
}))

import http from '../../utils/http'
import ResearchPortfolioPanel from '../ResearchPortfolioPanel.vue'
import ExportCollectionModal from '../ExportCollectionModal.vue'
import { useCollectionStore } from '../../stores/collectionStore'

const SAMPLE_OVERVIEW = {
  collection_id: 'lwrs-col',
  taxonomy: {
    taxonomy_id: 'lwrs_plant_optimization',
    name: 'DOE LWRS Plant Optimization Pathway',
    research_pillars: [
      { id: 'Data Architecture & Analytics', label: 'Data Architecture & Analytics' },
      { id: 'Integrated Operations', label: 'Integrated Operations' },
    ],
    plant_functions: ['Operations', 'Maintenance', 'Engineering', 'Compliance'],
    transformation_horizons: [
      { id: 'NEAR_TERM', label: 'Near-Term (Now)' },
      { id: 'HORIZON_2028', label: '2028 Target State' },
      { id: 'HORIZON_2035', label: '2035 Target State' },
    ],
    milestone_statuses: ['PLANNED', 'IN_PROGRESS', 'PILOTED', 'PUBLISHED'],
    personas: [
      { id: 'UTILITY_EXECUTIVE', label: 'Utility Executive / Business Case', short_label: 'Executive ROI' },
      { id: 'PLANT_ENGINEER', label: 'Plant / PRA / I&C Engineer', short_label: 'Plant Engineer' },
      { id: 'REGULATORY_REVIEWER', label: 'Licensing & Regulatory Reviewer', short_label: 'Regulatory / Licensing' },
    ],
  },
  milestones: [
    {
      milestone_id: 'ms_rounds',
      title: 'Automated Operator Rounds Pilot',
      report_number: 'INL/RPT-24-77001',
      fiscal_year: 2024,
      status: 'PUBLISHED',
      transformation_horizon: 'NEAR_TERM',
      research_pillar: 'Data Architecture & Analytics',
      plant_function: 'Operations',
      trl_level: 7,
      utility_partners: ['Constellation Energy'],
      pi_authors: ['Dr. Jane Rivera'],
      access_tier: 'PUBLIC_RELEASED',
      internal_notes: 'Internal host calibration log.',
      internal_document_ids: ['doc_int'],
      public_summary: 'Wireless sensors reduced manual operator rounds by 35%.',
      public_summary_approved: false,
      consortium_available: true,
      deliverables: [],
      value_metrics: [
        {
          metric_id: 'met_1',
          label: 'Annual O&M Savings',
          value_display: '$1.8M/yr',
          citation_span_id: 'cit_aaaaaaaaaaaaaaaa',
          access_tier: 'PUBLIC_RELEASED',
        },
      ],
      persona_briefs: [
        {
          brief_id: 'brf_exec',
          persona: 'UTILITY_EXECUTIVE',
          headline: 'Executive ROI Brief: Automated Operator Rounds',
          summary_markdown: '- Saves $1.8M/yr.',
          verification_status: 'ENGINEER_VERIFIED',
          claims: [
            {
              claim_id: 'c1',
              text: 'Saves $1.8M/yr in O&M.',
              citation_span_ids: ['cit_aaaaaaaaaaaaaaaa'],
              trust_badge: 'VERIFIED_CLAIM_LOCKED',
            },
          ],
        },
        {
          brief_id: 'brf_eng',
          persona: 'PLANT_ENGINEER',
          headline: 'Plant Engineer Brief: Sensor Telemetry Architecture',
          summary_markdown: '- Streams vibration diagnostics.',
          verification_status: 'DRAFT_AI_PROPOSED',
          claims: [
            {
              claim_id: 'c2',
              text: 'Wireless sensors feed continuous vibration diagnostics.',
              citation_span_ids: ['cit_aaaaaaaaaaaaaaaa'],
              trust_badge: 'GROUNDED_UNVERIFIED',
            },
          ],
        },
      ],
    },
  ],
  graph_edges: [
    {
      edge_id: 'edg_1',
      source_milestone_id: 'ms_rounds',
      target_milestone_id: 'ms_rounds',
      edge_type: 'ENABLES_HORIZON',
      rationale: 'Feeds 2028 target architecture.',
      citation_span_ids: ['cit_aaaaaaaaaaaaaaaa'],
      access_tier: 'PUBLIC_RELEASED',
      verification_status: 'ENGINEER_VERIFIED',
    },
  ],
  capability_matrix: [
    {
      entry_id: 'cap_gap',
      plant_problem: 'LLM Governance for Engineering Procedures',
      plant_function: 'Compliance',
      research_pillar: 'Integrated Operations',
      milestone_id: null,
      pilot_sites: [],
      maturity_stage: 'RESEARCH_GAP',
      trl_level: null,
      open_gaps: ['No published milestone addresses this yet.'],
    },
  ],
  documents: [
    {
      document_id: 'doc_pub',
      filename: 'INL_RPT_24_77001.pdf',
      num_chunks: 12,
      access_tier: 'PUBLIC_RELEASED',
      effective_access_tier: 'PUBLIC_RELEASED',
    },
    {
      document_id: 'doc_int',
      filename: 'internal_draft.txt',
      num_chunks: 5,
      access_tier: 'LAB_INTERNAL',
      effective_access_tier: 'LAB_INTERNAL',
    },
  ],
  citation_spans: [
    { citation_id: 'cit_aaaaaaaaaaaaaaaa', document_id: 'doc_pub', page_number: 1, snippet: 'Saves $1.8M/yr.' },
  ],
}

let wrapper

beforeEach(() => {
  setActivePinia(createPinia())
  vi.clearAllMocks()
  HTMLDialogElement.prototype.showModal = function () { this.open = true }
  HTMLDialogElement.prototype.close = function () { this.open = false; this.dispatchEvent(new Event('close')) }
})

afterEach(() => {
  wrapper?.unmount()
  wrapper = null
})

describe('ResearchPortfolioPanel', () => {
  it('renders milestones, swaps persona briefs instantly, approves public summary, and updates access tiers', async () => {
    const colStore = useCollectionStore()
    colStore.collections = [{ id: 'lwrs-col', name: 'LWRS Plant Optimization' }]
    colStore.currentCollectionId = 'lwrs-col'

    http.get.mockResolvedValue({ data: SAMPLE_OVERVIEW })
    http.post.mockResolvedValue({ data: { ok: true, count: 1 } })
    http.patch.mockResolvedValue({ data: { document_id: 'doc_int', access_tier: 'OUO_CUI' } })

    wrapper = mount(ResearchPortfolioPanel, {
      props: { collectionId: 'lwrs-col', canWrite: true },
      attachTo: document.body,
    })
    await flushPromises()

    expect(wrapper.get('[data-testid="portfolio-taxonomy-badge"]').text()).toContain('DOE LWRS Plant Optimization Pathway')
    expect(wrapper.get('[data-testid="kpi-milestones"]').text()).toBe('1')
    expect(wrapper.get('[data-testid="kpi-verified-briefs"]').text()).toBe('1')

    // Default persona lens shows Executive ROI brief
    expect(wrapper.get('[data-testid="persona-brief-ms_rounds"]').text()).toContain('Executive ROI Brief')

    // Switching persona lens to Plant Engineer swaps brief immediately with zero network call
    await wrapper.get('[data-testid="persona-btn-PLANT_ENGINEER"]').trigger('click')
    expect(wrapper.get('[data-testid="persona-brief-ms_rounds"]').text()).toContain('Sensor Telemetry Architecture')
    expect(wrapper.find('[data-testid="verify-brief-brf_eng"]').exists()).toBe(true)

    // Verify brief calls backend verify endpoint
    await wrapper.get('[data-testid="verify-brief-brf_eng"]').trigger('click')
    await flushPromises()
    expect(http.post).toHaveBeenCalledWith(
      '/api/portfolio/lwrs-col/briefs/brf_eng/verify',
      { target_state: 'ENGINEER_VERIFIED' },
    )

    // Approve public summary calls dual-tier approval endpoint
    await wrapper.get('[data-testid="approve-public-ms_rounds"]').trigger('click')
    await flushPromises()
    expect(http.post).toHaveBeenCalledWith(
      '/api/portfolio/lwrs-col/milestones/ms_rounds/approve-public',
      {},
    )

    // Switch to Capability Matrix tab and see RESEARCH_GAP highlighted
    await wrapper.get('[data-testid="subtab-matrix"]').trigger('click')
    expect(wrapper.get('[data-testid="portfolio-matrix-view"]').text()).toContain('RESEARCH_GAP')

    // Switch to Document Access Tiers tab and update tier
    await wrapper.get('[data-testid="subtab-tiers"]').trigger('click')
    const sel = wrapper.get('[data-testid="doc-tier-select-doc_int"]')
    await sel.setValue('OUO_CUI')
    await flushPromises()
    expect(http.patch).toHaveBeenCalledWith(
      '/api/portfolio/lwrs-col/documents/doc_int/access-tier',
      { access_tier: 'OUO_CUI' },
    )
  })
})

describe('ExportCollectionModal (.clio-pack ceiling-gated tab)', () => {
  it('loads ceiling preview, re-queries on ceiling change, and displays Leakage Pre-Flight 409 findings', async () => {
    http.get.mockImplementation(async (url, opts) => {
      if (url.includes('/export/pack/preview')) {
        const ceiling = opts?.params?.ceiling || 'PUBLIC_RELEASED'
        return {
          data: {
            ceiling,
            documents_included: ceiling === 'PUBLIC_RELEASED' ? 2 : 3,
            documents_excluded: ceiling === 'PUBLIC_RELEASED' ? 4 : 3,
            chunks_included: ceiling === 'PUBLIC_RELEASED' ? 20 : 35,
            chunks_excluded: ceiling === 'PUBLIC_RELEASED' ? 15 : 0,
            milestones_included: 2,
            milestones_excluded: 1,
            verified_briefs: 3,
            draft_briefs: 1,
            tier_breakdown: { PUBLIC_RELEASED: 2, LAB_INTERNAL: 1, OUO_CUI: 3 },
            embedding: { label: 'bge-small-en-v1.5', recorded: true },
            warnings: ['1 dual-tier milestone lacks an approved public summary.'],
          },
        }
      }
      return { data: {} }
    })

    wrapper = mount(ExportCollectionModal, { attachTo: document.body })
    await wrapper.vm.open({ id: 'lwrs-col', name: 'LWRS Plant Optimization' }, { mode: 'pack' })
    await flushPromises()

    expect(wrapper.get('[data-testid="pack-preview-summary"]').text()).toContain('2 sources included')
    expect(wrapper.get('[data-testid="pack-preview-summary"]').text()).toContain('4 excluded above ceiling')

    // Switching ceiling to LAB_INTERNAL refreshes preview
    await wrapper.get('[data-testid="pack-ceiling-select"]').setValue('LAB_INTERNAL')
    await flushPromises()
    expect(wrapper.get('[data-testid="pack-preview-summary"]').text()).toContain('3 sources included')

    // Simulate a 409 Leakage Pre-Flight failure and verify findings render inline
    http.post.mockResolvedValueOnce({
      status: 409,
      data: {
        text: async () => JSON.stringify({
          detail: {
            message: 'Leakage Pre-Flight Check FAILED (1 violation)',
            findings: [
              { rule: 'banner.ouo', where: 'research_milestones.public_summary', detail: 'Contains OFFICIAL USE ONLY' },
            ],
          },
        }),
      },
    })

    await wrapper.get('[data-testid="pack-download"]').trigger('click')
    await flushPromises()

    const errBox = wrapper.get('[data-testid="pack-export-error"]')
    expect(errBox.text()).toContain('Leakage Pre-Flight Check FAILED')
    expect(errBox.text()).toContain('[banner.ouo]')
  })
})
