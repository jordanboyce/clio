import { describe, expect, it } from 'vitest'
import {
  buildHighlightTiles,
  computeConnectorPaths,
  formatTilePages,
  summarizeSearchHits,
} from '../sourceHighlight'

describe('summarizeSearchHits', () => {
  it('groups passages by source, keeps best rank and score, and collects unique pages', () => {
    const hits = summarizeSearchHits([
      { document_id: 'd2', filename: 'msiv-test.pdf', page_number: 7, similarity_score: 0.91, source_format: 'pdf' },
      { document_id: 'd1', filename: 'lco-3.7.2.pdf', page_number: 2, similarity_score: 0.84, source_format: 'pdf' },
      { document_id: 'd2', filename: 'msiv-test.pdf', page_number: 3, similarity_score: 0.77, source_format: 'pdf' },
      { document_id: 'd2', filename: 'msiv-test.pdf', page_number: 7, similarity_score: 0.72, source_format: 'pdf' },
    ])

    expect([...hits.keys()]).toEqual(['d2', 'd1'])
    expect(hits.get('d2')).toMatchObject({
      count: 3,
      bestRank: 1,
      bestScore: 0.91,
      pages: [7, 3],
    })
    expect(hits.get('d1')).toMatchObject({
      count: 1,
      bestRank: 2,
      bestScore: 0.84,
      pages: [2],
    })
  })
})

describe('buildHighlightTiles', () => {
  const docs = Array.from({ length: 6 }, (_, i) => ({
    document_id: `d${i + 1}`,
    filename: `record-${i + 1}.pdf`,
    source_format: 'pdf',
  }))

  it('lights up matched sources in place among collection sources', () => {
    const out = buildHighlightTiles(docs, [
      { document_id: 'd2', filename: 'record-2.pdf', page_number: 4, similarity_score: 0.9 },
      { document_id: 'd5', filename: 'record-5.pdf', page_number: 1, similarity_score: 0.8 },
    ])

    expect(out.matchedCount).toBe(2)
    expect(out.totalCount).toBe(6)
    expect(out.tiles.map(t => t.id)).toEqual(['d1', 'd2', 'd3', 'd4', 'd5', 'd6'])
    expect(out.tiles.filter(t => t.matched).map(t => t.id)).toEqual(['d2', 'd5'])
  })

  it('guarantees matched sources outside the tile cap still appear', () => {
    const out = buildHighlightTiles(docs, [
      { document_id: 'd6', filename: 'record-6.pdf', page_number: 1, similarity_score: 0.92 },
    ], { maxTiles: 4 })

    expect(out.tiles).toHaveLength(4)
    expect(out.tiles.some(t => t.id === 'd6' && t.matched)).toBe(true)
    expect(out.overflowCount).toBe(2)
  })

  it('filters to matched sources only in rank order when matchedOnly is true', () => {
    const out = buildHighlightTiles(docs, [
      { document_id: 'd5', filename: 'record-5.pdf', page_number: 2, similarity_score: 0.95 },
      { document_id: 'd2', filename: 'record-2.pdf', page_number: 9, similarity_score: 0.82 },
    ], { matchedOnly: true })

    expect(out.tiles.map(t => t.id)).toEqual(['d5', 'd2'])
    expect(out.tiles.every(t => t.matched)).toBe(true)
  })

  it('still builds tiles for matched sources when collectionDocs is empty', () => {
    const out = buildHighlightTiles([], [
      { document_id: 'd9', filename: 'valve-procedure.pdf', page_number: 3, similarity_score: 0.88 },
    ])

    expect(out.tiles).toHaveLength(1)
    expect(out.tiles[0]).toMatchObject({ id: 'd9', matched: true, hitCount: 1, pages: [3] })
  })
})

describe('formatTilePages & computeConnectorPaths', () => {
  it('formats PDF pages and non-PDF sections compactly', () => {
    expect(formatTilePages([4], 'pdf')).toBe('p. 4')
    expect(formatTilePages([2, 7, 11], 'pdf')).toBe('pp. 2, 7…')
    expect(formatTilePages([3], 'md')).toBe('§3')
  })

  it('generates valid SVG cubic Bezier paths for each matched target', () => {
    const paths = computeConnectorPaths(
      { x: 200, y: 0 },
      [
        { id: 'a', x: 80, y: 40 },
        { id: 'b', x: 320, y: 120 },
      ],
    )
    expect(paths).toHaveLength(2)
    expect(paths[0].id).toBe('a')
    expect(paths[0].d).toMatch(/^M 200\.0 0\.0 C .* 80\.0 40\.0$/)
    expect(paths[1].d).toMatch(/^M 200\.0 0\.0 C .* 320\.0 120\.0$/)
  })
})
