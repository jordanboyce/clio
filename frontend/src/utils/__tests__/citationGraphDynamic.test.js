import { describe, expect, it } from 'vitest'
import {
  connections,
  exportGraphJson,
  exportGraphMermaid,
  exportGraphMl,
  filterByYear,
  mapInsights,
  nodeRole,
  nodesInGroup,
  projectNetworkGraph,
  shortestPath,
} from '../citationGraph.js'

describe('projectNetworkGraph', () => {
  const entitiesNetwork = {
    nodes: [
      { id: 'c1', label: 'molten salt', community: 0, pagerank: 0.4, betweenness: 0.5, degree: 2, sources: [{ document_id: 'd1', title: 'Salt Loop' }] },
      { id: 'c2', label: 'heat exchanger', community: 1, pagerank: 0.3, betweenness: 0.1, degree: 1 },
      { id: 'c3', label: 'corrosion', community: 0, pagerank: 0.2, betweenness: 0.0, degree: 1 },
    ],
    edges: [
      { source: 'c1', target: 'c2', weight: 3, sources: [{ document_id: 'd1', title: 'Salt Loop' }] },
      { source: 'c1', target: 'c3', weight: 1 },
      { source: 'c1', target: 'missing', weight: 5 },
      { source: 'c2', target: 'c2', weight: 2 },
    ],
    brokers: [{ id: 'c1', betweenness: 0.5 }],
    key_nodes: [{ id: 'c2', sentence: 'Appears in thermal specs.', sources: [{ document_id: 'd2', title: 'Thermal Spec' }] }],
  }

  it('projects concept/people payloads into ForceGraph nodes, edges, and degrees', () => {
    const projected = projectNetworkGraph(entitiesNetwork, 'concepts')
    expect(projected.nodes).toHaveLength(3)
    expect(projected.edges).toHaveLength(2)
    expect(projected.degree).toEqual({ c1: 2, c2: 1, c3: 1 })
    expect(projected.nodes[0]).toMatchObject({ id: 'c1', type: 'concepts', is_broker: true, source_count: 1 })
    expect(projected.nodes[1]).toMatchObject({ id: 'c2', sentence: 'Appears in thermal specs.', source_count: 1 })
    expect(projected.edges[0].says).toBe('co-occurs with')

    const people = projectNetworkGraph(entitiesNetwork, 'people')
    expect(people.edges[0].says).toBe('co-authored with')
  })

  it('returns an empty graph on missing or empty input', () => {
    expect(projectNetworkGraph(null)).toEqual({ nodes: [], edges: [], degree: {} })
    expect(projectNetworkGraph({ nodes: [] })).toEqual({ nodes: [], edges: [], degree: {} })
  })
})

describe('shortestPath', () => {
  const edges = [
    { source: 'a', target: 'b', kind: 'citation', says: 'cites' },
    { source: 'c', target: 'b', kind: 'link', says: 'implements' },
    { source: 'c', target: 'd', kind: 'citation' },
    { source: 'x', target: 'y', kind: 'citation' },
  ]

  it('finds the shortest undirected hop chain and tracks hop directions', () => {
    const path = shortestPath('a', 'd', edges)
    expect(path.nodeIds).toEqual(['a', 'b', 'c', 'd'])
    expect(path.steps).toHaveLength(3)
    expect(path.steps[0]).toMatchObject({ from: 'a', to: 'b', direction: 'out', says: 'cites' })
    expect(path.steps[1]).toMatchObject({ from: 'b', to: 'c', direction: 'in', says: 'implements' })
    expect(path.steps[2]).toMatchObject({ from: 'c', to: 'd', direction: 'out', says: 'cites' })
    expect(path.edgeKeys.has('a->b')).toBe(true)
    expect(path.edgeKeys.has('b->c')).toBe(true)
  })

  it('returns null for disconnected or identical nodes', () => {
    expect(shortestPath('a', 'x', edges)).toBeNull()
    expect(shortestPath('a', 'a', edges)).toBeNull()
    expect(shortestPath(null, 'b', edges)).toBeNull()
  })
})

describe('filterByYear', () => {
  const shown = {
    nodes: [
      { id: 'd1', year: 2018 },
      { id: 'd2', year: 2021 },
      { id: 'd3', year: 2024 },
      { id: 'undated' },
    ],
    edges: [
      { source: 'd1', target: 'd2' },
      { source: 'd2', target: 'd3' },
      { source: 'd1', target: 'undated' },
    ],
  }

  it('keeps nodes published up to maxYear plus undated nodes, pruning later edges', () => {
    const filtered = filterByYear(shown, 2021)
    expect(filtered.nodes.map(n => n.id)).toEqual(['d1', 'd2', 'undated'])
    expect(filtered.edges).toHaveLength(2)
    expect(filtered.degree).toEqual({ d1: 2, d2: 1, undated: 1 })
  })
})

describe('nodesInGroup', () => {
  const nodes = [
    { id: 'a', type: 'paper' },
    { id: 'b', type: 'paper' },
    { id: 'c', type: 'external', in_collection: false },
  ]

  it('returns the set of node ids matching a legend group', () => {
    const comm = { a: 0, b: 1 }
    expect([...nodesInGroup(nodes, 'community-0', 'community', {}, comm)]).toEqual(['a'])
    expect([...nodesInGroup(nodes, 'article', 'type')]).toEqual(['a', 'b'])
    expect(nodesInGroup(nodes, null, 'type')).toBeNull()
  })
})

describe('graph view exporters', () => {
  const shown = {
    nodes: [
      { id: 'n1', label: 'Reactor <Core> & "Loop"', type: 'paper', year: 2023, community: 0 },
      { id: 'n2', label: 'Safety Guide', type: 'paper', year: 2022, community: 1 },
    ],
    edges: [
      { source: 'n1', target: 'n2', kind: 'link', says: 'governs' },
    ],
    degree: { n1: 1, n2: 1 },
  }

  it('serializes JSON, valid XML-escaped GraphML, and Mermaid', () => {
    const parsed = JSON.parse(exportGraphJson(shown, { lens: 'sources' }))
    expect(parsed.lens).toBe('sources')
    expect(parsed.nodes).toHaveLength(2)
    expect(parsed.edges[0]).toMatchObject({ source: 'n1', target: 'n2', says: 'governs' })

    const xml = exportGraphMl(shown, { directed: true })
    expect(xml).toContain('<graph id="clio_map" edgedefault="directed">')
    expect(xml).toContain('Reactor &lt;Core&gt; &amp; &quot;Loop&quot;')
    expect(xml).toContain('<data key="e_says">governs</data>')

    const mmd = exportGraphMermaid(shown)
    expect(mmd).toContain('graph LR')
    expect(mmd).toContain('n0 -->|governs| n1')
  })
})

describe('supersede edges in connections, insights, and role copy', () => {
  const shown = {
    nodes: [
      { id: 'v1', type: 'paper', form: 'document', label: 'Policy v1', superseded_by: 'v2', superseded_by_filename: 'Policy v2' },
      { id: 'v2', type: 'paper', form: 'document', label: 'Policy v2' },
      { id: 'sop', type: 'paper', form: 'document', label: 'Checkout SOP' },
    ],
    edges: [
      { source: 'v1', target: 'v2', kind: 'supersede', says: 'replaced by', reason: 'Updated limits' },
      { source: 'sop', target: 'v1', kind: 'link', says: 'links to' },
    ],
  }

  it('routes supersede edges to replacedBy and replaces rather than citations', () => {
    const v1Links = connections('v1', shown)
    expect(v1Links.replacedBy.map(r => r.node.id)).toEqual(['v2'])
    expect(v1Links.cites).toEqual([])
    expect(v1Links.linkedFrom.map(r => r.node.id)).toEqual(['sop'])

    const v2Links = connections('v2', shown)
    expect(v2Links.replaces.map(r => r.node.id)).toEqual(['v1'])
    expect(v2Links.citedBy).toEqual([])
  })

  it('tracks supersedeLinks separately in mapInsights and flags stale references in nodeRole', () => {
    const insights = mapInsights(shown)
    expect(insights.supersedeLinks).toBe(1)
    expect(insights.citationLinks).toBe(0)
    expect(insights.documentLinks).toBe(1)
    expect(insights.orphans).toBe(0)

    const v1Role = nodeRole(shown.nodes[0], { links: connections('v1', shown), shown })
    expect(v1Role.some(r => r.key === 'replaced-by' && r.text.includes('Policy v2'))).toBe(true)
    expect(v1Role.find(r => r.key === 'replaced-by').detail).toContain('Still referenced')

    const v2Role = nodeRole(shown.nodes[1], { links: connections('v2', shown), shown })
    expect(v2Role.some(r => r.key === 'replaces')).toBe(true)
    expect(v2Role.some(r => r.key === 'alone')).toBe(false)
  })
})
