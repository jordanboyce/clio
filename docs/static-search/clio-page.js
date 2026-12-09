/*! Clio static search: the search page's own script. MIT License. https://github.com/jordanboyce/clio */
// Loaded by index.html, so the page needs no inline script and can carry a
// Content-Security-Policy that allows none. Automatically activates the Source
// Map, Simulated Chat, Knowledge Graph, and Highlights panels when the export
// carries those additions.
import './clio-search.js'
import { addition, el, loadListed, passageLink } from './clio-common.js'

const searchBox = document.querySelector('clio-search')
const titleEl = document.getElementById('title')
const descEl = document.getElementById('description')
const metaEl = document.getElementById('meta')
const viewsNav = document.getElementById('views')
const panelSearch = document.getElementById('panel-search')
const panelChat = document.getElementById('panel-chat')
const panelGraph = document.getElementById('panel-graph')
const panelHighlights = document.getElementById('panel-highlights')
const sourceMapSlot = document.getElementById('search-source-map')

function showView(id, tabs, panels) {
  for (const [k, btn] of tabs) btn.setAttribute('aria-selected', String(k === id))
  for (const [k, panel] of panels) panel.hidden = k !== id
}

searchBox?.addEventListener('clio-search-ready', async (event) => {
  const manifest = event.target.searches?.[0]?.index?.manifest
  if (!manifest) return

  const name = manifest.collection?.name
  if (name) {
    titleEl.textContent = `Search ${name}`
    document.title = `Search ${name}`
  }
  const desc = (manifest.collection?.description || '').trim()
  if (desc && descEl) {
    descEl.textContent = desc
    descEl.hidden = false
  }

  // Quiet collection facts and links to included reader/reference additions.
  if (metaEl) {
    const docs = (manifest.documents || []).length
    const passages = manifest.passages?.count || 0
    metaEl.replaceChildren(el('span', {}, `${docs} source${docs === 1 ? '' : 's'} · ${passages.toLocaleString()} passages`))
    const adds = manifest.additions || {}
    if (adds.reader?.contents) metaEl.append(el('a', { href: `search/${adds.reader.contents}` }, 'Browse sources'))
    if (adds.terms?.page) metaEl.append(el('a', { href: `search/${adds.terms.page}` }, 'Terms index'))
    if (adds.references?.page) metaEl.append(el('a', { href: `search/${adds.references.page}` }, 'References'))
    if (adds.changes?.page) metaEl.append(el('a', { href: `search/${adds.changes.page}` }, 'Changes'))
    if (adds.book?.epub) metaEl.append(el('a', { href: `search/${adds.book.epub}` }, 'EPUB'))
    metaEl.hidden = false
  }

  const hasShowcase = Boolean(addition(manifest, 'showcase'))
  const hasGraph = Boolean(addition(manifest, 'graph'))
  const hasAnswers = Boolean(addition(manifest, 'answers'))

  // Wire the visual source-highlighting graphic directly below the search box
  // whenever showcase or graph is exported.
  if ((hasShowcase || hasGraph) && sourceMapSlot && !sourceMapSlot.querySelector('clio-source-map')) {
    await import('./clio-source-map.js')
    sourceMapSlot.append(el('clio-source-map', { src: 'search/' }))
  }

  if (!hasShowcase && !hasGraph && !hasAnswers) return

  const tabs = new Map()
  const panels = new Map([
    ['search', panelSearch],
    ['chat', panelChat],
    ['graph', panelGraph],
    ['highlights', panelHighlights],
  ])
  const loaded = new Set(['search'])

  const addTab = (id, label, onFirstOpen) => {
    const btn = el('button', { type: 'button', role: 'tab', 'aria-selected': String(id === 'search'), 'data-view': id }, label)
    btn.addEventListener('click', async () => {
      showView(id, tabs, panels)
      if (!loaded.has(id) && onFirstOpen) {
        loaded.add(id)
        await onFirstOpen()
      }
    })
    tabs.set(id, btn)
    viewsNav.append(btn)
  }

  addTab('search', 'Search & sources')

  if (hasShowcase || hasAnswers) {
    addTab('chat', 'Ask & Q&A', async () => {
      await Promise.all([import('./clio-chat.js'), import('./clio-source-map.js')])
      const chat = el('clio-chat', { id: 'site-chat', src: 'search/' })
      const map = el('clio-source-map', { src: 'search/', for: '#site-chat' })
      panelChat.replaceChildren(chat, map)
    })
  }

  if (hasGraph) {
    addTab('graph', 'Knowledge graph', async () => {
      await import('./clio-graph.js')
      panelGraph.replaceChildren(el('clio-graph', { src: 'search/', height: '460px' }))
    })
  }

  if (hasShowcase) {
    addTab('highlights', 'Highlights', async () => {
      const entry = addition(manifest, 'showcase')
      if (!entry?.file) return
      const insights = await loadListed(manifest, entry.file)
      const docMap = new Map((manifest.documents || []).map((d) => [d.id, d]))
      panelHighlights.replaceChildren()
      if (insights.themes?.length) {
        panelHighlights.append(el('h2', { className: 'section-head' }, 'Key themes'))
        const pills = el('div', { className: 'theme-pills' })
        for (const t of insights.themes) {
          const btn = el('button', { type: 'button', className: 'theme-pill' }, `${t.label} (${t.passages})`)
          btn.addEventListener('click', () => {
            showView('search', tabs, panels)
            const input = searchBox?.shadowRoot?.querySelector('input')
            if (input) {
              input.value = t.label
              input.dispatchEvent(new Event('input', { bubbles: true }))
              input.focus()
            }
          })
          pills.append(btn)
        }
        panelHighlights.append(pills)
      }
      if (insights.highlights?.length) {
        panelHighlights.append(el('h2', { className: 'section-head' }, 'Source highlights'))
        const grid = el('div', { className: 'highlights-grid' })
        for (const h of insights.highlights) {
          const card = el('article', { className: 'hl-card' })
          const doc = docMap.get(h.document_id) || {}
          const href = passageLink({ document: doc, passage: { id: h.passage_id, page: h.page, text: h.text }, index: { baseUrl: manifest.baseUrl } })
          const title = el('div', { className: 'hl-title' })
          title.append(href ? el('a', { href }, h.title) : el('span', {}, h.title))
          card.append(title, el('p', { className: 'hl-text' }, h.text))
          const metaParts = []
          if (h.format) metaParts.push(h.format.toUpperCase())
          if (h.page) metaParts.push(`page ${h.page}`)
          if (h.tags?.length) metaParts.push(h.tags.join(' · '))
          if (metaParts.length) card.append(el('div', { className: 'hl-meta' }, metaParts.join(' · ')))
          grid.append(card)
        }
        panelHighlights.append(grid)
      }
    })
  }

  if (tabs.size > 1) viewsNav.hidden = false
}, { once: true })
