/*! Clio static search: <clio-source-map> element. MIT License. https://github.com/jordanboyce/clio */
// Visual source-highlighting graphic for a Clio static export.
// Shows the collection's sources as miniature page tiles with smooth curved
// SVG connector arcs from the top anchor down to every matched or highlighted
// source, hit badges, folder grouping, and a hover/focus passage peek card.
//
//   <script type="module" src="/assets/handbook/clio-source-map.js"></script>
//   <clio-source-map src="/assets/handbook/search/"></clio-source-map>
//
// Modes:
//   1. Dynamic: automatically listens for clio-search-results and clio-chat-turn
//      events on the page (or on the element matched by `for="#selector"`).
//   2. Static graphic: pass highlight="docId1 docId2" (ids or file names) and
//      optional caption="..." to render a visual spotlight of specific sources.
//   3. Collection atlas: with no active query or highlight, shows all sources.
//
// Attributes (all optional):
//   src         export folder (default: search/ beside this file)
//   for         CSS selector of a <clio-search> or <clio-chat> to sync with
//   highlight   space- or comma-separated source ids or filenames to highlight
//   caption     heading / summary line for static highlight mode
//   max         maximum tiles to display at once (default 24)
//   grouped     "true" to start grouped by folder when folders exist
//   target      link target (_self or _blank)
//
// Events: clio-source-map-ready ({ total, matched }), clio-source-select ({ documentId, source }).

import {
  BASE_STYLE, adoptStyles, addition, el, emit, folderOf, loadListed, loadManifest, passageLink,
} from './clio-common.js'

const SVG_NS = 'http://www.w3.org/2000/svg'

const STYLE = `
:host { display: block; margin: 1rem 0; }
.header { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: .5rem; margin-bottom: .5rem; font-size: .82em; }
.summary { color: var(--clio-muted, GrayText); font-weight: 500; font-variant-numeric: tabular-nums; }
.controls { display: flex; flex-wrap: wrap; align-items: center; gap: .35rem; }
.btn {
  font: inherit; font-size: .92em; padding: .22em .6em; border-radius: var(--clio-radius, .4em);
  border: 1px solid var(--clio-border, currentColor); background: transparent; color: inherit; cursor: pointer;
}
.btn[aria-pressed="true"] {
  border-color: var(--clio-accent, LinkText); color: var(--clio-accent, LinkText); font-weight: 600;
}
.btn:hover { opacity: .88; }
.canvas {
  position: relative; border: 1px solid var(--clio-border, rgba(128,128,128,.35));
  border-radius: calc(var(--clio-radius, .4em) + .2em);
  background: var(--clio-surface, rgba(128,128,128,.05));
  padding: 1.45rem .85rem .85rem; overflow: hidden;
}
.origin {
  position: absolute; top: 0; left: 50%; transform: translate(-50%, -50%);
  width: 10px; height: 10px; border-radius: 999px;
  background: var(--clio-accent, LinkText); opacity: .55; pointer-events: none;
}
svg.arcs {
  position: absolute; inset: 0; width: 100%; height: 100%; pointer-events: none; z-index: 1;
}
path.arc {
  fill: none; stroke: var(--clio-accent, LinkText); stroke-width: 1.5; stroke-opacity: .38;
  transition: stroke-opacity .18s ease, stroke-width .18s ease;
}
path.arc.focused { stroke-opacity: .92; stroke-width: 2.3; }
.groups { position: relative; z-index: 2; display: flex; flex-direction: column; gap: .9rem; }
.group-head {
  display: flex; justify-content: space-between; align-items: center; gap: .5rem;
  font-size: .75em; color: var(--clio-muted, GrayText); margin-bottom: .35rem;
}
.group-name { font-weight: 600; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.grid {
  position: relative; z-index: 2;
  display: grid; grid-template-columns: repeat(auto-fill, minmax(7.6rem, 1fr)); gap: .6rem;
}
.tile {
  position: relative; display: flex; flex-direction: column; align-items: center; gap: .4rem;
  width: 100%; box-sizing: border-box; text-align: center; font: inherit; color: inherit;
  padding: .6rem .5rem; border-radius: var(--clio-radius, .45em);
  border: 1px solid var(--clio-border, rgba(128,128,128,.3));
  background: var(--clio-background, Canvas); cursor: pointer;
  transition: transform .16s ease, border-color .16s ease, opacity .16s ease, box-shadow .16s ease;
}
.tile.unmatched { opacity: .56; }
.tile.unmatched:hover, .tile.unmatched:focus-visible { opacity: .92; }
.tile.matched {
  border-color: var(--clio-accent, LinkText);
  box-shadow: 0 2px 10px -4px rgba(0, 0, 0, .18);
  opacity: 1;
}
.tile.matched:hover, .tile.matched:focus-visible { transform: translateY(-2px); }
.tile.active {
  border-width: 2px;
  box-shadow: 0 0 0 2px var(--clio-mark, rgba(29, 78, 216, .18));
}
.badge {
  position: absolute; top: .32rem; right: .35rem; min-width: 1.25rem; height: 1.25rem;
  padding: 0 .3rem; border-radius: 999px; font-size: .7em; font-weight: 700; line-height: 1.25rem;
  background: var(--clio-accent, LinkText); color: var(--clio-background, #fff);
  font-variant-numeric: tabular-nums;
}
.mini-page {
  width: 2rem; height: 2.5rem; border-radius: 3px; padding: .28rem .26rem; box-sizing: border-box;
  border: 1px solid var(--clio-border, rgba(128,128,128,.45));
  display: flex; flex-direction: column; gap: .2rem; justify-content: flex-start;
  background: var(--clio-surface, rgba(128,128,128,.04));
}
.tile.matched .mini-page {
  border-color: var(--clio-accent, LinkText);
  background: var(--clio-mark, rgba(253, 230, 138, .25));
}
.mini-line { height: 2px; border-radius: 1px; background: currentColor; opacity: .28; }
.tile.matched .mini-line { opacity: .55; }
.mini-line.t { width: 65%; height: 3px; opacity: .45; }
.mini-line.f { width: 100%; }
.mini-line.m { width: 82%; }
.mini-line.s { width: 54%; }
.tile-title {
  font-size: .76em; line-height: 1.28; max-width: 100%;
  display: -webkit-box; -webkit-line-clamp: 2; -webkit-box-orient: vertical; overflow: hidden;
  word-break: break-word;
}
.tile.matched .tile-title { font-weight: 600; }
.tile-meta {
  font-size: .68em; color: var(--clio-muted, GrayText); text-transform: uppercase;
  letter-spacing: .02em; font-variant-numeric: tabular-nums;
}
.peek {
  position: relative; z-index: 2; margin-top: .75rem; padding: .6rem .75rem;
  border-radius: var(--clio-radius, .4em);
  border: 1px solid var(--clio-border, rgba(128,128,128,.35));
  background: var(--clio-background, Canvas); font-size: .82em;
}
.peek-head { display: flex; flex-wrap: wrap; align-items: baseline; justify-content: space-between; gap: .4rem; }
.peek-title { font-weight: 600; }
.peek-text { margin: .3rem 0 0; line-height: 1.45; }
.overflow-note {
  position: relative; z-index: 2; margin-top: .55rem; font-size: .75em;
  color: var(--clio-muted, GrayText); text-align: center;
}
@media (prefers-reduced-motion: reduce) {
  .tile, path.arc { transition: none; }
}
`

function shortTitle(doc) {
  const raw = String(doc?.title || doc?.name || doc?.id || 'Source')
  const slash = raw.lastIndexOf('/')
  return slash >= 0 ? raw.slice(slash + 1) : raw
}

function pageHint(pages, format) {
  if (!pages || !pages.length) return ''
  const isPdf = String(format || '').toLowerCase() === 'pdf'
  if (pages.length === 1) return isPdf ? `p. ${pages[0]}` : `§${pages[0]}`
  const shown = pages.slice(0, 2).join(', ')
  return `${isPdf ? 'pp.' : '§'} ${shown}${pages.length > 2 ? '…' : ''}`
}

function summarizeHits(hits = []) {
  const byId = new Map()
  for (const hit of hits || []) {
    const docId = hit?.passage?.document_id || hit?.document?.id || hit?.document_id
    if (!docId) continue
    const page = Number.isFinite(hit?.passage?.page) && hit.passage.page > 0 ? hit.passage.page : null
    const text = String(hit?.passage?.text || hit?.text || '').replace(/\s+/g, ' ').trim()
    const snippet = text.length > 240 ? text.slice(0, 239).trimEnd() + '…' : text
    let row = byId.get(docId)
    if (!row) {
      row = { id: docId, count: 1, pages: page != null ? [page] : [], snippet, topHit: hit }
      byId.set(docId, row)
    } else {
      row.count += 1
      if (page != null && !row.pages.includes(page)) row.pages.push(page)
    }
  }
  for (const row of byId.values()) row.pages.sort((a, b) => a - b)
  return byId
}

export class ClioSourceMap extends HTMLElement {
  static get observedAttributes() { return ['src', 'highlight', 'caption', 'max', 'grouped'] }

  constructor() {
    super()
    const root = this.attachShadow({ mode: 'open' })
    this.$status = el('p', { part: 'status', className: 'status', role: 'status', 'aria-live': 'polite' })
    this.$header = el('div', { part: 'header', className: 'header' })
    this.$summary = el('span', { part: 'summary', className: 'summary' })
    this.$controls = el('div', { part: 'controls', className: 'controls' })
    this.$header.append(this.$summary, this.$controls)

    this.$canvas = el('div', { part: 'canvas', className: 'canvas' })
    this.$origin = el('span', { className: 'origin', 'aria-hidden': 'true' })
    this.$svg = document.createElementNS(SVG_NS, 'svg')
    this.$svg.setAttribute('class', 'arcs')
    this.$svg.setAttribute('aria-hidden', 'true')
    this.$body = el('div')
    this.$peek = el('div', { part: 'peek', className: 'peek', hidden: true })
    this.$overflow = el('div', { className: 'overflow-note', hidden: true })
    this.$canvas.append(this.$origin, this.$svg, this.$body, this.$peek, this.$overflow)

    root.append(this.$status, this.$header, this.$canvas)
    adoptStyles(root, BASE_STYLE, STYLE)

    this.manifest = null
    this.insights = null
    this.sourceCards = new Map()
    this.hitsById = new Map()
    this.activeQuery = ''
    this.activeSourceId = ''
    this.focusedId = ''
    this.matchedOnly = false
    this.grouped = false
    this.tileElements = new Map()
    this._onSearchResults = (e) => this.handleEvent(e, 'search')
    this._onChatTurn = (e) => this.handleEvent(e, 'chat')
    this._ro = null
  }

  connectedCallback() {
    this.grouped = this.getAttribute('grouped') === 'true'
    this.bindEvents()
    if (typeof ResizeObserver !== 'undefined') {
      this._ro = new ResizeObserver(() => this.drawArcs())
      this._ro.observe(this.$canvas)
    }
    this.load()
  }

  disconnectedCallback() {
    this.unbindEvents()
    this._ro?.disconnect()
  }

  attributeChangedCallback(name) {
    if (!this.isConnected) return
    if (name === 'src') this.load()
    else {
      if (name === 'grouped') this.grouped = this.getAttribute('grouped') === 'true'
      this.applyStaticHighlight()
      this.render()
    }
  }

  bindEvents() {
    this.unbindEvents()
    const targetSel = this.getAttribute('for')
    const target = targetSel ? document.querySelector(targetSel) : document
    this._eventTarget = target || document
    this._eventTarget.addEventListener('clio-search-results', this._onSearchResults)
    this._eventTarget.addEventListener('clio-chat-turn', this._onChatTurn)
  }

  unbindEvents() {
    if (!this._eventTarget) return
    this._eventTarget.removeEventListener('clio-search-results', this._onSearchResults)
    this._eventTarget.removeEventListener('clio-chat-turn', this._onChatTurn)
    this._eventTarget = null
  }

  handleEvent(event, kind) {
    const detail = event.detail || {}
    if (kind === 'search') {
      this.activeQuery = (detail.query || '').trim()
      this.hitsById = this.activeQuery ? summarizeHits(detail.hits || []) : new Map()
      if (!this.activeQuery) this.applyStaticHighlight()
    } else if (kind === 'chat') {
      this.activeQuery = (detail.query || '').trim()
      if (detail.hits?.length) {
        this.hitsById = summarizeHits(detail.hits)
      } else if (detail.answer?.citations?.length) {
        const mapped = detail.answer.citations.map((c) => ({
          passage: { id: c.id, document_id: c.document_id, page: c.page, text: c.text },
          document: (this.manifest?.documents || []).find((d) => d.id === c.document_id),
          index: { baseUrl: this.manifest?.baseUrl },
        }))
        this.hitsById = summarizeHits(mapped)
      } else {
        this.hitsById = new Map()
      }
    }
    this.activeSourceId = ''
    this.focusedId = ''
    this.render()
  }

  /** Programmatically highlight specific source ids (or clear with []). */
  highlightSources(ids = [], { caption = '' } = {}) {
    this.activeQuery = caption || ''
    const next = new Map()
    for (const raw of ids || []) {
      const doc = this.resolveDoc(raw)
      if (doc) next.set(doc.id, { id: doc.id, count: 1, pages: [], snippet: this.sourceCards.get(doc.id)?.excerpt || '', topHit: null })
    }
    this.hitsById = next
    this.render()
  }

  resolveDoc(token) {
    const t = String(token || '').trim()
    if (!t || !this.manifest?.documents) return null
    return this.manifest.documents.find((d) => d.id === t || d.name === t || d.title === t) || null
  }

  applyStaticHighlight() {
    const raw = (this.getAttribute('highlight') || '').trim()
    if (!raw || !this.manifest) return
    const tokens = raw.split(/[\s,]+/).filter(Boolean)
    const next = new Map()
    for (const tok of tokens) {
      const doc = this.resolveDoc(tok)
      if (doc) {
        next.set(doc.id, {
          id: doc.id,
          count: 0,
          pages: [],
          snippet: this.sourceCards.get(doc.id)?.excerpt || '',
          topHit: null,
        })
      }
    }
    this.hitsById = next
  }

  async load() {
    const turn = (this.turn = (this.turn || 0) + 1)
    this.$status.textContent = 'Loading sources…'
    this.$canvas.hidden = true
    this.$header.hidden = true
    try {
      const manifest = await loadManifest(folderOf(this, 'src', 'search/', import.meta.url))
      if (turn !== this.turn) return
      this.manifest = manifest
      this.sourceCards = new Map()
      const show = addition(manifest, 'showcase')
      if (show?.file) {
        try {
          const insights = await loadListed(manifest, show.file)
          if (turn !== this.turn) return
          this.insights = insights
          for (const s of insights.sources || []) this.sourceCards.set(s.id, s)
        } catch {
          this.insights = null
        }
      }
      this.applyStaticHighlight()
      this.$status.textContent = ''
      this.$canvas.hidden = false
      this.$header.hidden = false
      this.render()
      emit(this, 'clio-source-map-ready', {
        total: (manifest.documents || []).length,
        matched: this.hitsById.size,
      })
    } catch (error) {
      if (turn !== this.turn) return
      this.$status.textContent = error.message
      this.$canvas.hidden = true
      this.$header.hidden = true
    }
  }

  linkFor(doc, hit) {
    if (hit?.topHit) {
      const url = passageLink(hit.topHit)
      if (url) return url
    }
    return passageLink({ document: doc, passage: {}, index: { baseUrl: this.manifest?.baseUrl } })
  }

  buildTile(doc) {
    const hit = this.hitsById.get(doc.id) || null
    const matched = Boolean(hit)
    const active = this.activeSourceId === doc.id
    const btn = el('button', {
      type: 'button',
      part: matched ? 'tile tile-matched' : 'tile',
      className: `tile ${matched ? 'matched' : 'unmatched'}${active ? ' active' : ''}`,
      'data-source-id': doc.id,
      'data-matched': matched ? 'true' : 'false',
      'aria-pressed': active ? 'true' : 'false',
      title: doc.title || doc.name,
    })

    if (matched && hit.count > 0) {
      btn.append(el('span', { className: 'badge', title: `${hit.count} matching passage${hit.count === 1 ? '' : 's'}` }, String(hit.count)))
    }

    const mini = el('span', { className: 'mini-page', 'aria-hidden': 'true' })
    mini.append(
      el('span', { className: 'mini-line t' }),
      el('span', { className: 'mini-line f' }),
      el('span', { className: 'mini-line m' }),
      el('span', { className: 'mini-line s' }),
    )
    btn.append(mini)

    btn.append(el('span', { className: 'tile-title' }, shortTitle(doc)))
    const metaParts = []
    if (doc.format) metaParts.push(doc.format)
    const hint = matched ? pageHint(hit.pages, doc.format) : (doc.pages > 1 ? `${doc.pages}p` : '')
    if (hint) metaParts.push(hint)
    if (metaParts.length) btn.append(el('span', { className: 'tile-meta' }, metaParts.join(' · ')))

    const onEnter = () => {
      this.focusedId = doc.id
      this.renderPeek(doc, hit)
      this.updateArcFocus()
    }
    btn.addEventListener('mouseenter', onEnter)
    btn.addEventListener('focus', onEnter)
    btn.addEventListener('click', () => {
      this.activeSourceId = this.activeSourceId === doc.id ? '' : doc.id
      this.focusedId = this.activeSourceId || doc.id
      emit(this, 'clio-source-select', { documentId: this.activeSourceId || null, source: this.activeSourceId ? doc : null })
      this.render()
    })
    this.tileElements.set(doc.id, btn)
    return btn
  }

  renderPeek(doc, hit) {
    if (!doc) {
      this.$peek.hidden = true
      return
    }
    const card = this.sourceCards.get(doc.id)
    const snippet = hit?.snippet || card?.excerpt || ''
    const href = this.linkFor(doc, hit)
    if (!snippet && !href) {
      this.$peek.hidden = true
      return
    }
    this.$peek.replaceChildren()
    const head = el('div', { className: 'peek-head' })
    head.append(el('span', { className: 'peek-title' }, doc.title || doc.name))
    if (href) {
      const attrs = { href }
      const target = this.getAttribute('target')
      if (target) {
        attrs.target = target
        if (target === '_blank') attrs.rel = 'noopener'
      }
      head.append(el('a', attrs, hit?.topHit ? 'Open passage →' : 'Open source →'))
    }
    this.$peek.append(head)
    if (snippet) this.$peek.append(el('p', { className: 'peek-text' }, snippet))
    this.$peek.hidden = false
  }

  render() {
    const docs = this.manifest?.documents || []
    if (!docs.length) return
    const maxTiles = Math.max(1, Number(this.getAttribute('max')) || 24)
    const matchedCount = this.hitsById.size
    const hasFolders = docs.some((d) => Boolean(d.folder))

    // Summary line
    const caption = this.getAttribute('caption')
    if (caption && matchedCount > 0 && !this.activeQuery) {
      this.$summary.textContent = `${caption} · ${matchedCount} of ${docs.length} source${docs.length === 1 ? '' : 's'}`
    } else if (matchedCount > 0) {
      const totalHits = [...this.hitsById.values()].reduce((n, h) => n + (h.count || 0), 0)
      const hitsLabel = totalHits > 0 ? ` · ${totalHits} passage${totalHits === 1 ? '' : 's'}` : ''
      this.$summary.textContent = `${matchedCount} of ${docs.length} source${docs.length === 1 ? '' : 's'} highlighted${hitsLabel}`
    } else {
      this.$summary.textContent = `${docs.length} source${docs.length === 1 ? '' : 's'} in this collection`
    }

    // Header controls
    this.$controls.replaceChildren()
    if (matchedCount > 0 && matchedCount < docs.length) {
      const allBtn = el('button', { type: 'button', className: 'btn', 'aria-pressed': String(!this.matchedOnly) }, 'All')
      allBtn.addEventListener('click', () => { this.matchedOnly = false; this.render() })
      const matBtn = el('button', { type: 'button', className: 'btn', 'aria-pressed': String(this.matchedOnly) }, 'Highlighted')
      matBtn.addEventListener('click', () => { this.matchedOnly = true; this.render() })
      this.$controls.append(allBtn, matBtn)
    }
    if (hasFolders) {
      const grpBtn = el('button', { type: 'button', className: 'btn', 'aria-pressed': String(this.grouped) }, 'By folder')
      grpBtn.addEventListener('click', () => { this.grouped = !this.grouped; this.render() })
      this.$controls.append(grpBtn)
    }

    // Select visible tiles (guaranteed to include every matched source)
    let visible = []
    if (this.matchedOnly && matchedCount > 0) {
      visible = docs.filter((d) => this.hitsById.has(d.id))
    } else {
      const seen = new Set()
      for (const d of docs) {
        if (visible.length >= maxTiles) break
        visible.push(d)
        seen.add(d.id)
      }
      for (const d of docs) {
        if (!this.hitsById.has(d.id) || seen.has(d.id)) continue
        const swap = visible.findLastIndex((x) => !this.hitsById.has(x.id))
        if (swap >= 0) visible[swap] = d
        else visible.push(d)
        seen.add(d.id)
      }
    }

    this.tileElements.clear()
    this.$body.replaceChildren()
    if (this.grouped && hasFolders) {
      const wrap = el('div', { className: 'groups' })
      const buckets = new Map()
      for (const d of visible) {
        const key = d.folder || 'General'
        if (!buckets.has(key)) buckets.set(key, [])
        buckets.get(key).push(d)
      }
      const ordered = [...buckets.entries()].sort((a, b) => {
        const am = a[1].filter((d) => this.hitsById.has(d.id)).length
        const bm = b[1].filter((d) => this.hitsById.has(d.id)).length
        if (bm !== am) return bm - am
        if (a[0] === 'General') return 1
        if (b[0] === 'General') return -1
        return a[0].localeCompare(b[0])
      })
      for (const [folder, items] of ordered) {
        const sec = el('div')
        const head = el('div', { className: 'group-head' })
        const mc = items.filter((d) => this.hitsById.has(d.id)).length
        head.append(
          el('span', { className: 'group-name' }, folder),
          el('span', {}, matchedCount > 0 ? `${mc}/${items.length} highlighted` : `${items.length}`),
        )
        const grid = el('div', { className: 'grid', role: 'list' })
        for (const d of items) grid.append(this.buildTile(d))
        sec.append(head, grid)
        wrap.append(sec)
      }
      this.$body.append(wrap)
    } else {
      const grid = el('div', { className: 'grid', role: 'list' })
      for (const d of visible) grid.append(this.buildTile(d))
      this.$body.append(grid)
    }

    const overflow = docs.length - visible.length
    if (overflow > 0 && !this.matchedOnly) {
      this.$overflow.textContent = `+${overflow} more source${overflow === 1 ? '' : 's'} not shown`
      this.$overflow.hidden = false
    } else {
      this.$overflow.hidden = true
    }

    // Peek card for active or top matched source
    const peekId = this.activeSourceId || this.focusedId || (matchedCount > 0 ? [...this.hitsById.keys()][0] : '')
    const peekDoc = peekId ? docs.find((d) => d.id === peekId) : null
    this.renderPeek(peekDoc, peekDoc ? this.hitsById.get(peekDoc.id) : null)

    this.$origin.hidden = matchedCount === 0
    requestAnimationFrame(() => this.drawArcs())
  }

  drawArcs() {
    while (this.$svg.firstChild) this.$svg.removeChild(this.$svg.firstChild)
    if (!this.hitsById.size) return
    const box = this.$canvas.getBoundingClientRect()
    if (!box.width || !box.height) return
    this.$svg.setAttribute('viewBox', `0 0 ${box.width.toFixed(1)} ${box.height.toFixed(1)}`)
    const ox = box.width / 2
    const oy = 0
    for (const id of this.hitsById.keys()) {
      const node = this.tileElements.get(id)
      if (!node) continue
      const r = node.getBoundingClientRect()
      const tx = r.left - box.left + r.width / 2
      const ty = r.top - box.top
      const dx = tx - ox
      const dy = Math.max(16, ty - oy)
      const c1x = ox + dx * 0.42
      const c1y = oy + Math.min(28, dy * 0.25)
      const c2x = tx - dx * 0.08
      const c2y = ty - dy * 0.42
      const path = document.createElementNS(SVG_NS, 'path')
      path.setAttribute('d', `M ${ox.toFixed(1)} ${oy.toFixed(1)} C ${c1x.toFixed(1)} ${c1y.toFixed(1)}, ${c2x.toFixed(1)} ${c2y.toFixed(1)}, ${tx.toFixed(1)} ${ty.toFixed(1)}`)
      path.setAttribute('class', id === this.focusedId || id === this.activeSourceId ? 'arc focused' : 'arc')
      path.setAttribute('data-source-id', id)
      this.$svg.appendChild(path)
    }
  }

  updateArcFocus() {
    const focus = this.activeSourceId || this.focusedId
    for (const p of this.$svg.querySelectorAll('path.arc')) {
      p.setAttribute('class', p.getAttribute('data-source-id') === focus ? 'arc focused' : 'arc')
    }
  }
}

if (!customElements.get('clio-source-map')) customElements.define('clio-source-map', ClioSourceMap)
