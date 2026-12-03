// The Library's links between sources: Markdown and wiki links and
// front-matter relations ("reports_to"), drawn on the map beside citations.
import { describe, expect, it } from 'vitest'
import {
  DEFAULT_SETTINGS, colorableProperties, connections, groupOf, isAsCited, mapInsights, nodeRole, propertySlots,
  sanitize, visibleGraph,
} from '../citationGraph.js'
import { activeItemId, RIBBON_ITEMS } from '../ribbon.js'
import { isDocument, propertiesLine, propertyLabel, visibleProperties } from '../researchApi.js'

const doc = (id, properties = {}) => ({ id, document_id: id, type: 'paper', form: 'document', title: id, properties })
const graph = {
  nodes: [
    doc('eng', { department: 'Platform', level: 'M2' }),
    doc('dev', { department: 'Platform', level: 'IC3', reports_to: 'eng' }),
    doc('sec', { department: 'Security', level: 'IC3' }),
    { id: 'link:missing:onboarding-md', type: 'external', link_target: true, missing_file: true, as_written: 'onboarding.md', label: 'onboarding.md' },
    { id: 'link:named:vp-technology', type: 'external', link_target: true, named_only: true, as_written: 'VP of Technology', label: 'VP of Technology' },
    { id: 'ext:doi:10.1/x', type: 'external', title: 'A cited paper', cited_by: 1 },
  ],
  edges: [
    { source: 'dev', target: 'eng', kind: 'link', says: 'reports to', external: false },
    { source: 'sec', target: 'eng', kind: 'link', says: 'links to', external: false },
    { source: 'dev', target: 'link:missing:onboarding-md', kind: 'link', says: 'links to', external: true },
    { source: 'eng', target: 'link:named:vp-technology', kind: 'link', says: 'reports to', external: true },
    { source: 'sec', target: 'ext:doi:10.1/x', kind: 'citation', says: 'cites', external: true },
  ],
}

describe('the map with document links', () => {
  it('shows link targets and cited works under their own filters', () => {
    const all = visibleGraph(graph, { ...DEFAULT_SETTINGS })
    expect(all.nodes).toHaveLength(6)
    const noTargets = visibleGraph(graph, { ...DEFAULT_SETTINGS, showLinkTargets: false })
    expect(noTargets.nodes.map(n => n.id)).not.toContain('link:missing:onboarding-md')
    expect(noTargets.nodes.map(n => n.id)).toContain('ext:doi:10.1/x')
    const noCited = visibleGraph(graph, { ...DEFAULT_SETTINGS, showCited: false })
    expect(noCited.nodes.map(n => n.id)).toContain('link:named:vp-technology')
    expect(noCited.nodes.map(n => n.id)).not.toContain('ext:doi:10.1/x')
  })

  it('keeps the link-target filter through saved settings', () => {
    expect(sanitize({ showLinkTargets: false }).showLinkTargets).toBe(false)
    expect(sanitize({}).showLinkTargets).toBe(true)
    expect(sanitize({ colorBy: 'property', colorProperty: 'department' })).toMatchObject({ colorBy: 'property', colorProperty: 'department' })
  })

  it('splits a node\'s connections into links and citations, with what each link says', () => {
    const shown = visibleGraph(graph, DEFAULT_SETTINGS)
    const eng = connections('eng', shown)
    expect(eng.linkedFrom.map(l => [l.node.id, l.says])).toEqual([['dev', 'reports to'], ['sec', 'links to']])
    expect(eng.linksTo.map(l => l.node.id)).toEqual(['link:named:vp-technology'])
    expect(eng.cites).toEqual([])
    expect(connections('sec', shown).cites.map(l => l.node.id)).toEqual(['ext:doi:10.1/x'])
  })

  it('counts links apart from citations, and lists missing files and link hubs', () => {
    const insights = mapInsights(visibleGraph(graph, DEFAULT_SETTINGS))
    expect(insights).toMatchObject({ papers: 3, documentLinks: 4, citationLinks: 1, missingFilesTotal: 1, missingTotal: 1 })
    expect(insights.linkHubs[0]).toMatchObject({ node: { id: 'eng' }, count: 2 })
    expect(insights.missingFiles.map(r => r.node.id)).toEqual(['link:missing:onboarding-md'])
    expect(insights.missing.map(r => r.node.id)).toEqual(['ext:doi:10.1/x'])
  })

  it('describes link targets in plain words', () => {
    const shown = visibleGraph(graph, DEFAULT_SETTINGS)
    const missing = graph.nodes[3]
    const role = nodeRole(missing, { links: connections(missing.id, shown), shown })
    expect(role[0].text).toContain('“onboarding.md”')
    expect(role[0].text).toContain('no file of that name is in this collection')
    const named = graph.nodes[4]
    expect(nodeRole(named, { links: connections(named.id, shown), shown })[0].text).toContain('(reports to)')
    const lonely = doc('lonely')
    expect(nodeRole(lonely, { links: connections('lonely', shown), shown })[0].text).toBe('Links to nothing drawn here and nothing here links to it.')
    expect(isAsCited(missing)).toBe(false)
  })

  it('colours a missing file apart, and sources by a front-matter detail', () => {
    expect(groupOf(graph.nodes[3], 'type')).toBe('missing-file')
    expect(groupOf(graph.nodes[4], 'type')).toBe('cited')
    expect(colorableProperties(graph.nodes)).toEqual(['department', 'level'])
    const slots = propertySlots(graph.nodes, 'department')
    expect(slots.legend.map(r => [r.label, r.size])).toEqual([['Platform', 2], ['Security', 1]])
    expect(groupOf(graph.nodes[0], 'property', {}, null, slots)).toBe('community-0')
    expect(groupOf(graph.nodes[2], 'property', {}, null, slots)).toBe('community-1')
    expect(groupOf(graph.nodes[3], 'property', {}, null, slots)).toBe('missing-file')
  })
})

describe('front matter in the Library', () => {
  it('labels keys and leaves out the ones the record shows elsewhere', () => {
    expect(propertyLabel('reports_to')).toBe('Reports to')
    const p = { title: 'Engineer', department: 'Platform', skills: ['Go', 'SQL'], empty: '', none: [] }
    expect(visibleProperties(p)).toEqual([['department', 'Platform'], ['skills', ['Go', 'SQL']]])
    expect(propertiesLine({ properties: p })).toBe('Platform · Go, SQL')
    expect(isDocument({ form: 'document' })).toBe(true)
    expect(isDocument({ form: 'paper' })).toBe(false)
  })
})

describe('the ribbon lights one item', () => {
  const shown = RIBBON_ITEMS.filter(i => !i.hidden)
  it('lights the Library for its map when the map has no item of its own', () => {
    expect(activeItemId(shown, 'research', 'map')).toBe('research')
    expect(activeItemId(shown, 'research', 'library')).toBe('research')
  })
  it('lights the map item, and only it, when the map is on the ribbon', () => {
    const withMap = [...shown, RIBBON_ITEMS.find(i => i.id === 'graph')]
    expect(activeItemId(withMap, 'research', 'map')).toBe('graph')
  })
  it('lights nothing for a place with no item shown', () => {
    expect(activeItemId(shown, 'generate', null)).toBe(null)
  })
})
