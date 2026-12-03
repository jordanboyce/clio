import { describe, expect, it } from 'vitest'
import { mount } from '@vue/test-utils'
import SourceLinks from '../SourceLinks.vue'

const link = (over) => ({ id: 1, kind: 'link', says: 'links to', relation: null, target: 'x.md', label: null, page: 1,
  document_id: null, title: null, filename: null, reason: null, missing_file: false, ...over })

const engineer = {
  properties: { title: 'Engineer', department: 'Platform', reports_to: 'eng-manager', mentor: '[[Staff Engineer|Sam]]' },
  links_to: [
    link({ id: 1, kind: 'property', relation: 'reports_to', says: 'reports to', target: 'eng-manager', document_id: 'm1', title: 'Engineering Manager' }),
    link({ id: 2, target: 'eng-manager.md', document_id: 'm1', title: 'Engineering Manager' }),
    link({ id: 3, target: 'onboarding.md', label: 'Onboarding', missing_file: true }),
    link({ id: 4, kind: 'wiki', target: '[[Career ladder]]' }),
  ],
  linked_from_list: [
    { id: 9, document_id: 'i1', title: 'Intern', filename: 'intern.md', says: 'reports to' },
    { id: 10, document_id: 'i1', title: 'Intern', filename: 'intern.md', says: 'links to' },
  ],
}

describe('SourceLinks', () => {
  it('shows front matter, links grouped by what they say, missing files and backlinks', async () => {
    const w = mount(SourceLinks, { props: { paper: engineer } })
    const details = w.get('[data-testid="source-properties"]').text()
    expect(details).toContain('Department')
    expect(details).toContain('Reports to')
    expect(details).toContain('Staff Engineer')   // a wiki value reads as its name
    expect(details).not.toContain('[[')
    expect(details).not.toContain('Title')   // the title is the heading, not a detail

    const to = w.get('[data-testid="source-links-to"]')
    const groups = to.findAll('.text-sm')
    expect(groups[0].text()).toContain('reports to')   // relations before plain links
    expect(to.text()).toContain('Career ladder')
    expect(to.text()).toContain('not in this collection')
    expect(w.get('[data-testid="source-missing-files"]').text()).toContain('onboarding.md')

    const from = w.get('[data-testid="source-linked-from"]').text()
    expect(from).toContain('Intern')
    expect(from).toContain('reports to, links to')

    // A front-matter value that names a source opens it.
    await w.get('[data-testid="source-properties"] button').trigger('click')
    expect(w.emitted('open')[0]).toEqual(['m1'])
  })

  it('says when a source links nowhere, only when asked to', () => {
    expect(mount(SourceLinks, { props: { paper: {}, showEmpty: true } }).find('[data-testid="source-no-links"]').exists()).toBe(true)
    expect(mount(SourceLinks, { props: { paper: {} } }).find('[data-testid="source-no-links"]').exists()).toBe(false)
  })
})
