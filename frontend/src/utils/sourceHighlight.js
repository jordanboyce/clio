// Visual source-highlight model for Find: summarizes matching passages by
// source, builds the miniature-page grid so matching sources light up in place
// among the collection's sources, and computes curved SVG connector paths from
// the search bar anchor down to each highlighted tile.
import { describeFile } from './fileTypes'
import { isPraDoc } from './praFormat'

export const DEFAULT_MAX_TILES = 24

function sourceKey(item) {
  return String(item?.document_id || item?.filename || '')
}

export function sourceDisplayName(item) {
  const raw = String(item?.tree_label || item?.filename || 'Untitled source')
  if (item?.source_type === 'text') return raw.replace(/\.html?$/i, '')
  return raw
}

export function sourceStem(name) {
  const raw = String(name || '')
  const slash = raw.lastIndexOf('/')
  const s = slash >= 0 ? raw.slice(slash + 1) : raw
  const i = s.lastIndexOf('.')
  return i > 0 && s.length - i <= 6 ? s.slice(0, i) : s
}

function cleanSnippet(raw, max = 220) {
  const s = String(raw || '').replace(/\s+/g, ' ').trim()
  if (!s) return ''
  return s.length > max ? `${s.slice(0, max - 1).trimEnd()}…` : s
}

export function sourceFolder(item) {
  const raw = String(item?.tree_path || item?.folder || '').replace(/^\/+|\/+$/g, '')
  if (raw) {
    const parts = raw.split('/').filter(Boolean)
    // If tree_path ends with the filename, strip it to keep just the folder path.
    if (parts.length > 1 && item?.filename && parts[parts.length - 1] === item.filename) {
      parts.pop()
    }
    return parts.join(' / ')
  }
  const fname = String(item?.filename || '')
  const idx = fname.lastIndexOf('/')
  return idx > 0 ? fname.slice(0, idx).split('/').filter(Boolean).join(' / ') : ''
}

/**
 * Aggregate search results by source id (or filename when id is absent).
 * Insertion order follows first appearance in ``results`` (best rank first).
 */
export function summarizeSearchHits(results = []) {
  const byId = new Map()
  ;(results || []).forEach((r, idx) => {
    const id = sourceKey(r)
    if (!id) return
    const existing = byId.get(id)
    const score = Number.isFinite(r?.similarity_score) ? r.similarity_score
      : (Number.isFinite(r?.score) ? r.score : null)
    const page = Number.isFinite(r?.page_number) && r.page_number > 0 ? r.page_number : null
    const snippet = cleanSnippet(r?.text_snippet || r?.text || r?.content || r?.snippet || '')
    if (!existing) {
      byId.set(id, {
        id,
        documentId: r?.document_id || '',
        filename: r?.filename || 'Untitled source',
        sourceFormat: r?.source_format || '',
        sourceType: r?.source_type || '',
        count: 1,
        bestRank: idx + 1,
        bestScore: score,
        pages: page != null ? [page] : [],
        topPage: page,
        topSnippet: snippet,
        excerpts: snippet ? [{ page, text: snippet, score }] : [],
      })
      return
    }
    existing.count += 1
    if (score != null && (existing.bestScore == null || score > existing.bestScore)) {
      existing.bestScore = score
      if (snippet) {
        existing.topSnippet = snippet
        existing.topPage = page
      }
    }
    if (page != null && !existing.pages.includes(page)) {
      existing.pages.push(page)
    }
    if (snippet && existing.excerpts.length < 3) {
      existing.excerpts.push({ page, text: snippet, score })
    }
  })
  return byId
}

function makeTile(doc, hit) {
  const filename = doc?.filename || hit?.filename || 'Untitled source'
  const sourceType = doc?.source_type || hit?.sourceType || ''
  const sourceFormat = doc?.source_format || hit?.sourceFormat || ''
  const info = describeFile(filename, {
    isWeb: sourceType === 'url',
    isNote: sourceType === 'text',
    isPra: isPraDoc({ source_format: sourceFormat, filename }),
  })
  const fullName = sourceDisplayName({ filename, tree_label: doc?.tree_label, source_type: sourceType })
  return {
    id: doc?.document_id || hit?.id || filename,
    filename,
    displayName: fullName,
    shortName: sourceType === 'text' ? fullName : sourceStem(fullName),
    folder: sourceFolder(doc || { filename }),
    extLabel: info.label || sourceFormat || '',
    family: info.family,
    matched: Boolean(hit),
    hitCount: hit?.count || 0,
    bestRank: hit?.bestRank ?? null,
    bestScore: hit?.bestScore ?? null,
    pages: hit ? [...hit.pages].sort((a, b) => a - b) : [],
    topPage: hit?.topPage ?? null,
    topSnippet: hit?.topSnippet || '',
    excerpts: hit?.excerpts || [],
    superseded: Boolean(doc?.superseded_by),
  }
}

/**
 * Group highlight tiles by folder path, sorting folders with the most matched
 * sources first (and unfiled sources last).
 */
export function groupTilesByFolder(tiles = []) {
  const buckets = new Map()
  for (const tile of tiles || []) {
    const key = tile.folder || 'General'
    if (!buckets.has(key)) buckets.set(key, { folder: key, tiles: [], matchedCount: 0, totalHits: 0 })
    const g = buckets.get(key)
    g.tiles.push(tile)
    if (tile.matched) {
      g.matchedCount += 1
      g.totalHits += tile.hitCount || 0
    }
  }
  return [...buckets.values()].sort((a, b) => {
    if (b.matchedCount !== a.matchedCount) return b.matchedCount - a.matchedCount
    if (b.totalHits !== a.totalHits) return b.totalHits - a.totalHits
    if (a.folder === 'General') return 1
    if (b.folder === 'General') return -1
    return a.folder.localeCompare(b.folder)
  })
}

/**
 * Build the tile array for the visual source-highlight grid.
 *
 * When ``matchedOnly`` is false, collection sources keep their natural grid
 * positions so matched sources illuminate in place alongside unmatched context
 * tiles. Any matched source outside the first ``maxTiles`` collection records
 * (or absent from the preloaded page) is guaranteed a slot so no search match
 * is ever dropped from the grid.
 */
export function buildHighlightTiles(
  collectionDocs = [],
  searchResults = [],
  { maxTiles = DEFAULT_MAX_TILES, matchedOnly = false, totalDocuments = 0 } = {},
) {
  const hits = summarizeSearchHits(searchResults)
  const docs = Array.isArray(collectionDocs) ? collectionDocs : []
  const docById = new Map()
  for (const doc of docs) {
    const id = sourceKey(doc)
    if (id && !docById.has(id)) docById.set(id, doc)
  }

  const matchedCount = hits.size
  const knownTotal = Math.max(totalDocuments || 0, docs.length, matchedCount)

  if (matchedOnly) {
    const tiles = [...hits.values()].map(hit => makeTile(docById.get(hit.id), hit))
    return {
      tiles,
      matchedCount,
      totalCount: knownTotal,
      overflowCount: Math.max(0, knownTotal - tiles.length),
    }
  }

  const limit = Math.max(1, maxTiles)
  const slots = []
  const includedIds = new Set()

  // Walk collection sources in order up to the visual cap.
  for (const doc of docs) {
    if (slots.length >= limit) break
    const id = sourceKey(doc)
    if (!id || includedIds.has(id)) continue
    includedIds.add(id)
    slots.push(makeTile(doc, hits.get(id) || null))
  }

  // Guarantee every matched source is visible: swap out trailing unmatched
  // context tiles first, or append if matchedCount exceeds the cap.
  for (const hit of hits.values()) {
    if (includedIds.has(hit.id)) continue
    const tile = makeTile(docById.get(hit.id), hit)
    includedIds.add(hit.id)
    if (slots.length < limit) {
      slots.push(tile)
    } else {
      let swapAt = -1
      for (let i = slots.length - 1; i >= 0; i--) {
        if (!slots[i].matched) { swapAt = i; break }
      }
      if (swapAt >= 0) slots[swapAt] = tile
      else slots.push(tile)
    }
  }

  return {
    tiles: slots,
    matchedCount,
    totalCount: knownTotal,
    overflowCount: Math.max(0, knownTotal - slots.length),
  }
}

/**
 * Format a compact page/section hint for a matched tile (e.g. "p. 4", "pp. 2, 7").
 */
export function formatTilePages(pages = [], extLabel = '') {
  if (!pages.length) return ''
  const isPdf = String(extLabel).toLowerCase() === 'pdf'
  if (pages.length === 1) return isPdf ? `p. ${pages[0]}` : `§${pages[0]}`
  const shown = pages.slice(0, 2).join(', ')
  const suffix = pages.length > 2 ? '…' : ''
  return isPdf ? `pp. ${shown}${suffix}` : `§${shown}${suffix}`
}

/**
 * Build smooth cubic Bezier SVG path strings arching from a top-center origin
 * beneath the search bar down to each matched source tile's top edge.
 */
export function computeConnectorPaths(origin, targets = []) {
  if (!origin || !Number.isFinite(origin.x) || !Number.isFinite(origin.y)) return []
  return (targets || [])
    .filter(t => t && Number.isFinite(t.x) && Number.isFinite(t.y))
    .map(t => {
      const dx = t.x - origin.x
      const dy = Math.max(16, t.y - origin.y)
      const c1x = origin.x + dx * 0.42
      const c1y = origin.y + Math.min(28, dy * 0.25)
      const c2x = t.x - dx * 0.08
      const c2y = t.y - dy * 0.42
      return {
        id: t.id,
        d: `M ${origin.x.toFixed(1)} ${origin.y.toFixed(1)} C ${c1x.toFixed(1)} ${c1y.toFixed(1)}, ${c2x.toFixed(1)} ${c2y.toFixed(1)}, ${t.x.toFixed(1)} ${t.y.toFixed(1)}`,
      }
    })
}
