/*! Clio static search: <clio-graph> element. MIT License. https://github.com/jordanboyce/clio */
// Interactive knowledge graph for a Clio static export (include=graph).
// Renders Sources, Concepts, and People lenses from graph.json in a responsive,
// zero-dependency SVG canvas with pan/zoom, node inspection, search/chat
// highlighting, and optional SVG download.
//
//   <script type="module" src="/assets/handbook/clio-graph.js"></script>
//   <clio-graph src="/assets/handbook/search/" lens="sources"></clio-graph>
//
// Attributes (all optional):
//   src         export folder (default: search/ beside this file)
//   lens        initial lens: sources (default), concepts, or people
//   for         CSS selector of a <clio-search> or <clio-chat> to highlight from
//   highlight   space- or comma-separated source ids to highlight
//   height      canvas height in CSS units (default 380px)
//   exportable  if present (not "false"), shows a Download SVG button
//   target      link target (_self or _blank)
//
// Events: clio-graph-ready ({ lenses, stats }), clio-graph-select ({ lens, node }).

import {
  BASE_STYLE, adoptStyles, addition, el, emit, folderOf, loadListed, loadManifest, passageLink,
} from './clio-common.js'

const SVG_NS = 'http://www.w3.org/2000/svg'

// Cartographic ink palette (works cleanly on both light parchment and dark nocturne backgrounds).
const PALETTE = [
  '#2563eb', '#b45309', '#0f766e', '#9333ea', '#be123c', '#4d7c0f', '#0369a1', '#c2410c',
]

const STYLE = `
:host { display: block; margin: 1rem 0; }
.toolbar {
  display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between;
  gap: .5rem; margin-bottom: .5rem; font-size: .84em;
}
.lenses, .actions { display: flex; flex-wrap: wrap; align-items: center; gap: .35rem; }
.btn {
  font: inherit; font-size: .92em; padding: .24em .65em; border-radius: var(--clio-radius, .4em);
  border: 1px solid var(--clio-border, rgba(128,128,128,.45)); background: transparent; color: inherit; cursor: pointer;
}
.btn[aria-pressed="true"] {
  border-color: var(--clio-accent, LinkText); color: var(--clio-accent, LinkText); font-weight: 600;
}
.btn:hover { opacity: .88; }
.stage {
  position: relative; width: 100%; height: var(--clio-graph-height, 380px);
  border: 1px solid var(--clio-border, rgba(128,128,128,.35));
  border-radius: calc(var(--clio-radius, .4em) + .2em);
  background: var(--clio-surface, rgba(128,128,128,.04));
  overflow: hidden; touch-action: none;
}
svg { width: 100%; height: 100%; display: block; cursor: grab; user-select: none; }
svg.dragging { cursor: grabbing; }
.edge { stroke: currentColor; stroke-opacity: .18; stroke-linecap: round; transition: stroke-opacity .15s ease; }
.edge.cites { stroke-opacity: .3; }
.edge.highlighted { stroke: var(--clio-accent, LinkText); stroke-opacity: .72; }
.edge.dimmed { stroke-opacity: .06; }
.node { cursor: pointer; transition: opacity .15s ease; }
.node.dimmed { opacity: .2; }
.node circle { stroke: var(--clio-background, Canvas); stroke-width: 1.8; }
.node.selected circle, .node.highlighted circle {
  stroke: var(--clio-accent, LinkText); stroke-width: 2.8;
}
.node text {
  font-size: 11px; fill: currentColor; pointer-events: none;
  paint-order: stroke; stroke: var(--clio-background, Canvas); stroke-width: 3px; stroke-linejoin: round;
}
.legend {
  position: absolute; bottom: .45rem; left: .6rem; font-size: .72em;
  color: var(--clio-muted, GrayText); pointer-events: none;
}
.inspector {
  margin-top: .65rem; padding: .7rem .85rem;
  border: 1px solid var(--clio-border, rgba(128,128,128,.35));
  border-radius: var(--clio-radius, .4em);
  background: var(--clio-background, Canvas); font-size: .85em;
}
.inspector-head { display: flex; flex-wrap: wrap; align-items: baseline; justify-content: space-between; gap: .5rem; }
.inspector-title { font-weight: 600; font-size: 1.02em; }
.inspector-meta { color: var(--clio-muted, GrayText); font-size: .86em; margin: .25rem 0 .45rem; }
.pills { display: flex; flex-wrap: wrap; gap: .3rem; margin-top: .35rem; }
.pill {
  font: inherit; font-size: .8em; padding: .15em .55em; border-radius: 999px;
  border: 1px solid var(--clio-border, rgba(128,128,128,.4));
  background: var(--clio-surface, rgba(128,128,128,.06)); color: inherit; cursor: pointer;
}
.pill:hover { border-color: var(--clio-accent, LinkText); }
`

const LENS_LABELS = { sources: 'Sources', concepts: 'Concepts', people: 'People' }

export class ClioGraph extends HTMLElement {
  static get observedAttributes() { return ['src', 'lens', 'highlight', 'height'] }

  constructor() {
    super()
    const root = this.attachShadow({ mode: 'open' })
    this.$status = el('p', { part: 'status', className: 'status', role: 'status', 'aria-live': 'polite' })
    this.$toolbar = el('div', { part: 'toolbar', className: 'toolbar' })
    this.$lenses = el('div', { className: 'lenses', role: 'group', 'aria-label': 'Graph lens' })
    this.$actions = el('div', { className: 'actions' })
    this.$toolbar.append(this.$lenses, this.$actions)

    this.$stage = el('div', { part: 'stage', className: 'stage' })
    this.$svg = document.createElementNS(SVG_NS, 'svg')
    this.$svg.setAttribute('viewBox', '0 0 800 440')
    this.$svg.setAttribute('role', 'img')
    this.$svg.setAttribute('aria-label', 'Knowledge graph')
    this.$legend = el('div', { className: 'legend' })
    this.$stage.append(this.$svg, this.$legend)

    this.$inspector = el('div', { part: 'inspector', className: 'inspector', hidden: true })
    root.append(this.$status, this.$toolbar, this.$stage, this.$inspector)
    adoptStyles(root, BASE_STYLE, STYLE)

    this.manifest = null
    this.graph = null
    this.lens = 'sources'
    this.selectedId = null
    this.highlightedDocs = new Set()
    this.view = { x: 0, y: 0, w: 800, h: 440 }
    this._drag = null
    this._onSearchResults = (e) => this.handleQueryEvent(e, 'search')
    this._onChatTurn = (e) => this.handleQueryEvent(e, 'chat')
    this.setupPanZoom()
  }

  connectedCallback() {
    const h = this.getAttribute('height')
    if (h) this.style.setProperty('--clio-graph-height', h)
    this.bindEvents()
    this.load()
  }

  disconnectedCallback() { this.unbindEvents() }

  attributeChangedCallback(name) {
    if (!this.isConnected) return
    if (name === 'height') {
      this.style.setProperty('--clio-graph-height', this.getAttribute('height') || '380px')
    } else if (name === 'src') {
      this.load()
    } else if (name === 'lens' && this.graph) {
      this.setLens(this.getAttribute('lens') || 'sources')
    } else if (name === 'highlight' && this.graph) {
      this.applyHighlightAttr()
      this.renderGraph()
    }
  }

  bindEvents() {
    this.unbindEvents()
    const sel = this.getAttribute('for')
    this._eventTarget = (sel ? document.querySelector(sel) : document) || document
    this._eventTarget.addEventListener('clio-search-results', this._onSearchResults)
    this._eventTarget.addEventListener('clio-chat-turn', this._onChatTurn)
  }

  unbindEvents() {
    if (!this._eventTarget) return
    this._eventTarget.removeEventListener('clio-search-results', this._onSearchResults)
    this._eventTarget.removeEventListener('clio-chat-turn', this._onChatTurn)
    this._eventTarget = null
  }

  handleQueryEvent(event, kind) {
    const detail = event.detail || {}
    const ids = new Set()
    if (kind === 'search') {
      for (const hit of detail.hits || []) {
        const did = hit?.passage?.document_id || hit?.document?.id
        if (did) ids.add(did)
      }
    } else if (kind === 'chat') {
      for (const id of detail.sourceIds || []) ids.add(id)
      for (const hit of detail.hits || []) {
        const did = hit?.passage?.document_id || hit?.document?.id
        if (did) ids.add(did)
      }
    }
    this.highlightedDocs = ids
    this.renderGraph()
  }

  highlightSources(ids = []) {
    this.highlightedDocs = new Set(ids || [])
    this.renderGraph()
  }

  applyHighlightAttr() {
    const raw = (this.getAttribute('highlight') || '').trim()
    this.highlightedDocs = new Set(raw ? raw.split(/[\s,]+/).filter(Boolean) : [])
  }

  setupPanZoom() {
    this.$svg.addEventListener('pointerdown', (e) => {
      if (e.target.closest?.('.node')) return
      this._drag = { sx: e.clientX, sy: e.clientY, vx: this.view.x, vy: this.view.y }
      this.$svg.classList.add('dragging')
      this.$svg.setPointerCapture?.(e.pointerId)
    })
    this.$svg.addEventListener('pointermove', (e) => {
      if (!this._drag) return
      const rect = this.$svg.getBoundingClientRect()
      if (!rect.width || !rect.height) return
      const dx = (e.clientX - this._drag.sx) * (this.view.w / rect.width)
      const dy = (e.clientY - this._drag.sy) * (this.view.h / rect.height)
      this.view.x = this._drag.vx - dx
      this.view.y = this._drag.vy - dy
      this.applyViewBox()
    })
    const endDrag = () => {
      this._drag = null
      this.$svg.classList.remove('dragging')
    }
    this.$svg.addEventListener('pointerup', endDrag)
    this.$svg.addEventListener('pointercancel', endDrag)
    this.$svg.addEventListener('wheel', (e) => {
      e.preventDefault()
      const factor = e.deltaY > 0 ? 1.14 : 0.88
      this.zoom(factor)
    }, { passive: false })
  }

  zoom(factor) {
    const nw = Math.max(180, Math.min(2400, this.view.w * factor))
    const nh = Math.max(110, Math.min(1320, this.view.h * factor))
    const cx = this.view.x + this.view.w / 2
    const cy = this.view.y + this.view.h / 2
    this.view = { x: cx - nw / 2, y: cy - nh / 2, w: nw, h: nh }
    this.applyViewBox()
  }

  resetView() {
    this.view = { x: 0, y: 0, w: 800, h: 440 }
    this.applyViewBox()
  }

  applyViewBox() {
    this.$svg.setAttribute('viewBox', `${this.view.x.toFixed(1)} ${this.view.y.toFixed(1)} ${this.view.w.toFixed(1)} ${this.view.h.toFixed(1)}`)
  }

  async load() {
    const turn = (this.turn = (this.turn || 0) + 1)
    this.$status.textContent = 'Loading knowledge graph…'
    this.$toolbar.hidden = true
    this.$stage.hidden = true
    this.$inspector.hidden = true
    try {
      const manifest = await loadManifest(folderOf(this, 'src', 'search/', import.meta.url))
      const entry = addition(manifest, 'graph')
      if (!entry?.file) throw new Error('This export carries no knowledge graph.')
      const graph = await loadListed(manifest, entry.file)
      if (turn !== this.turn) return
      this.manifest = manifest
      this.graph = graph
      const avail = graph.available_lenses || ['sources']
      const wanted = this.getAttribute('lens') || 'sources'
      this.lens = avail.includes(wanted) ? wanted : avail[0]
      this.applyHighlightAttr()
      this.$status.textContent = ''
      this.$toolbar.hidden = false
      this.$stage.hidden = false
      this.renderToolbar()
      this.renderGraph()
      emit(this, 'clio-graph-ready', { lenses: avail, stats: graph.stats })
    } catch (error) {
      if (turn !== this.turn) return
      this.$status.textContent = error.message
      this.hidden = true
    }
  }

  setLens(next) {
    if (!this.graph?.lenses?.[next]) return
    this.lens = next
    this.selectedId = null
    this.resetView()
    this.renderToolbar()
    this.renderGraph()
  }

  renderToolbar() {
    const avail = this.graph?.available_lenses || ['sources']
    this.$lenses.replaceChildren()
    for (const id of avail) {
      const count = (this.graph.lenses[id]?.nodes || []).length
      const btn = el('button', {
        type: 'button',
        className: 'btn',
        'aria-pressed': String(this.lens === id),
        'data-lens': id,
      }, `${LENS_LABELS[id] || id} (${count})`)
      btn.addEventListener('click', () => this.setLens(id))
      this.$lenses.append(btn)
    }

    this.$actions.replaceChildren()
    const zIn = el('button', { type: 'button', className: 'btn', 'aria-label': 'Zoom in', title: 'Zoom in' }, '+')
    zIn.addEventListener('click', () => this.zoom(0.82))
    const zOut = el('button', { type: 'button', className: 'btn', 'aria-label': 'Zoom out', title: 'Zoom out' }, '−')
    zOut.addEventListener('click', () => this.zoom(1.22))
    const zReset = el('button', { type: 'button', className: 'btn', title: 'Reset view' }, 'Reset')
    zReset.addEventListener('click', () => { this.selectedId = null; this.resetView(); this.renderGraph() })
    this.$actions.append(zIn, zOut, zReset)

    if (this.getAttribute('exportable') !== 'false') {
      const dl = el('button', { type: 'button', className: 'btn', title: 'Download SVG graphic' }, 'SVG')
      dl.addEventListener('click', () => this.downloadSvg())
      this.$actions.append(dl)
    }
  }

  downloadSvg() {
    const clone = this.$svg.cloneNode(true)
    clone.setAttribute('xmlns', SVG_NS)
    clone.setAttribute('viewBox', '0 0 800 440')
    const blob = new Blob([new XMLSerializer().serializeToString(clone)], { type: 'image/svg+xml;charset=utf-8' })
    const url = URL.createObjectURL(blob)
    const a = el('a', { href: url, download: `${this.lens}-graph.svg` })
    a.click()
    setTimeout(() => URL.revokeObjectURL(url), 1000)
  }

  matchingNodes(nodes) {
    const matched = new Set()
    if (!this.highlightedDocs.size) return matched
    for (const n of nodes) {
      if (this.lens === 'sources') {
        if (this.highlightedDocs.has(n.id)) matched.add(n.id)
      } else if (Array.isArray(n.doc_ids)) {
        if (n.doc_ids.some((id) => this.highlightedDocs.has(id))) matched.add(n.id)
      }
    }
    return matched
  }

  renderGraph() {
    const data = this.graph?.lenses?.[this.lens]
    if (!data) return
    const nodes = data.nodes || []
    const edges = data.edges || []
    while (this.$svg.firstChild) this.$svg.removeChild(this.$svg.firstChild)

    // Arrowhead marker for citation edges
    const defs = document.createElementNS(SVG_NS, 'defs')
    const marker = document.createElementNS(SVG_NS, 'marker')
    marker.setAttribute('id', 'clio-arrow')
    marker.setAttribute('viewBox', '0 -4 8 8')
    marker.setAttribute('refX', '14')
    marker.setAttribute('refY', '0')
    marker.setAttribute('markerWidth', '6')
    marker.setAttribute('markerHeight', '6')
    marker.setAttribute('orient', 'auto')
    const arrow = document.createElementNS(SVG_NS, 'path')
    arrow.setAttribute('d', 'M0,-3.5L7,0L0,3.5')
    arrow.setAttribute('fill', 'currentColor')
    arrow.setAttribute('fill-opacity', '0.45')
    marker.appendChild(arrow)
    defs.appendChild(marker)
    this.$svg.appendChild(defs)

    const nodeById = new Map(nodes.map((n) => [n.id, n]))
    const adj = new Map(nodes.map((n) => [n.id, new Set()]))
    for (const e of edges) {
      adj.get(e.source)?.add(e.target)
      adj.get(e.target)?.add(e.source)
    }

    const queryMatched = this.matchingNodes(nodes)
    const focusSet = new Set()
    if (this.selectedId && nodeById.has(this.selectedId)) {
      focusSet.add(this.selectedId)
      for (const nb of adj.get(this.selectedId) || []) focusSet.add(nb)
    } else if (queryMatched.size) {
      for (const id of queryMatched) {
        focusSet.add(id)
        for (const nb of adj.get(id) || []) focusSet.add(nb)
      }
    }
    const hasFocus = focusSet.size > 0

    const px = (n) => 40 + (n.x ?? 0.5) * 720
    const py = (n) => 35 + (n.y ?? 0.5) * 370

    // Edges layer
    const edgeGroup = document.createElementNS(SVG_NS, 'g')
    for (const e of edges) {
      const a = nodeById.get(e.source)
      const b = nodeById.get(e.target)
      if (!a || !b) continue
      const line = document.createElementNS(SVG_NS, 'line')
      line.setAttribute('x1', px(a).toFixed(1))
      line.setAttribute('y1', py(a).toFixed(1))
      line.setAttribute('x2', px(b).toFixed(1))
      line.setAttribute('y2', py(b).toFixed(1))
      const lit = hasFocus && focusSet.has(e.source) && focusSet.has(e.target)
      const cls = `edge ${e.kind || ''}${lit ? ' highlighted' : (hasFocus ? ' dimmed' : '')}`
      line.setAttribute('class', cls)
      line.setAttribute('stroke-width', String(Math.min(3.2, 1 + Math.log1p(Number(e.weight || 1)))))
      if (e.kind === 'cites') line.setAttribute('marker-end', 'url(#clio-arrow)')
      edgeGroup.appendChild(line)
    }
    this.$svg.appendChild(edgeGroup)

    // Choose which labels to display by default so large graphs stay legible.
    const ranked = [...nodes].sort((a, b) => (b.degree || 0) - (a.degree || 0) || (b.passages || 0) - (a.passages || 0))
    const labelSet = new Set(ranked.slice(0, Math.min(18, nodes.length)).map((n) => n.id))
    for (const id of focusSet) labelSet.add(id)

    // Nodes layer
    const nodeGroup = document.createElementNS(SVG_NS, 'g')
    for (const n of nodes) {
      const cx = px(n)
      const cy = py(n)
      const r = Math.max(5.5, Math.min(15, 5.5 + Math.sqrt(n.degree || 0) * 2.2 + (n.cited_by || 0) * 0.6))
      const g = document.createElementNS(SVG_NS, 'g')
      const isSelected = n.id === this.selectedId
      const isHit = queryMatched.has(n.id)
      const dimmed = hasFocus && !focusSet.has(n.id)
      g.setAttribute('class', `node${isSelected ? ' selected' : ''}${isHit ? ' highlighted' : ''}${dimmed ? ' dimmed' : ''}`)
      g.setAttribute('data-node-id', n.id)
      g.setAttribute('tabindex', '0')
      g.setAttribute('role', 'button')
      g.setAttribute('aria-label', n.label)

      const circle = document.createElementNS(SVG_NS, 'circle')
      circle.setAttribute('cx', cx.toFixed(1))
      circle.setAttribute('cy', cy.toFixed(1))
      circle.setAttribute('r', r.toFixed(1))
      circle.setAttribute('fill', PALETTE[(n.community || 0) % PALETTE.length])
      g.appendChild(circle)

      if (labelSet.has(n.id)) {
        const label = document.createElementNS(SVG_NS, 'text')
        label.setAttribute('x', cx.toFixed(1))
        label.setAttribute('y', (cy + r + 12).toFixed(1))
        label.setAttribute('text-anchor', 'middle')
        const raw = String(n.label || n.id)
        label.textContent = raw.length > 26 ? raw.slice(0, 25).trimEnd() + '…' : raw
        g.appendChild(label)
      }

      const select = () => {
        this.selectedId = this.selectedId === n.id ? null : n.id
        this.renderGraph()
        emit(this, 'clio-graph-select', { lens: this.lens, node: this.selectedId ? n : null })
      }
      g.addEventListener('click', select)
      g.addEventListener('keydown', (ev) => {
        if (ev.key === 'Enter' || ev.key === ' ') { ev.preventDefault(); select() }
      })
      nodeGroup.appendChild(g)
    }
    this.$svg.appendChild(nodeGroup)

    this.$legend.textContent = `${nodes.length} node${nodes.length === 1 ? '' : 's'} · ${edges.length} link${edges.length === 1 ? '' : 's'}` +
      (queryMatched.size ? ` · ${queryMatched.size} highlighted` : '')
    this.renderInspector(nodeById, adj)
  }

  renderInspector(nodeById, adj) {
    const node = this.selectedId ? nodeById.get(this.selectedId) : null
    if (!node) {
      this.$inspector.hidden = true
      return
    }
    this.$inspector.replaceChildren()
    const head = el('div', { className: 'inspector-head' })
    head.append(el('span', { className: 'inspector-title' }, node.label))
    if (this.lens === 'sources') {
      const href = passageLink({ document: node, passage: {}, index: { baseUrl: this.manifest?.baseUrl } })
      if (href) {
        const attrs = { href }
        const target = this.getAttribute('target')
        if (target) {
          attrs.target = target
          if (target === '_blank') attrs.rel = 'noopener'
        }
        head.append(el('a', attrs, 'Open source →'))
      }
    }
    this.$inspector.append(head)

    const facts = []
    if (node.format) facts.push(node.format.toUpperCase())
    if (node.year) facts.push(String(node.year))
    if (node.pages) facts.push(`${node.pages} page${node.pages === 1 ? '' : 's'}`)
    if (node.passages) facts.push(`${node.passages} passage${node.passages === 1 ? '' : 's'}`)
    if (node.documents) facts.push(`${node.documents} source${node.documents === 1 ? '' : 's'}`)
    if (node.cited_by) facts.push(`cited by ${node.cited_by}`)
    if (node.degree) facts.push(`${node.degree} connection${node.degree === 1 ? '' : 's'}`)
    if (facts.length) this.$inspector.append(el('div', { className: 'inspector-meta' }, facts.join(' · ')))

    if (node.terms?.length) {
      this.$inspector.append(el('div', { className: 'meta' }, `Key terms: ${node.terms.join(', ')}`))
    }

    const neighbors = [...(adj.get(node.id) || [])].map((id) => nodeById.get(id)).filter(Boolean).slice(0, 10)
    if (neighbors.length) {
      const pills = el('div', { className: 'pills' })
      for (const nb of neighbors) {
        const p = el('button', { type: 'button', className: 'pill' }, nb.label)
        p.addEventListener('click', () => {
          this.selectedId = nb.id
          this.renderGraph()
          emit(this, 'clio-graph-select', { lens: this.lens, node: nb })
        })
        pills.append(p)
      }
      this.$inspector.append(pills)
    }
    this.$inspector.hidden = false
  }
}

if (!customElements.get('clio-graph')) customElements.define('clio-graph', ClioGraph)
