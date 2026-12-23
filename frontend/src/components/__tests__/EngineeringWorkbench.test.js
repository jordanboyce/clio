import { describe, it, expect, vi, beforeEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import EngineeringWorkbench from '../workbench/EngineeringWorkbench.vue'
import { parseWorkbenchPath, workbenchPath } from '../../utils/route'

vi.mock('../../utils/workbenchApi', () => ({
  workbenchApi: {
    projects: vi.fn(),
    entities: vi.fn(),
    entityBasis: vi.fn(),
    proposeBasis: vi.fn(),
    verifyTrace: vi.fn(),
    verifyAuditChain: vi.fn(),
    revisionDiff: vi.fn(),
    entityBundleUrl: vi.fn((col, proj, id, fmt) => `/api/workbench/pra/${proj}/entities/${id}/bundle?collection_id=${col}&format=${fmt}`),
  },
}))

import { workbenchApi } from '../../utils/workbenchApi'

describe('Workbench deep-link routing helpers', () => {
  it('parses /workbench/pra/:project/event/:eventId with query params', () => {
    const parsed = parseWorkbenchPath(
      '/workbench/pra/DEMO-PWR/event/AFW-MDP-A-FS',
      '?c=nuclear&citation=cit_1234567890abcdef',
    )
    expect(parsed).toEqual({
      project: 'DEMO-PWR',
      eventId: 'AFW-MDP-A-FS',
      faultTree: null,
      collectionId: 'nuclear',
      citationId: 'cit_1234567890abcdef',
    })
  })

  it('builds canonical workbenchPath URLs', () => {
    expect(
      workbenchPath({ project: 'DEMO-PWR', eventId: 'AFW-MDP-A-FS', collectionId: 'nuclear', citationId: 'cit_abc' }),
    ).toBe('/workbench/pra/DEMO-PWR/event/AFW-MDP-A-FS?c=nuclear&citation=cit_abc')
  })
})

describe('EngineeringWorkbench 3-pane split view', () => {
  const sampleCitation = {
    citation_id: 'cit_deadbeef12345678',
    document_id: 'doc_nureg_r1',
    filename: 'NUREG-CR-6928_Rev1.pdf',
    source_format: 'pdf',
    revision_label: 'Rev 1',
    is_active_revision: true,
    doc_sha256: 'a'.repeat(64),
    classification_tier: 'PUBLIC',
    page_number: 1,
    section_path: 'Table A-1 Motor-Driven Pump Reliability Parameters',
    block_type: 'table',
    char_start: 120,
    char_end: 245,
    bbox: [{ page: 1, x0: 72, y0: 140, x1: 520, y1: 185, page_w: 612, page_h: 792 }],
    extracted_tags: ['NUREG/CR-6928', 'MOV-101A'],
    excerpt: 'AFW Motor-Driven Pump Fail to Start: Mean = 7.94E-04, Beta b=2780.',
    excerpt_sha256: 'b'.repeat(64),
  }

  beforeEach(() => {
    vi.clearAllMocks()
    workbenchApi.projects.mockResolvedValue({
      projects: [{ project_id: 'DEMO-PWR', event_count: 3, stale_entity_count: 1 }],
    })
    workbenchApi.entities.mockResolvedValue({
      entities: [
        {
          entity_id: 'pra:DEMO-PWR:BasicEvent:AFW-MDP-A-FS',
          project_id: 'DEMO-PWR',
          entity_type: 'BasicEvent',
          native_id: 'AFW-MDP-A-FS',
          description: 'AFW MOTOR-DRIVEN PUMP A FAILS TO START',
          mean_probability: 7.94e-4,
          component_tag: 'AFW-MDP-A',
          basis_status: 'STALE_BASIS_WARNING',
        },
      ],
    })
    workbenchApi.entityBasis.mockResolvedValue({
      collection_id: 'default',
      entity: {
        canonical_entity_id: 'pra:DEMO-PWR:BasicEvent:AFW-MDP-A-FS',
        project_id: 'DEMO-PWR',
        entity_type: 'BasicEvent',
        native_id: 'AFW-MDP-A-FS',
        description: 'AFW MOTOR-DRIVEN PUMP A FAILS TO START',
        mean_probability: 7.94e-4,
        mission_time_hr: 24,
        distribution_type: 'beta',
        distribution_params: { beta: 2780 },
        importance: { fv: 0.031, raw: 40.1 },
      },
      basis_summary: {
        verified_count: 0,
        under_review_count: 0,
        candidate_count: 0,
        stale_count: 1,
        status: 'STALE_BASIS_WARNING',
      },
      links: [
        {
          link_id: 'lnk_1',
          relation_type: 'PARAMETER_BASIS',
          lifecycle_state: 'SUPERSEDED_BY_DOC_UPDATE',
          confidence_score: 0.94,
          rationale: 'Matches Table A-1',
          stale_warning: {
            cited_document_id: 'doc_nureg_r1',
            cited_revision: 'Rev 1',
            superseding_doc_id: 'doc_nureg_r2',
            superseding_filename: 'NUREG-CR-6928_Rev2.pdf',
            superseding_revision: 'Rev 2',
          },
          citation: sampleCitation,
        },
      ],
      verifications: [
        {
          verification_id: 'ver_1',
          sequence_num: 1,
          new_state: 'SUPERSEDED_BY_DOC_UPDATE',
          reviewer_id: 'system:drift_detector',
          record_sha256: 'c'.repeat(64),
        },
      ],
    })
    workbenchApi.verifyAuditChain.mockResolvedValue({ valid: true, count: 1 })
    workbenchApi.verifyTrace.mockResolvedValue({ link: { lifecycle_state: 'ENGINEER_VERIFIED' } })
    workbenchApi.revisionDiff.mockResolvedValue({
      numeric_deltas: [{ from: '7.94E-04', to: '1.09E-03', summary: '7.94E-04 -> 1.09E-03' }],
      sections: [
        {
          section_path: 'Table A-1 Motor-Driven Pump Reliability Parameters',
          change_type: 'modified',
          diff_lines: ['- Mean = 7.94E-04', '+ Mean = 1.09E-03'],
        },
      ],
    })
  })

  it('renders all 3 panes, stale alert, PDF bbox overlay, export links, revision diff, and submits verification', async () => {
    const wrapper = mount(EngineeringWorkbench, {
      props: {
        collectionId: 'default',
        initialProject: 'DEMO-PWR',
        initialEventId: 'AFW-MDP-A-FS',
      },
    })
    await flushPromises()

    expect(wrapper.find('[data-testid="workbench-entity-tree"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="workbench-center-pane"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="workbench-evidence-viewer"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="workbench-stale-alert"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="evidence-bbox-highlight"]').exists()).toBe(true)
    expect(wrapper.find('[data-testid="evidence-doc-hash"]').text()).toContain('aaaaaaaaaaaa')
    expect(wrapper.find('[data-testid="workbench-audit-chain-badge"]').text()).toContain('OK (1)')
    expect(wrapper.find('[data-testid="export-bundle-pdf"]').attributes('href')).toContain('format=pdf')
    expect(wrapper.find('[data-testid="export-bundle-json"]').attributes('href')).toContain('format=json')

    // Expand inline Compare revisions disclosure
    const diffDetails = wrapper.find('[data-testid="revision-diff-disclosure-lnk_1"]')
    expect(diffDetails.exists()).toBe(true)
    diffDetails.element.open = true
    await diffDetails.trigger('toggle')
    await flushPromises()
    expect(workbenchApi.revisionDiff).toHaveBeenCalledWith('default', {
      fromDocId: 'doc_nureg_r1',
      toDocId: 'doc_nureg_r2',
    })
    expect(wrapper.find('[data-testid="revision-numeric-delta"]').text()).toContain('7.94E-04')

    // Open verify form and submit engineering rationale
    await wrapper.find(`[data-testid="verify-open-${sampleCitation.citation_id}"]`).trigger('click')
    await wrapper.find('[data-testid="verify-rationale-input"]').setValue('Verified against Table A-1.')
    await wrapper.find('form').trigger('submit')
    await flushPromises()

    expect(workbenchApi.verifyTrace).toHaveBeenCalledWith(
      expect.objectContaining({
        entityId: 'pra:DEMO-PWR:BasicEvent:AFW-MDP-A-FS',
        citationId: sampleCitation.citation_id,
        targetState: 'ENGINEER_VERIFIED',
        rationale: 'Verified against Table A-1.',
      }),
    )
  })
})
