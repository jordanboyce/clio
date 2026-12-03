// The citation graph's model: what is drawn, and the settings that shape it.
//
// The view (ResearchMap.vue) borrows the reading habits of graph tools such as
// Obsidian — dots sized by how connected they are, a live force layout,
// titles that fade in as you zoom, hover to light a source's neighbourhood —
// and adds what a research library needs: works cited but not held, and
// colour by the screening verdict for a question, so the map shows what is
// worth reading next. Everything here is plain data and functions so it can
// be tested without a canvas.

export const DEFAULT_SETTINGS = Object.freeze({
  // Filters
  search: '',
  showCited: true,        // works the sources cite that the collection lacks
  minCitations: 2,
  showLinkTargets: true,  // what links name that is not on the map: missing files, names in front matter
  showOrphans: true,      // sources with no citation or link either way
  // Groups
  colorBy: 'type',        // type | year | relevance | community | property | none
  colorProperty: '',      // the front-matter key colorBy 'property' reads
  // Display
  arrows: false,
  textFade: 1.6,          // zoom level at which labels are fully visible
  nodeSize: 1,
  sizeBy: 'citations',    // citations | pagerank | betweenness
  linkThickness: 1,
  // Forces
  centerForce: 0.1,
  repelForce: 220,
  linkForce: 0.6,
  linkDistance: 60,
  // Local graph
  localDepth: 1,
  // The side panel (map overview, or the selected node)
  showPanel: true,
})

export const SLIDERS = {
  minCitations: { min: 1, max: 5, step: 1 },
  textFade: { min: 0.3, max: 3, step: 0.1 },
  nodeSize: { min: 0.4, max: 3, step: 0.1 },
  linkThickness: { min: 0.2, max: 4, step: 0.1 },
  centerForce: { min: 0, max: 0.4, step: 0.01 },
  repelForce: { min: 0, max: 600, step: 10 },
  linkForce: { min: 0, max: 1, step: 0.05 },
  linkDistance: { min: 20, max: 300, step: 5 },
  localDepth: { min: 1, max: 3, step: 1 },
}

// The ids are the network measures' names (and the saved setting); the labels
// say what each means to a reader (ROADMAP R12): influence is PageRank,
// bridging is betweenness.
export const SIZE_OPTIONS = [
  { id: 'citations', label: 'Links' },
  { id: 'pagerank', label: 'Influence' },
  { id: 'betweenness', label: 'Bridging' },
]
const SIZE_IDS = SIZE_OPTIONS.map(o => o.id)

// Community colours come from this many theme slots; the rest share one.
export const COMMUNITY_SLOTS = 8

// Where the map's side panel goes, by the width of the map (px). From
// PANEL_DOCK_WIDTH it sits beside the graph; below that it can only float
// over it, so the overview opens there only when asked for. It also opens
// by itself only where docking it still leaves most of the map to the graph.
export const PANEL_DOCK_WIDTH = 768
export const OVERVIEW_AUTO_WIDTH = 1024
// Below this (a phone) a panel over the graph rises from the bottom as a
// sheet, leaving the top of the map, where the selected dot is, in view.
export const PANEL_SHEET_WIDTH = 640
export function panelLayout(width) {
  const w = Number(width) || 0
  return {
    docked: w >= PANEL_DOCK_WIDTH,
    sheet: w < PANEL_SHEET_WIDTH,
    autoOverview: w >= OVERVIEW_AUTO_WIDTH,
    widthRem: w >= OVERVIEW_AUTO_WIDTH ? 23 : 20,
  }
}

const STORAGE_KEY = 'clio_graph_settings'

// Settings are a per-viewer preference, like Obsidian's; storage can be
// unavailable (private windows), in which case the defaults simply apply.
export function loadSettings() {
  try {
    const saved = JSON.parse(localStorage.getItem(STORAGE_KEY) || '{}')
    return sanitize({ ...DEFAULT_SETTINGS, ...saved, search: '' })
  } catch {
    return { ...DEFAULT_SETTINGS }
  }
}

export function saveSettings(settings) {
  try {
    const { search: _search, ...rest } = settings
    localStorage.setItem(STORAGE_KEY, JSON.stringify(rest))
  } catch { /* a preference, not data */ }
}

export function sanitize(settings) {
  const out = { ...DEFAULT_SETTINGS }
  for (const key of Object.keys(DEFAULT_SETTINGS)) {
    const value = settings?.[key]
    if (value === undefined) continue
    const def = DEFAULT_SETTINGS[key]
    if (typeof def === 'number') {
      const n = Number(value)
      if (!Number.isFinite(n)) continue
      const range = SLIDERS[key]
      out[key] = range ? Math.min(range.max, Math.max(range.min, n)) : n
    } else if (typeof def === 'boolean') {
      out[key] = Boolean(value)
    } else if (key === 'colorBy') {
      out[key] = ['type', 'year', 'relevance', 'community', 'property', 'none'].includes(value) ? value : def
    } else if (key === 'colorProperty') {
      out[key] = String(value).slice(0, 100)
    } else if (key === 'sizeBy') {
      out[key] = SIZE_IDS.includes(value) ? value : def
    } else {
      out[key] = String(value)
    }
  }
  return out
}

// ── what is drawn ───────────────────────────────────────────────────────

export function degrees(edges) {
  const deg = {}
  for (const e of edges) {
    deg[e.source] = (deg[e.source] || 0) + 1
    deg[e.target] = (deg[e.target] || 0) + 1
  }
  return deg
}

// Everything within `depth` citations of `id`, either direction.
export function localIds(id, edges, depth = 1) {
  const seen = new Set([id])
  let frontier = [id]
  for (let d = 0; d < depth && frontier.length; d++) {
    const next = []
    for (const e of edges) {
      for (const [a, b] of [[e.source, e.target], [e.target, e.source]]) {
        if (frontier.includes(a) && !seen.has(b)) { seen.add(b); next.push(b) }
      }
    }
    frontier = next
  }
  return seen
}

export function neighborIds(id, edges) {
  return localIds(id, edges, 1)
}

/**
 * The nodes and links to draw from the API graph and the settings.
 * ``localOf`` limits it to that node's local graph.
 */
export function visibleGraph(graph, settings, localOf = null) {
  const allNodes = graph?.nodes || []
  const allEdges = graph?.edges || []
  // Two kinds of node lie off the collection's map: works its sources cite,
  // and what their links name (a missing file, a name in front matter).
  let nodes = allNodes.filter(n => n.type !== 'external'
    || (n.link_target ? settings.showLinkTargets !== false : settings.showCited))
  let ids = new Set(nodes.map(n => n.id))
  let edges = allEdges.filter(e => ids.has(e.source) && ids.has(e.target))
  if (localOf && ids.has(localOf)) {
    const keep = localIds(localOf, edges, settings.localDepth)
    nodes = nodes.filter(n => keep.has(n.id))
    ids = keep
    edges = edges.filter(e => keep.has(e.source) && keep.has(e.target))
  } else if (!settings.showOrphans) {
    const linked = new Set(edges.flatMap(e => [e.source, e.target]))
    nodes = nodes.filter(n => linked.has(n.id))
  }
  return { nodes, edges, degree: degrees(edges) }
}

// Obsidian sizes a node by how many links it has; a hub reads at a glance.
export function nodeRadius(node, degree, nodeSize = 1) {
  const base = node.type === 'external' ? 2.6 : 3.4
  return (base + Math.sqrt(degree || 0) * 1.6) * nodeSize
}

// A dot sized by a network measure. The largest value reaches about what a
// well-cited node (16 links) gets from nodeRadius; a missing value is the base.
const METRIC_RADIUS_SPAN = 6.4
export function metricRadius(node, value, maxValue, nodeSize = 1) {
  const base = node?.type === 'external' ? 2.6 : 3.4
  const v = Number(value)
  const m = Number(maxValue)
  const share = Number.isFinite(v) && Number.isFinite(m) && m > 0 && v > 0 ? Math.min(1, v / m) : 0
  return (base + Math.sqrt(share) * METRIC_RADIUS_SPAN) * nodeSize
}

// Network rows by node id, and the largest value of each measure.
export function metricIndex(network) {
  const byId = {}
  const max = { pagerank: 0, betweenness: 0 }
  for (const row of network?.nodes || []) {
    byId[row.id] = row
    for (const key of Object.keys(max)) {
      const v = Number(row[key])
      if (Number.isFinite(v) && v > max[key]) max[key] = v
    }
  }
  return { byId, max }
}

// Labels fade in as you zoom past the threshold (Obsidian's "text fade").
export function labelAlpha(zoom, threshold) {
  const span = 0.4
  return Math.max(0, Math.min(1, (zoom - (threshold - span)) / span))
}

export function matchesQuery(node, query) {
  const q = String(query || '').trim().toLowerCase()
  if (!q) return false
  const hay = [node.title, node.label, node.filename, (node.authors || []).join(' '), node.year]
    .map(v => String(v || '').toLowerCase()).join(' ')
  return q.split(/\s+/).every(term => hay.includes(term))
}

// ── groups ──────────────────────────────────────────────────────────────

export function groupOf(node, colorBy, verdicts = {}, communityOf = null, propertySlots = null) {
  if (colorBy === 'none') return 'node'
  if (colorBy === 'property') {
    if (node.type === 'external') return node.missing_file ? 'missing-file' : 'cited'
    const slot = propertySlots?.slotOf?.(node)
    return Number.isInteger(slot) ? `community-${slot}` : 'community-other'
  }
  if (colorBy === 'community') {
    const c = communityOf?.[node.id]
    return Number.isInteger(c) && c >= 0 && c < COMMUNITY_SLOTS ? `community-${c}` : 'community-other'
  }
  if (colorBy === 'year') return 'year'
  if (colorBy === 'relevance') {
    if (node.type === 'external') return 'cited'
    return verdicts[node.id]?.verdict || 'unscreened'
  }
  if (node.type === 'external') {
    if (node.in_collection) return 'outside'
    return node.missing_file ? 'missing-file' : 'cited'
  }
  return node.kind === 'book' ? 'book' : 'article'
}

/**
 * Colour slots for one front-matter key ("department"): the most common
 * values take the theme's slots, the rest share one. ``slotOf(node)`` reads
 * a node's value (the first, for a list).
 */
export function propertySlots(nodes, key) {
  const valueOf = (node) => {
    const raw = node?.properties?.[key]
    const value = Array.isArray(raw) ? raw[0] : raw
    return value === undefined || value === null || value === '' ? null : String(value)
  }
  const counts = new Map()
  for (const node of nodes || []) {
    const value = valueOf(node)
    if (value !== null) counts.set(value, (counts.get(value) || 0) + 1)
  }
  const ranked = [...counts.entries()].sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]))
  const slots = new Map(ranked.slice(0, COMMUNITY_SLOTS).map(([value], i) => [value, i]))
  const other = ranked.slice(COMMUNITY_SLOTS).reduce((n, [, c]) => n + c, 0)
    + (nodes || []).filter(n => n.type !== 'external' && valueOf(n) === null).length
  return {
    slotOf: (node) => { const v = valueOf(node); return v === null ? null : slots.get(v) ?? null },
    legend: [
      ...ranked.slice(0, COMMUNITY_SLOTS).map(([value, size], i) => ({ group: `community-${i}`, label: value, size })),
      ...(other ? [{ group: 'community-other', label: 'Other or none', size: other }] : []),
    ],
  }
}

/** Front-matter keys worth colouring by: shared by two or more sources, not too many values. */
export function colorableProperties(nodes) {
  const values = new Map()
  for (const node of nodes || []) {
    if (node.type === 'external') continue
    for (const [key, raw] of Object.entries(node.properties || {})) {
      if (['title', 'description', 'summary', 'abstract', 'date', 'aliases'].includes(key)) continue
      const value = Array.isArray(raw) ? raw[0] : raw
      if (value === null || value === undefined || value === '') continue
      if (!values.has(key)) values.set(key, new Map())
      const seen = values.get(key)
      seen.set(String(value), (seen.get(String(value)) || 0) + 1)
    }
  }
  return [...values.entries()]
    .filter(([, seen]) => seen.size >= 2 && seen.size <= 24 && [...seen.values()].some(n => n >= 2))
    .map(([key]) => key)
    .sort()
}

// One legend row per community that has a colour slot, then the shared one.
export function communityLegend(network) {
  const communities = network?.communities || []
  const rows = communities.filter(c => Number.isInteger(c.id) && c.id >= 0 && c.id < COMMUNITY_SLOTS)
    .sort((a, b) => a.id - b.id)
    .map(c => ({ group: `community-${c.id}`, label: c.label, size: c.size }))
  const other = (network?.nodes || []).filter(n => !(Number.isInteger(n.community) && n.community >= 0 && n.community < COMMUNITY_SLOTS)).length
  if (other) rows.push({ group: 'community-other', label: 'Other or unconnected', size: other })
  return rows
}

// The screening verdicts of Library → Screen, for one question.
export const RELEVANCE_LEGEND = [
  { group: 'relevant', label: 'Worth reading' },
  { group: 'partial', label: 'Partly relevant' },
  { group: 'not_established', label: 'Can’t tell from the text' },
  { group: 'not_relevant', label: 'Not about this' },
  { group: 'unscreened', label: 'Not screened yet' },
]

export const TYPE_LEGEND = [
  { group: 'article', label: 'Your sources' },
  { group: 'book', label: 'Books' },
  { group: 'outside', label: 'In the collection, not on the map' },
  { group: 'cited', label: 'Cited or named, not in the collection' },
  { group: 'missing-file', label: 'Linked file not in the collection' },
]

// Year groups run from faint (oldest) to full strength (newest) of one
// colour, so the scheme holds in any theme.
export function yearStrength(year, range) {
  if (!year || !range || range.min === range.max) return 0.75
  return 0.3 + 0.7 * ((year - range.min) / (range.max - range.min))
}

export function yearRange(nodes) {
  const years = nodes.map(n => n.year).filter(y => Number.isFinite(y))
  return years.length ? { min: Math.min(...years), max: Math.max(...years) } : null
}

export function shortLabel(node, max = 48) {
  const text = node.label || node.title || node.filename || ''
  return text.length > max ? `${text.slice(0, max - 1)}…` : text
}

// A cited work with no verified title is labelled with the reference as
// printed; the view says so rather than presenting it as a title.
export function isAsCited(node) {
  return node?.type === 'external' && !node.title && !node.link_target
}

// ── labels ──────────────────────────────────────────────────────────────

/**
 * Break ``text`` into at most ``maxLines`` lines no wider than ``maxWidth``
 * (``measure(text)`` returns a width). Runs with no spaces — PDF text that
 * lost them — are broken by character, so a label never runs past its box;
 * the last kept line ends in an ellipsis when text was cut.
 */
export function wrapLabel(text, maxWidth, measure, maxLines = 2) {
  const words = String(text || '').replace(/\s+/g, ' ').trim().split(' ').filter(Boolean)
  const lines = []
  let line = ''
  const breakWord = (word) => {
    let chunk = ''
    for (const ch of word) {
      if (chunk && measure(chunk + ch) > maxWidth) { lines.push(chunk); chunk = ch } else chunk += ch
    }
    return chunk
  }
  for (const word of words) {
    const candidate = line ? `${line} ${word}` : word
    if (measure(candidate) <= maxWidth) { line = candidate; continue }
    if (line) lines.push(line)
    line = measure(word) <= maxWidth ? word : breakWord(word)
    if (lines.length > maxLines) break
  }
  if (line) lines.push(line)
  if (lines.length <= maxLines) return lines
  const kept = lines.slice(0, maxLines)
  let last = kept[maxLines - 1]
  while (last.length > 1 && measure(`${last}…`) > maxWidth) last = last.slice(0, -1)
  kept[maxLines - 1] = `${last.trimEnd()}…`
  return kept
}

// Which labels speak first when they would collide: the node under the
// pointer or selected, then its neighbours, then search matches, then the
// best-connected nodes.
export function labelRank(node, { anchorId = null, focusIds = null, matchIds = null, degree = {} } = {}) {
  if (node.id === anchorId) return 0
  if (focusIds?.has(node.id)) return 1 - Math.min(degree[node.id] || 0, 99) / 100
  if (matchIds?.has(node.id)) return 2 - Math.min(degree[node.id] || 0, 99) / 100
  return 3 - Math.min(degree[node.id] || 0, 99) / 100
}

const overlaps = (a, b) => a.left < b.right && b.left < a.right && a.top < b.bottom && b.top < a.bottom

/**
 * Lay out labels in screen space, most important first. ``items`` are
 * ``{ id, x, y, w, h, force }`` with (x, y) the top-centre anchor and
 * ``force`` for a label that must show even over another. A label whose
 * node is outside ``bounds`` is dropped; the rest are nudged inside the
 * bounds, and one that would overlap a label already placed is skipped.
 */
export function placeLabels(items, bounds, pad = 4) {
  const placed = []
  for (const it of items) {
    if (it.x < bounds.left || it.x > bounds.right || it.y < bounds.top - it.h || it.y > bounds.bottom) continue
    const left = Math.min(Math.max(it.x - it.w / 2, bounds.left + pad), bounds.right - pad - it.w)
    const top = Math.min(Math.max(it.y, bounds.top + pad), bounds.bottom - pad - it.h)
    const rect = { left, top, right: left + it.w, bottom: top + it.h }
    if (!it.force && placed.some(p => overlaps(p.rect, rect))) continue
    placed.push({ ...it, rect })
  }
  return placed
}

// ── reading the map ─────────────────────────────────────────────────────

const byLabel = (a, b) => shortLabel(a.node, 200).localeCompare(shortLabel(b.node, 200))

// What a node cites and what cites it, and what it links to and what links
// to it, among the nodes drawn. A link says what it is ("reports to").
export function connections(id, shown) {
  const byId = Object.fromEntries((shown?.nodes || []).map(n => [n.id, n]))
  const out = { cites: [], citedBy: [], linksTo: [], linkedFrom: [] }
  for (const e of shown?.edges || []) {
    const link = e.kind === 'link'
    if (e.source === id && byId[e.target]) {
      out[link ? 'linksTo' : 'cites'].push({ node: byId[e.target], reason: e.reason || '', says: e.says || '' })
    }
    if (e.target === id && byId[e.source]) {
      out[link ? 'linkedFrom' : 'citedBy'].push({ node: byId[e.source], reason: e.reason || '', says: e.says || '' })
    }
  }
  for (const key of Object.keys(out)) out[key].sort(byLabel)
  return out
}

/**
 * What the drawn map says at a glance: the sources the others cite most,
 * the works cited most that the collection lacks (what to read next), and
 * how many sources connect to nothing.
 */
export function mapInsights(shown, limit = 5) {
  const nodes = shown?.nodes || []
  const edges = shown?.edges || []
  const cited = {}
  const linkedTo = {}
  const linked = new Set()
  for (const e of edges) {
    const counts = e.kind === 'link' ? linkedTo : cited
    counts[e.target] = (counts[e.target] || 0) + 1
    linked.add(e.source)
    linked.add(e.target)
  }
  const rank = (list, counts) => list
    .map(node => ({ node, count: counts[node.id] || 0 }))
    .filter(r => r.count > 0)
    .sort((a, b) => b.count - a.count || byLabel(a, b))
    .slice(0, limit)
  const papers = nodes.filter(n => n.type === 'paper')
  const citedWorks = nodes.filter(n => n.type === 'external' && !n.in_collection && !n.link_target)
  return {
    papers: papers.length,
    links: edges.length,
    citationLinks: edges.filter(e => e.kind !== 'link').length,
    documentLinks: edges.filter(e => e.kind === 'link').length,
    hubs: rank(papers, cited),
    linkHubs: rank(papers, linkedTo),
    missing: rank(citedWorks, cited),
    missingFiles: rank(nodes.filter(n => n.missing_file), linkedTo),
    named: rank(nodes.filter(n => n.named_only), linkedTo),
    outside: rank(nodes.filter(n => n.type === 'external' && n.in_collection), { ...cited, ...linkedTo }),
    missingTotal: citedWorks.length,
    missingFilesTotal: nodes.filter(n => n.missing_file).length,
    orphans: papers.filter(n => !linked.has(n.id)).length,
  }
}

// ── plain language (ROADMAP R12) ────────────────────────────────────────

const plural = (n, word, many = `${word}s`) => `${n} ${n === 1 ? word : many}`

/**
 * Why the selected dot matters, in sentences built only from what the map
 * shows: who cites it here, whether it is among the most cited, whether it
 * bridges groups (the server's broker sentence), and whether you have it.
 *
 * links: connections(id, shown) · shown: visibleGraph(...) · brokers: the
 * citation network's brokers · reliable: false when the map is too small to rank.
 */
export function nodeRole(node, { links = { cites: [], citedBy: [] }, shown = null, brokers = [], reliable = true } = {}) {
  if (!node) return []
  const out = []
  const citedBy = links.citedBy?.length || 0
  const cites = links.cites?.length || 0
  const linkedFrom = links.linkedFrom?.length || 0
  const linksTo = links.linksTo?.length || 0
  const external = node.type === 'external' && !node.in_collection

  if (node.missing_file) {
    out.push({ key: 'missing-file', text: `${plural(linkedFrom, 'of your sources links', 'of your sources link')} to “${node.as_written}”, and no file of that name is in this collection.`,
      detail: 'Add the file, or correct the link where it is written.' })
    return out
  }
  if (node.named_only) {
    const says = [...new Set((links.linkedFrom || []).map(l => l.says).filter(Boolean))]
    out.push({ key: 'named', text: `Named by ${plural(linkedFrom, 'of your sources', 'of your sources')}${says.length ? ` (${says.join(', ')})` : ''}; no source here has this title.` })
    return out
  }
  if (node.link_target && node.in_collection) {
    out.push({ key: 'linked-outside', text: `${plural(linkedFrom, 'source on the map links', 'sources on the map link')} to it. It is in your collection but not on this map.` })
    return out
  }
  if (linkedFrom) {
    out.push({ key: 'linked', text: `Linked from ${plural(linkedFrom, 'of your sources', 'of your sources')}.` })
  }

  if (external) {
    out.push({ key: 'missing', text: citedBy >= 2
      ? `${plural(citedBy, 'of your sources cites', 'of your sources cite')} it, and it is not in your collection: a likely next read.`
      : 'Cited by one of your sources; not in your collection.' })
  } else if (citedBy) {
    out.push({ key: 'cited', text: `Cited by ${plural(citedBy, 'of your sources', 'of your sources')}.` })
  }

  // Among the most cited in this map: in the top three, cited at least twice.
  if (shown && citedBy >= 2) {
    const inDegree = {}
    for (const e of shown.edges || []) inDegree[e.target] = (inDegree[e.target] || 0) + 1
    const higher = new Set(Object.values(inDegree).filter(n => n > citedBy)).size
    if (higher === 0) out.push({ key: 'top', text: 'The most cited work in this map.' })
    else if (higher < 3) out.push({ key: 'top', text: 'One of the most cited works in this map.' })
  }

  const broker = brokers.find(b => b.id === node.id)
  if (broker) {
    out.push({ key: 'bridge', text: `Bridges ${groupCount(broker)} groups that otherwise ${node.form === 'document' ? 'do not link to each other' : 'cite different work'}.`, detail: broker.sentence })
  }

  if (node.type === 'paper' && !citedBy && !cites && !linkedFrom && !linksTo) {
    out.push({ key: 'alone', text: node.form === 'document'
      ? 'Links to nothing drawn here and nothing here links to it.'
      : 'Cites nothing drawn here and nothing here cites it.' })
  } else if (node.type === 'paper' && !citedBy && cites) {
    out.push({ key: 'uncited', text: `Cites ${plural(cites, 'work')} drawn here; none of your sources cites it.` })
  }

  if (!reliable && out.some(s => s.key === 'top' || s.key === 'bridge')) {
    out.push({ key: 'caveat', text: 'The map is small: read this as a description of these links, not a ranking.' })
  }
  return out
}

function groupCount(broker) {
  const n = broker.connects?.length || broker.bridges?.length || 2
  return ['', 'one', 'two', 'three', 'four', 'five'][n] || String(n)
}

/** A broker's measures in words: betweenness and constraint, for the disclosure. */
export function bridgeWords(broker) {
  const out = []
  const b = Number(broker?.betweenness)
  if (Number.isFinite(b) && b > 0) {
    const pct = Math.round(b * 100)
    out.push(pct >= 1
      ? `On ${pct}% of the shortest citation paths between other works in this map.`
      : 'On a few of the shortest citation paths between other works in this map.')
  }
  const c = broker?.constraint
  if (c !== null && c !== undefined && Number.isFinite(Number(c))) {
    if (c <= 0.3) out.push('Its links reach several separate groups.')
    else if (c <= 0.6) out.push('Its links reach a few groups.')
    else out.push('Its links mostly stay inside one tight group.')
  }
  return out
}
