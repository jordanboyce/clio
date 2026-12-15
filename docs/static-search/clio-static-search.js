/*! Clio static search: reference client. MIT License. https://github.com/jordanboyce/clio */
// Searches a collection exported by Clio (Export, "For a website") with no
// server: load the files, embed the query in the browser with the same
// model, rank by dot product. See docs/STATIC_SEARCH.md.
//
//   import { createSearch, transformersEmbedder, passageLink } from './clio-static-search.js'
//   import { pipeline } from 'https://cdn.jsdelivr.net/npm/@huggingface/transformers@4.3.2'
//
//   const search = await createSearch('./search/', {
//     embedder: (manifest) => transformersEmbedder(manifest, { pipeline }),
//   })
//   const hits = await search('how much holiday do staff get', { k: 5 })
//   // [{ score, passage: { id, document_id, page, text }, document: { id, name, title, pages, link } }]
//   passageLink(hits[0])   // where the passage is on the web, or null
//
// No dependencies. The embedder is passed in, so a site decides where the
// model and the library come from (a CDN, or its own files on a closed network).
// An export made as a whole site carries both: see localTransformers below.
// For a search box to drop into a page, see clio-search.js beside this file;
// what every component shares is in clio-common.js, which this file imports.

import {
  FORMAT, RECORD_FORMAT, RECORD_VERSION, VERSION, getListed, loadManifest, passageLink, readerLink,
} from './clio-common.js'

// The formats this client reads (clio-static-search v1/v2, and sharded
// clio-static-record v1). Kept here for pages that imported them from this file.
export { FORMAT, RECORD_FORMAT, RECORD_VERSION, VERSION, passageLink, readerLink }

// How close the site's vector for the manifest's probe sentence must be to
// Clio's. The same model at full or half precision scores above 0.9999; an
// 8-bit build of it scores about 0.99 and reorders close results.
export const MIN_PROBE_COSINE = 0.999

export class ModelMismatch extends Error {
  constructor(message) {
    super(message)
    this.name = 'ModelMismatch'
  }
}

/**
 * Load manifest.json and index metadata from a folder.
 * - For `clio-static-search` v1/v2: loads the passage file(s) and vectors.bin.
 * - For `clio-static-record` v1: loads ONLY manifest.json, works.json,
 *   routing.json, routing.bin, and optional bm25-vocab.json — never all shards.
 * The manifest is never read from a cache; `verify` (on by default) checks each
 * file against its checksum.
 */
export async function loadIndex(baseUrl, { fetch: fetchFn = globalThis.fetch, verify = true } = {}) {
  // Never from a cache (clio-common.js says why).
  const manifest = await loadManifest(baseUrl, { fetch: fetchFn })
  if (manifest.format === RECORD_FORMAT) {
    return loadRecordIndex(manifest, baseUrl, { fetch: fetchFn, verify })
  }
  const vectorsEntry = manifest.vectors
    ? { file: manifest.vectors.file, sha256: manifest.vectors.sha256 } : null
  const [buffer, ...parts] = await Promise.all([
    vectorsEntry ? getListed(fetchFn, baseUrl, vectorsEntry, 'buffer', verify) : null,
    ...manifest.passages.files.map((f) => getListed(fetchFn, baseUrl, f, 'json', verify)),
  ])
  const index = buildIndex(manifest, parts.flat(), buffer)
  index.baseUrl = baseUrl
  return index
}

function workToDocument(work) {
  if (!work) return null
  return {
    id: work.id,
    name: work.number || work.id,
    title: work.title || work.number || work.id,
    pages: work.pages ?? null,
    link: work.link || (work.URL ? { url: work.URL, page: '#page={page}' } : null),
  }
}

function parseJsonl(text) {
  const passages = []
  for (const line of text.split(/\r?\n/)) {
    const trimmed = line.trim()
    if (!trimmed) continue
    const p = JSON.parse(trimmed)
    if (p.page == null && p.page_start != null) p.page = p.page_start
    if (p.document_id == null && p.work_id != null) p.document_id = p.work_id
    passages.push(p)
  }
  return passages
}

async function loadRecordIndex(manifest, baseUrl, { fetch: fetchFn, verify }) {
  const files = manifest.files || {}
  const worksEntry = files.works || { file: 'works.json' }
  const routingEntry = files.routing || { file: 'routing.json' }
  const routingVecEntry = files.routing_vectors || null
  const bm25VocabEntry = files.bm25_vocab || null

  let [worksData, routing, routingBuf, bm25Vocab] = await Promise.all([
    getListed(fetchFn, baseUrl, worksEntry, 'json', verify),
    getListed(fetchFn, baseUrl, routingEntry, 'json', verify),
    routingVecEntry ? getListed(fetchFn, baseUrl, routingVecEntry, 'buffer', verify) : null,
    bm25VocabEntry ? getListed(fetchFn, baseUrl, bm25VocabEntry, 'json', verify) : null,
  ])

  const extra = []
  if (!routingBuf && routing?.centroids_file) {
    extra.push(
      getListed(fetchFn, baseUrl, { file: routing.centroids_file }, 'buffer', verify)
        .then((buf) => { routingBuf = buf }),
    )
  }
  if (!bm25Vocab && routing?.bm25?.enabled && routing.bm25.vocab_file) {
    extra.push(
      getListed(fetchFn, baseUrl, { file: routing.bm25.vocab_file }, 'json', verify)
        .then((vocab) => { bm25Vocab = vocab })
        .catch(() => { bm25Vocab = null }),
    )
  }
  if (extra.length) await Promise.all(extra)

  const clusters = routing?.clusters || 0
  const dimension = routing?.dimension || manifest.embedding?.dimension || 0
  const routingDtype = routing?.dtype || 'int8'
  const routingVectors = routingBuf
    ? (routingDtype === 'float32' ? new Float32Array(routingBuf) : new Int8Array(routingBuf))
    : null
  if (routingVectors && clusters > 0 && dimension > 0 && routingVectors.length !== clusters * dimension) {
    throw new Error(
      `routing.bin holds ${routingVectors.length} numbers, not ${clusters} x ${dimension}.`)
  }

  const worksList = Array.isArray(worksData) ? worksData : (worksData?.works || [])
  const works = new Map(worksList.map((w) => [w.id, w]))
  const documents = new Map(worksList.map((w) => [w.id, workToDocument(w)]))
  const shards = new Map((manifest.shards || []).map((s) => [s.work_id, s]))
  const clusterMap = new Map((routing?.cluster_shards || []).map((c) => [c.cluster, c]))
  const count = manifest.counts?.searchable_passages ?? manifest.counts?.passages ??
    (manifest.shards || []).reduce((n, s) => n + (s.searchable_count ?? s.passage_count ?? 0), 0)

  return {
    manifest,
    sharded: true,
    baseUrl,
    works,
    documents,
    routing,
    routingVectors,
    routingScale: routing?.scale || 127,
    bm25Vocab: bm25Vocab || null,
    shards,
    shardCache: new Map(),
    clusterMap,
    passages: null,
    vectors: null,
    count,
    dimension,
    scale: routing?.scale || 127,
    fetchFn,
    verify,
  }
}

function cachedLoad(slot, key, loader) {
  if (!slot[key]) {
    slot[key] = Promise.resolve().then(loader).catch((err) => {
      delete slot[key]
      throw err
    })
  }
  return slot[key]
}

/**
 * Lazily fetch and cache parts of one work shard (`passages.jsonl`,
 * `vectors.bin`, `bm25.json`), verifying SHA-256 checksums when `index.verify`
 * is enabled. Concurrent requests for the same work share a single fetch.
 */
export async function loadShard(index, workId, { passages = true, vectors = false, bm25 = false } = {}) {
  const meta = index.shards?.get(workId)
  if (!meta) return null
  let slot = index.shardCache.get(workId)
  if (!slot) {
    slot = {}
    index.shardCache.set(workId, slot)
  }
  const [passagesOut, vectorsOut, bm25Out] = await Promise.all([
    passages && meta.passages_file
      ? cachedLoad(slot, 'passages', async () => {
        const text = await getListed(
          index.fetchFn, index.baseUrl,
          { file: meta.passages_file, sha256: meta.passages_sha256 }, 'text', index.verify)
        return parseJsonl(text)
      })
      : null,
    vectors && meta.vectors_file
      ? cachedLoad(slot, 'vectors', async () => {
        const buf = await getListed(
          index.fetchFn, index.baseUrl,
          { file: meta.vectors_file, sha256: meta.vectors_sha256 }, 'buffer', index.verify)
        const dtype = meta.vectors_dtype || index.routing?.dtype || 'int8'
        return dtype === 'float32' ? new Float32Array(buf) : new Int8Array(buf)
      })
      : null,
    bm25 && meta.bm25_file
      ? cachedLoad(slot, 'bm25', () => getListed(
        index.fetchFn, index.baseUrl,
        { file: meta.bm25_file, sha256: meta.bm25_sha256 }, 'json', index.verify))
      : null,
  ])
  return { meta, passages: passagesOut, vectors: vectorsOut, bm25: bm25Out }
}

/** The same, from values already in hand (tests, or files read another way). */
export function buildIndex(manifest, passages, buffer) {
  const documents = new Map((manifest.documents || []).map((d) => [d.id, d]))
  if (!manifest.vectors) {
    // Searched by keyword: no vectors to line up.
    if (manifest.passages?.count != null && passages.length !== manifest.passages.count) {
      throw new Error(`The export has ${passages.length} passages; its manifest says ${manifest.passages.count}.`)
    }
    return { manifest, passages, vectors: null, count: passages.length, dimension: 0, scale: 1, documents }
  }
  const { count, dimension, quantization, scale } = manifest.vectors
  const vectors = quantization === 'int8' ? new Int8Array(buffer) : new Float32Array(buffer)
  if (vectors.length !== count * dimension) {
    throw new Error(`vectors.bin holds ${vectors.length} numbers, not ${count} x ${dimension}.`)
  }
  if (passages.length !== count) {
    throw new Error(`The export has ${passages.length} passages for ${count} vectors.`)
  }
  return { manifest, passages, vectors, count, dimension, scale: scale || 1, documents }
}

const dot = (a, b) => {
  let sum = 0
  for (let i = 0; i < a.length; i++) sum += a[i] * b[i]
  return sum
}

function unit(vector) {
  const norm = Math.sqrt(dot(vector, vector))
  return norm ? Array.from(vector, (x) => x / norm) : Array.from(vector)
}

/**
 * Refuse a model that is not the one the vectors came from. Throws
 * ModelMismatch. With a probe in the manifest this compares vectors, which
 * also catches wrong pooling, a missing query prefix and a quantised build;
 * without one it can only compare names.
 */
export async function checkModel(manifest, embedder, { minProbeCosine } = {}) {
  const embedding = manifest.embedding
  const hasVectors = manifest.format === RECORD_FORMAT
    ? Boolean(manifest.files?.routing_vectors || (manifest.shards || []).some((s) => s.vectors_file))
    : Boolean(manifest.vectors)
  if (!hasVectors || !embedding?.browser) {
    throw new ModelMismatch(embedding?.reason || 'This export has no vectors, so it is searched by keyword.')
  }
  const threshold = minProbeCosine ?? embedding.browser.probe_tolerance ?? MIN_PROBE_COSINE
  const probe = embedding.probe
  if (!probe) {
    if (embedder.model && embedder.model !== embedding.browser.model && embedder.model !== embedding.model) {
      throw new ModelMismatch(
        `This index was built with ${embedding.model}; the page loaded ${embedder.model}.`)
    }
    return { checked: 'name' }
  }
  const mine = unit(await embedder.embed(probe.text))
  if (mine.length !== embedding.dimension) {
    throw new ModelMismatch(
      `This index was built with ${embedding.model} (${embedding.dimension} dimensions); ` +
      `the page's model gives ${mine.length}.`)
  }
  const cosine = dot(mine, probe.vector)
  if (cosine < threshold) {
    throw new ModelMismatch(
      `The page's model does not reproduce the vectors of ${embedding.model} ` +
      `(agreement ${cosine.toFixed(4)}, needs ${threshold}). Search by meaning is off.`)
  }
  return { checked: 'probe', cosine }
}

/** Scores of every passage for a query vector, on Clio's cosine scale. */
function scoresFor(index, queryVector) {
  const { vectors, dimension, count, scale } = index
  if (!vectors) throw new ModelMismatch('This export has no vectors, so it is searched by keyword.')
  if (queryVector.length !== dimension) {
    throw new ModelMismatch(`The query vector has ${queryVector.length} dimensions; the index has ${dimension}.`)
  }
  const query = unit(queryVector)
  const scores = new Float32Array(count)
  for (let row = 0, offset = 0; row < count; row++, offset += dimension) {
    let sum = 0
    for (let i = 0; i < dimension; i++) sum += vectors[offset + i] * query[i]
    scores[row] = sum / scale
  }
  return scores
}

/**
 * The k passages closest to a query vector, best first.
 * - For `clio-static-search` v1/v2: synchronous, returns Hit[].
 * - For `clio-static-record` v1: asynchronous, returns Promise<Hit[]> after
 *   probing `routing.bin` centroids and lazily fetching only the top shards.
 */
export function rank(index, queryVector, options = {}) {
  if (index.sharded) {
    return rankSharded(index, queryVector, options)
  }
  const { k = 10 } = options
  return top(index, scoresFor(index, queryVector), k)
}

/** Uniform async semantic ranking across both flat and sharded indexes. */
export async function rankAsync(index, queryVector, options = {}) {
  return rank(index, queryVector, options)
}

async function rankSharded(index, queryVector, { k = 8, nprobe, maxShards } = {}) {
  const { routing, routingVectors, routingScale, dimension, clusterMap } = index
  if (!routingVectors || !routing?.clusters || !dimension) {
    throw new ModelMismatch('This export has no vectors, so it is searched by keyword.')
  }
  if (queryVector.length !== dimension) {
    throw new ModelMismatch(`The query vector has ${queryVector.length} dimensions; the index has ${dimension}.`)
  }
  const query = unit(queryVector)
  const clusters = routing.clusters
  const centroidScores = new Float32Array(clusters)
  for (let c = 0, offset = 0; c < clusters; c++, offset += dimension) {
    let sum = 0
    for (let i = 0; i < dimension; i++) sum += routingVectors[offset + i] * query[i]
    centroidScores[c] = sum / routingScale
  }

  const probeCount = Math.max(1, Math.min(clusters, nprobe ?? routing.default_nprobe ?? 8))
  const topClusters = Array.from({ length: clusters }, (_, c) => c)
    .sort((a, b) => centroidScores[b] - centroidScores[a] || a - b)
    .slice(0, probeCount)

  const workRank = new Map()
  for (const c of topClusters) {
    const entry = clusterMap.get(c)
    if (!entry?.work_ids?.length) continue
    const cScore = centroidScores[c]
    for (let pos = 0; pos < entry.work_ids.length; pos++) {
      const workId = entry.work_ids[pos]
      if (!index.shards.has(workId)) continue
      const prev = workRank.get(workId)
      const bonus = cScore - pos * 1e-4
      if (prev == null) workRank.set(workId, bonus)
      else workRank.set(workId, Math.max(prev, bonus) + 1e-3)
    }
  }

  let candidateWorkIds = [...workRank.entries()]
    .sort((a, b) => b[1] - a[1] || (a[0] < b[0] ? -1 : a[0] > b[0] ? 1 : 0))
    .map(([id]) => id)
  const shardCap = maxShards ?? routing.default_max_shards ?? 0
  if (shardCap > 0 && candidateWorkIds.length > shardCap) {
    candidateWorkIds = candidateWorkIds.slice(0, shardCap)
  }
  if (!candidateWorkIds.length) return []

  const loaded = await Promise.all(
    candidateWorkIds.map((workId) => loadShard(index, workId, { passages: true, vectors: true })),
  )

  const scored = []
  for (let sIdx = 0; sIdx < loaded.length; sIdx++) {
    const shard = loaded[sIdx]
    if (!shard?.passages || !shard?.vectors) continue
    const workId = candidateWorkIds[sIdx]
    const work = index.works.get(workId) || null
    const doc = index.documents.get(workId) || null
    const scale = shard.meta.vectors_scale || index.scale || 127
    const vectors = shard.vectors
    let implicitRow = 0
    for (let i = 0; i < shard.passages.length; i++) {
      const passage = shard.passages[i]
      if (passage.searchable === false || passage.vector_row === null) continue
      const row = typeof passage.vector_row === 'number' ? passage.vector_row : implicitRow
      implicitRow++
      const offset = row * dimension
      if (row < 0 || offset + dimension > vectors.length) continue
      let sum = 0
      for (let j = 0; j < dimension; j++) sum += vectors[offset + j] * query[j]
      scored.push({ score: sum / scale, passage, document: doc, work, index })
    }
  }

  scored.sort((a, b) => b.score - a.score || (a.passage.id < b.passage.id ? -1 : a.passage.id > b.passage.id ? 1 : 0))
  return scored.slice(0, k)
}

function top(index, scores, k) {
  const order = Array.from(scores.keys()).sort((a, b) => scores[b] - scores[a] || a - b).slice(0, k)
  return order.map((row) => {
    const passage = index.passages[row]
    return { score: scores[row], passage, document: index.documents.get(passage.document_id) || null, index }
  })
}

export const words = (text) => text.toLowerCase().match(/[\p{L}\p{N}]+/gu) || []

function keywordScores(index, query) {
  if (!index.terms) index.terms = index.passages.map((p) => new Set(words(p.text)))
  const terms = [...new Set(words(query))]
  const weights = terms.map((t) => {
    const holding = index.terms.reduce((n, set) => n + (set.has(t) ? 1 : 0), 0)
    return holding ? Math.log(1 + index.count / holding) : 0
  })
  const scores = new Float32Array(index.count)
  index.terms.forEach((set, row) => {
    terms.forEach((t, i) => { if (set.has(t)) scores[row] += weights[i] })
  })
  return scores
}

/**
 * Plain keyword ranking, for when search by meaning is off.
 * - For `clio-static-search` v1/v2: synchronous, returns Hit[].
 * - For `clio-static-record` v1: asynchronous, returns Promise<Hit[]> by
 *   routing via `bm25-vocab.json` (and `works.json`) and lazily scoring only
 *   the top candidate shards' `bm25.json` / `passages.jsonl`.
 */
export function keywordRank(index, query, options = {}) {
  if (index.sharded) {
    return keywordRankSharded(index, query, options)
  }
  const { k = 10 } = options
  return top(index, keywordScores(index, query), k).filter((hit) => hit.score > 0)
}

/** Uniform async keyword ranking across both flat and sharded indexes. */
export async function keywordRankAsync(index, query, options = {}) {
  return keywordRank(index, query, options)
}

function extractQueryTerms(query, vocabTerms) {
  const seen = new Set(words(query || ''))
  if (vocabTerms) {
    const compound = (query || '').toLowerCase().match(/[\p{L}\p{N}]+(?:[-._/][\p{L}\p{N}]+)+/gu) || []
    for (const token of compound) {
      if (Object.prototype.hasOwnProperty.call(vocabTerms, token)) seen.add(token)
    }
  }
  return [...seen]
}

function parseVocabEntry(raw, docCount) {
  if (Array.isArray(raw)) {
    return { idf: Number(raw[0]) || 0, works: Array.isArray(raw[1]) ? raw[1] : [] }
  }
  if (raw && typeof raw === 'object') {
    const df = Number(raw.df) || 0
    const idf = raw.idf != null
      ? Number(raw.idf)
      : (df > 0 ? Math.log(1 + (Math.max(docCount, df) - df + 0.5) / (df + 0.5)) : 0)
    const works = raw.works || raw.work_ids || raw.postings || []
    return { idf, works }
  }
  return { idf: 0, works: [] }
}

function getWorkMetaTerms(index) {
  if (!index._workMetaTerms) {
    index._workMetaTerms = new Map()
    for (const [workId, work] of index.works.entries()) {
      const parts = [
        work.id, work.number, work.title, work.abstract,
        ...(Array.isArray(work.keyword) ? work.keyword : []),
      ].filter(Boolean).join(' ')
      index._workMetaTerms.set(workId, {
        tokens: new Set(words(parts)),
        idLower: String(work.id || '').toLowerCase(),
        numLower: String(work.number || '').toLowerCase(),
      })
    }
  }
  return index._workMetaTerms
}

function iterPostings(list, visit) {
  if (!list) return
  if (Array.isArray(list)) {
    if (list.length && Array.isArray(list[0])) {
      for (const pair of list) visit(pair[0], pair[1])
    } else {
      for (let i = 0; i + 1 < list.length; i += 2) visit(list[i], list[i + 1])
    }
  } else if (typeof list === 'object') {
    for (const [row, tf] of Object.entries(list)) visit(Number(row), Number(tf))
  }
}

async function keywordRankSharded(index, query, { k = 8, maxShards } = {}) {
  const vocab = index.bm25Vocab
  const vocabTerms = vocab?.terms || null
  const terms = extractQueryTerms(query, vocabTerms)
  if (!terms.length) return []

  const docCount = vocab?.doc_count ?? index.routing?.bm25?.doc_count ?? Math.max(index.count, 1)
  const avgdl = vocab?.avgdl ?? index.routing?.bm25?.avgdl ?? 100
  const k1 = vocab?.k1 ?? 1.5
  const b = vocab?.b ?? 0.75

  const workScores = new Map()
  const termIdf = new Map()

  if (vocabTerms) {
    for (const term of terms) {
      if (!Object.prototype.hasOwnProperty.call(vocabTerms, term)) continue
      const { idf, works } = parseVocabEntry(vocabTerms[term], docCount)
      if (idf > 0) termIdf.set(term, idf)
      const baseWeight = idf > 0 ? idf : 0.1
      for (let r = 0; r < works.length; r++) {
        const item = works[r]
        const workId = Array.isArray(item) ? item[0] : item
        const weight = Array.isArray(item) ? (Number(item[1]) || 1) : (1 / (1 + r * 0.1))
        if (!index.shards.has(workId)) continue
        workScores.set(workId, (workScores.get(workId) || 0) + baseWeight * weight)
      }
    }
  }

  // Always check works.json metadata for exact work-id/report-number hits, and
  // use it as the shard router when bm25-vocab.json is absent.
  const queryLower = (query || '').toLowerCase()
  const workMeta = getWorkMetaTerms(index)
  for (const [workId, meta] of workMeta.entries()) {
    if (!index.shards.has(workId)) continue
    let metaScore = 0
    if ((meta.idLower && queryLower.includes(meta.idLower)) ||
        (meta.numLower && queryLower.includes(meta.numLower))) {
      metaScore += 5
    }
    if (!vocabTerms) {
      for (const term of terms) {
        if (meta.tokens.has(term)) metaScore += 1
      }
    }
    if (metaScore > 0) {
      workScores.set(workId, (workScores.get(workId) || 0) + metaScore)
    }
  }

  const shardLimit = maxShards ?? index.routing?.bm25?.max_shards ?? 12
  const candidateWorkIds = [...workScores.entries()]
    .sort((a, b) => b[1] - a[1] || (a[0] < b[0] ? -1 : a[0] > b[0] ? 1 : 0))
    .slice(0, shardLimit)
    .map(([id]) => id)
  if (!candidateWorkIds.length) return []

  const loaded = await Promise.all(
    candidateWorkIds.map((workId) => loadShard(index, workId, { passages: true, bm25: true })),
  )

  const scored = []
  for (let sIdx = 0; sIdx < loaded.length; sIdx++) {
    const shard = loaded[sIdx]
    if (!shard?.passages?.length) continue
    const workId = candidateWorkIds[sIdx]
    const work = index.works.get(workId) || null
    const doc = index.documents.get(workId) || null
    const passages = shard.passages
    const bm25 = shard.bm25

    if (bm25?.postings) {
      const lengths = bm25.doc_lengths || bm25.lengths || []
      const rowScores = new Map()
      for (const term of terms) {
        const postings = bm25.postings[term]
        if (!postings) continue
        const idf = termIdf.get(term) ?? Math.log(1 + (docCount + 0.5) / 1.5)
        iterPostings(postings, (row, tf) => {
          const passage = passages[row]
          if (!passage || passage.searchable === false || tf <= 0) return
          const dl = lengths[row] ?? avgdl
          const denom = tf + k1 * (1 - b + b * (dl / (avgdl || 1)))
          const contribution = idf * ((tf * (k1 + 1)) / denom)
          rowScores.set(row, (rowScores.get(row) || 0) + contribution)
        })
      }
      for (const [row, score] of rowScores.entries()) {
        if (score > 0) {
          scored.push({ score, passage: passages[row], document: doc, work, index })
        }
      }
    } else {
      // Fallback: score fetched shard passages directly when bm25.json is absent.
      const termSet = new Set(terms)
      for (let row = 0; row < passages.length; row++) {
        const passage = passages[row]
        if (passage.searchable === false) continue
        const tokens = words(passage.text || '')
        const dl = tokens.length || 1
        const tfMap = new Map()
        for (const tok of tokens) {
          if (termSet.has(tok)) tfMap.set(tok, (tfMap.get(tok) || 0) + 1)
        }
        if (!tfMap.size) continue
        let score = 0
        for (const [term, tf] of tfMap.entries()) {
          const idf = termIdf.get(term) ?? 1
          const denom = tf + k1 * (1 - b + b * (dl / (avgdl || 1)))
          score += idf * ((tf * (k1 + 1)) / denom)
        }
        if (score > 0) {
          scored.push({ score, passage, document: doc, work, index })
        }
      }
    }
  }

  scored.sort((a, b) => b.score - a.score || (a.passage.id < b.passage.id ? -1 : a.passage.id > b.passage.id ? 1 : 0))
  return scored.slice(0, k)
}

/**
 * Weighted Reciprocal Rank Fusion combining semantic and keyword hits.
 * Works on both flat (`clio-static-search`) and sharded (`clio-static-record`)
 * indexes, running semantic and keyword retrieval in parallel.
 */
export async function hybridRank(
  index,
  query,
  queryVector,
  { k = 8, nprobe, maxShards, rrfK = 60, semanticWeight = 0.7, keywordWeight = 0.3 } = {},
) {
  const pool = Math.max(k * 3, 24)
  const [semHits, kwHits] = await Promise.all([
    rank(index, queryVector, { k: pool, nprobe, maxShards }),
    keywordRank(index, query, { k: pool, maxShards }),
  ])
  const byId = new Map()
  const add = (hits, weight, field) => {
    for (let i = 0; i < hits.length; i++) {
      const hit = hits[i]
      const key = hit.passage?.id ?? `${hit.document?.id || ''}:${i}`
      let entry = byId.get(key)
      if (!entry) {
        entry = { ...hit, score: 0, semanticScore: null, keywordScore: null }
        byId.set(key, entry)
      }
      entry.score += weight / (rrfK + i + 1)
      entry[field] = hit.score
    }
  }
  add(semHits, semanticWeight, 'semanticScore')
  add(kwHits, keywordWeight, 'keywordScore')
  return [...byId.values()]
    .sort((a, b) => b.score - a.score ||
      (String(a.passage?.id) < String(b.passage?.id) ? -1 : String(a.passage?.id) > String(b.passage?.id) ? 1 : 0))
    .slice(0, k)
}

// ── Where a passage is on the web ──────────────────────────────────────────
// passageLink and readerLink live in clio-common.js, shared with the other
// components; they are exported from here too, as before.

// ── The model ──────────────────────────────────────────────────────────────

/**
 * transformers.js from the site's own files, set up to load models only from
 * the site: the layout an export made as a whole site has (vendor/ holds the
 * library and its WebAssembly runtime, models/<model>/ the model). Returns
 * the library's module; pass its `pipeline` to transformersEmbedder with
 * `model: manifest.embedding.browser.bundled.model`.
 *
 * `base` is the folder holding vendor/ and models/; by default the page's.
 * It may be on another origin (an assets host or CDN that sends CORS
 * headers): the model is then read from there as a remote host.
 */
export async function localTransformers({ vendor = './vendor/', models = './models/', base, load } = {}) {
  const root = base || globalThis.document?.baseURI || globalThis.location?.href
  const at = (path, file = '') => new URL(file, new URL(path, root)).href
  const library = await (load || ((url) => import(url)))(at(vendor, 'transformers.min.js'))
  const { env } = library
  const modelsUrl = new URL(models, root)
  const here = globalThis.location?.origin
  if (here && modelsUrl.origin !== here) {
    // Another origin: transformers.js reads it as a model hub of its own.
    env.allowLocalModels = false
    env.allowRemoteModels = true
    env.remoteHost = modelsUrl.href
    env.remotePathTemplate = '{model}/'
  } else {
    env.allowRemoteModels = false
    env.allowLocalModels = true
    // A path on this site, never a full http(s) URL: given a URL, transformers.js
    // 4.3.2 skips its check that a local file exists, decides the model has no
    // tokenizer, and every query fails (the model itself still loads).
    env.localModelPath = modelsUrl.pathname
  }
  // Both files named outright: the loader ships as .js, not the .mjs the
  // library would look for, because many servers send .mjs as text/plain.
  env.backends.onnx.wasm.wasmPaths = {
    mjs: at(vendor, 'ort-wasm-simd-threaded.asyncify.js'),
    wasm: at(vendor, 'ort-wasm-simd-threaded.asyncify.wasm'),
  }
  return library
}

/**
 * An embedder built on transformers.js. Pass its `pipeline` function; the
 * model, pooling and query prefix come from the manifest. `dtype` should stay
 * 'fp32' or 'fp16': 'q8' is a third of the download and fails the probe.
 */
export async function transformersEmbedder(manifest, { pipeline, model, dtype, options = {} }) {
  const embedding = manifest.embedding
  const name = model || embedding.browser.model
  const extractor = await pipeline('feature-extraction', name, { dtype: dtype || embedding.browser.dtype, ...options })
  return {
    model: name,
    async embed(text) {
      const output = await extractor((embedding.query_prefix || '') + text,
        { pooling: embedding.pooling, normalize: true })
      return Array.from(output.data)
    },
  }
}

// ── Searching ──────────────────────────────────────────────────────────────

/**
 * Load an export and return `search(query, { k })`. `embedder` is an object
 * with `embed(text)`, or a function of the manifest that returns one (so the
 * model is only fetched once the manifest says which). When the model is
 * missing, fails to load or is not the right one, `search.semantic` is false,
 * `search.reason` says why, and searches fall back to keywords.
 *
 * Leave `embedder` out to start with keywords at once, and call
 * `search.upgrade(embedder)` later (when the visitor first uses the box, say)
 * to switch to search by meaning without loading the files again.
 */
export async function createSearch(baseUrl, { embedder, fetch: fetchFn, minProbeCosine, verify, hybrid } = {}) {
  const index = await loadIndex(baseUrl, { fetch: fetchFn, verify })
  let ready = null
  const search = async (query, { k = 10, mode, nprobe, maxShards } = {}) => {
    if (!ready || mode === 'keyword') return keywordRank(index, query, { k, maxShards })
    // Kept for a page that compares the query with something else of its own
    // (the published answers, say) without embedding it twice.
    search.lastVector = await ready.embed(query)
    if (mode === 'semantic') return rank(index, search.lastVector, { k, nprobe, maxShards })
    const useHybrid = mode === 'hybrid' ||
      (mode == null && (hybrid === true || (hybrid !== false && index.sharded && Boolean(index.bm25Vocab))))
    if (useHybrid) return hybridRank(index, query, search.lastVector, { k, nprobe, maxShards })
    return rank(index, search.lastVector, { k, nprobe, maxShards })
  }
  const hasVectors = index.sharded
    ? Boolean(index.routingVectors && index.shards.size > 0)
    : Boolean(index.vectors)
  search.index = index
  search.semantic = false
  search.canUseMeaning = Boolean(hasVectors && index.manifest.embedding?.browser)
  search.reason = search.canUseMeaning ? 'No embedding model was given.'
    : (index.manifest.embedding?.reason || 'This export has no vectors, so it is searched by keyword.')
  search.embedder = null
  search.upgrade = async (next) => {
    if (!search.canUseMeaning) return false
    try {
      const built = typeof next === 'function' ? await next(index.manifest) : next
      await checkModel(index.manifest, built, { minProbeCosine })
      ready = built
      search.embedder = built
      search.semantic = true
      search.reason = ''
    } catch (error) {
      search.reason = error.message
    }
    return search.semantic
  }
  if (embedder) await search.upgrade(embedder)
  return search
}

/**
 * Several exports searched as one (each made with createSearch). When every
 * one is searched by meaning with the same model, the query is embedded once
 * and the scores are compared directly; otherwise all are searched by keyword,
 * since a keyword score and a similarity cannot be compared.
 */
export function combineSearches(searches) {
  const sameModel = () => {
    const models = new Set(searches.map((s) => s.index.manifest.embedding.signature || s.index.manifest.embedding.model))
    return models.size === 1 && searches.every((s) => s.semantic)
  }
  const combined = async (query, { k = 10 } = {}) => {
    let hits
    if (searches.length && sameModel()) {
      const vector = await searches[0].embedder.embed(query)
      combined.lastVector = vector
      hits = (await Promise.all(searches.map((s) => rank(s.index, vector, { k })))).flat()
    } else {
      combined.lastVector = null
      hits = (await Promise.all(searches.map((s) => keywordRank(s.index, query, { k })))).flat()
    }
    return hits.sort((a, b) => b.score - a.score).slice(0, k)
  }
  Object.defineProperty(combined, 'semantic', { get: () => searches.length > 0 && sameModel() })
  combined.searches = searches
  return combined
}
