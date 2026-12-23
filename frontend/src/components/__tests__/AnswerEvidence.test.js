import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'
import AnswerEvidence from '../AnswerEvidence.vue'
import { answerWithReferences, buildEvidencePacket, renderEvidenceMarkdown, sourceHref } from '../../utils/answerEvidence'

const source = {
  filename: 'Equipment policy.pdf', document_id: 'doc-1', page_number: 3,
  text_snippet: 'Equipment must be returned within five working days.',
  page_url: 'https://old-host.example/documents/doc-1/pdf?collection_id=operations#page=3',
}

describe('Answer evidence review', () => {
  it('opens the cited passage in place and moves keyboard focus to it', async () => {
    const wrapper = mount(AnswerEvidence, {
      props: { content: 'Return it within five days. [Source 1]', sources: [source] },
      attachTo: document.body,
    })
    expect(wrapper.get('details').element.open).toBe(false)
    await wrapper.get('button[data-source-number="1"]').trigger('click')
    expect(wrapper.get('details').element.open).toBe(true)
    expect(document.activeElement).toBe(wrapper.get('li').element)
    expect(wrapper.get('li').text()).toContain(source.text_snippet)
    expect(wrapper.get('li a').attributes('href')).toBe('/documents/doc-1/pdf?collection_id=operations#page=3')
    wrapper.unmount()
  })

  it('lists every source as a numbered chip that opens its passage', async () => {
    const sources = Array.from({ length: 10 }, (_, i) => ({
      ...source, document_id: `doc-${i + 1}`, page_number: i + 1, text_snippet: `Passage ${i + 1}`,
    }))
    const wrapper = mount(AnswerEvidence, { props: { content: 'Answer without inline citations.', sources }, attachTo: document.body })
    const strip = wrapper.get('[aria-label="Sources"]')
    const chips = strip.findAll('button[data-source-chip]')
    expect(chips).toHaveLength(8)
    expect(chips[2].text()).toContain('3')
    expect(chips[2].text()).toContain('p.3')
    expect(chips[2].attributes('title')).toBe('Passage 3')
    expect(strip.text()).toContain('+2 more')
    // Chips are not citations: the citation control count is untouched.
    expect(wrapper.findAll('button[data-source-number]')).toHaveLength(0)

    await chips[2].trigger('click')
    expect(wrapper.get('details').element.open).toBe(true)
    expect(document.activeElement.textContent).toContain('Passage 3')
    wrapper.unmount()
  })

  it('hides the source strip while the answer is still streaming', () => {
    const wrapper = mount(AnswerEvidence, { props: { content: 'Partial', sources: [source], streaming: true } })
    expect(wrapper.find('[aria-label="Sources"]').exists()).toBe(false)
  })

  it('does not manufacture evidence for invalid citations or code examples', () => {
    const wrapper = mount(AnswerEvidence, { props: {
      content: '[Source 8] and `[Source 1]` and [Source 1]', sources: [source],
    } })
    expect(wrapper.findAll('button[data-source-number]')).toHaveLength(1)
    expect(wrapper.get('code').text()).toBe('[Source 1]')
    expect(wrapper.text()).toContain('[Source 8]')
  })

  it('links the citation shapes models actually emit, without inventing evidence', () => {
    const sources = [source, { ...source, filename: 'Field manual.pdf', document_id: 'doc-2', page_number: 56 }]
    const html = renderEvidenceMarkdown(
      'Linked on save [Source 2: Field manual.pdf, page 56]. Both agree [Source 1, Source 2]. Unknown [Source 1, Source 9] and bare [2].',
      sources,
    )
    const root = document.createElement('div')
    root.innerHTML = html
    const buttons = [...root.querySelectorAll('button[data-source-number]')]
    expect(buttons.map(b => b.dataset.sourceNumber)).toEqual(['2', '1', '2'])
    expect(buttons[0].textContent).toBe('[Source 2]')
    expect(buttons[0].title).toBe('[Source 2: Field manual.pdf, page 56]')
    expect(root.textContent).toContain('[Source 1, Source 9]')
    expect(root.textContent).toContain('bare [2]')
  })

  it('removes executable markup and model-authored citation controls', () => {
    const html = renderEvidenceMarkdown('<img src=x onerror="alert(1)"><button data-source-number="99">Fake</button> [Source 1]', [source])
    expect(html).not.toContain('onerror')
    expect(html).not.toContain('data-source-number="99"')
    expect(html).toContain('data-source-number="1"')
    expect(sourceHref({ ...source, page_url: 'javascript:alert(1)' })).toBe('')
    expect(sourceHref({ ...source, page_url: 'https://elsewhere.example/collect' })).toBe('')
  })

  it('copies the answer with matching source numbers, excerpts, and current-host links', () => {
    const copied = answerWithReferences({ content: 'Five days. [Source 1]', sources: [source] })
    expect(copied).toContain('[Source 1] Equipment policy.pdf, page / section 3')
    expect(copied).toContain(source.text_snippet)
    expect(copied).not.toContain('old-host.example')
    expect(copied).toContain('collection_id=operations#page=3')
  })

  it('distinguishes missing document passages from verified evidence and streaming', async () => {
    const wrapper = mount(AnswerEvidence, { props: { content: 'An answer', streaming: true } })
    expect(wrapper.text()).not.toContain('No passages attached')
    await wrapper.setProps({ streaming: false })
    expect(wrapper.text()).toContain('No passages attached')
  })

  it('lists specifics no evidence holds, and only once the answer is finished', async () => {
    const uncited = [{ sentence: 'Restores take 45 minutes.', missing: ['45'] }]
    const wrapper = mount(AnswerEvidence, {
      props: { content: 'Backups run nightly [Source 1]. Restores take 45 minutes.', sources: [source], uncited, streaming: true, answer: true },
    })
    expect(wrapper.find('[data-testid="uncited-claims"]').exists()).toBe(false)
    await wrapper.setProps({ streaming: false })
    const box = wrapper.get('[data-testid="uncited-claims"]')
    expect(box.text()).toContain('Not in any retrieved passage')
    expect(box.text()).toContain('“Restores take 45 minutes.”')
    expect(box.text()).toContain('· 45')
    // It cites a source, so it is not an unsourced answer.
    expect(wrapper.find('[data-testid="answer-unsourced"]').exists()).toBe(false)
  })

  it('says what was searched under an answer that cites nothing, and opens those passages', async () => {
    const sources = [source, { ...source, document_id: 'doc-2', filename: 'Leave policy.docx' }, { ...source, page_number: 9 }]
    const wrapper = mount(AnswerEvidence, {
      props: { content: 'The documents do not say who approves loans.', sources, searched: 'Operations', answer: true },
      attachTo: document.body,
    })
    const note = wrapper.get('[data-testid="answer-unsourced"]')
    expect(note.text()).toContain('cites none of the 3 passages found in Operations')
    expect(note.text()).toContain('the closest were Equipment policy.pdf, Leave policy.docx')
    await note.get('button').trigger('click')
    expect(wrapper.get('details').element.open).toBe(true)
    wrapper.unmount()
  })

  it('keeps the unsourced note to finished chat answers that retrieved something', () => {
    const plain = { content: 'No citations here.', sources: [source] }
    expect(mount(AnswerEvidence, { props: plain }).find('[data-testid="answer-unsourced"]').exists()).toBe(false)
    expect(mount(AnswerEvidence, { props: { ...plain, answer: true, streaming: true } })
      .find('[data-testid="answer-unsourced"]').exists()).toBe(false)
    expect(mount(AnswerEvidence, { props: { ...plain, sources: [], answer: true } })
      .find('[data-testid="answer-unsourced"]').exists()).toBe(false)
  })

  it('builds a timestamped audit evidence packet with verification findings and superseded flags', async () => {
    const packet = await buildEvidencePacket({
      question: 'When must equipment be returned?',
      collection: 'AS9100 Controlled',
      message: {
        content: 'Within 12 days. [Source 1]',
        provider: 'ollama',
        model: 'llama3.3',
        answer_checks: [{ group: 0, sentence: 0, reason: 'missing_specific', missing: ['12'], sources: [1] }],
        sources: [{ ...source, classification: 'CUI', superseded_by: 'Equipment policy rev D.pdf' }],
      },
    })
    expect(packet).toContain('# Clio Audit Evidence Packet')
    expect(packet).toContain('clio.evidence-packet.v1')
    expect(packet).toContain('REVIEW REQUIRED')
    expect(packet).toContain('CUI')
    expect(packet).toContain('Equipment policy rev D.pdf')
    expect(packet).toContain(source.text_snippet)
  })

  it('glues trailing punctuation onto citation chips and drops stray space before periods', () => {
    const html = renderEvidenceMarkdown('North leads with 96 checkouts [Source 1] . Next sentence [Source 1].', [source])
    const root = document.createElement('div')
    root.innerHTML = html
    const anchors = [...root.querySelectorAll('.cite-anchor')]
    expect(anchors).toHaveLength(2)
    expect(anchors[0].textContent).toBe('[Source 1].')
    expect(anchors[1].textContent).toBe('[Source 1].')
    expect(root.textContent).not.toContain(' .')
  })

  it('shows deterministic verification status badge and suppresses default internal sensitivity pill', () => {
    const okWrapper = mount(AnswerEvidence, {
      props: {
        content: 'North leads with 96 checkouts [Source 1].',
        sources: [{ ...source, sensitivity: 'internal' }],
        answer: true,
      },
    })
    expect(okWrapper.get('[data-testid="answer-check-badge"]').text()).toContain('Specifics checked')
    expect(okWrapper.text()).not.toContain('internal')

    const flaggedWrapper = mount(AnswerEvidence, {
      props: {
        content: 'North leads with 99 checkouts [Source 1].',
        sources: [{ ...source, sensitivity: 'confidential' }],
        checks: [{ group: 0, sentence: 0, reason: 'missing_specific', missing: ['99'], sources: [1] }],
        answer: true,
      },
    })
    expect(flaggedWrapper.get('[data-testid="answer-check-badge"]').text()).toContain('1 check to review')
    expect(flaggedWrapper.text()).toContain('confidential')
  })

  it('appends a subtle inline [Unverified Synthesis] marker to uncited claims', () => {
    const wrapper = mount(AnswerEvidence, {
      props: {
        content: 'North leads with 96 checkouts [Source 1]. South recorded 420 checkouts without a source.',
        sources: [{ ...source, citation_id: 'cit_abcd1234abcd1234' }],
        uncited: [{ sentence: 'South recorded 420 checkouts without a source.', missing: ['420'] }],
        answer: true,
      },
    })
    const marker = wrapper.find('[data-testid="inline-unverified-synthesis"]')
    expect(marker.exists()).toBe(true)
    expect(marker.text()).toBe('[Unverified Synthesis]')
    const citeBtn = wrapper.find('button.cite-ref')
    expect(citeBtn.attributes('data-citation-id')).toBe('cit_abcd1234abcd1234')
  })
})
