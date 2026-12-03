// The ribbon: the column of icons down the left edge, as in Obsidian.
//
// Every destination and the everyday actions sit here, one click away.
// Which items show, and in what order, is the reader's choice (right-click
// the ribbon → Customize). The layout is a per-browser preference, so it
// lives in localStorage and survives updates: items added in a later
// release are appended to a saved layout rather than lost.

// Grouped by purpose — asking, working with sources, sharing them, quick
// actions — and the ribbon draws a quiet divider where the group changes, so
// Ask and Find read as the primary pair rather than two icons among twelve.
// `hidden` marks the ones off by default: each is reachable elsewhere (the
// Library's own tabs, the command palette), so the default ribbon
// stays short and anyone who wants them can switch them on.
//
// Ids are stored in saved layouts, so they never change: the Library item is
// still `research` (its tab was called Research before R9) and the citation
// map is still `graph`.
// C4 (roadmap U5): the default ribbon is Ask, Find, Library and Connect, with
// their names, and "More" holds the rest. A layout someone saved keeps its
// own choices; only the default changed.
export const RIBBON_ITEMS = [
  { id: 'chat', label: 'Ask', tab: 'chat', group: 'ask' },
  { id: 'search', label: 'Find', tab: 'search', group: 'ask' },
  { id: 'research', label: 'Library', tab: 'research', view: 'library', group: 'work' },
  { id: 'graph', label: 'Library map', tab: 'research', view: 'map', group: 'work', hidden: true },
  { id: 'reviews', label: 'Reviews', tab: 'research', view: 'reviews', group: 'work', hidden: true },
  { id: 'cite', label: 'Cite & check', tab: 'research', view: 'write', group: 'work', hidden: true },
  { id: 'generate', label: 'Reports', tab: 'generate', group: 'work', hidden: true },
  { id: 'expertise', label: 'Saved instructions', tab: 'expertise', group: 'work', hidden: true },
  { id: 'tasks', label: 'Tasks & skills', tab: 'tasks', group: 'work', hidden: true },
  { id: 'mcp', label: 'Connect', tab: 'mcp', group: 'share' },
  { id: 'collections', label: 'Collections', tab: 'collections', group: 'share', hidden: true },
  { id: 'admin', label: 'Administration', tab: 'admin', adminOnly: true, group: 'share', hidden: true },
  // Sources has its own Add entry point; one is enough by default.
  { id: 'add-sources', label: 'Add sources', action: 'add-sources', group: 'actions', hidden: true },
  { id: 'new-chat', label: 'New chat', action: 'new-chat', group: 'actions', hidden: true },
  { id: 'notes', label: 'Notes and tools', action: 'notes', group: 'actions', hidden: true },
  { id: 'palette', label: 'Command palette', action: 'palette', group: 'actions', hidden: true },
]

// The app's tabs by their internal id. The Library tab's id is `research`
// (saved as the last open tab, and in old links); `library` is its name
// since R9 and is accepted wherever a tab is named, such as ?tab=library.
export const TABS = ['chat', 'search', 'generate', 'research', 'expertise', 'tasks', 'mcp', 'admin', 'settings', 'collections']
// The words people see, as used in URLs (#/find, ?tab=connect), as well as
// the Library's name since R9.
const TAB_ALIASES = { library: 'research', ask: 'chat', find: 'search', connect: 'mcp', reports: 'generate' }

/** The internal tab id for a name from a link, storage or a caller; null when unknown. */
export function resolveTab(name) {
  const id = TAB_ALIASES[name] || name
  return TABS.includes(id) ? id : null
}

const STORAGE_KEY = 'clio_ribbon'
const KNOWN = new Set(RIBBON_ITEMS.map(i => i.id))

export function defaultLayout() {
  return {
    order: RIBBON_ITEMS.map(i => i.id),
    hidden: RIBBON_ITEMS.filter(i => i.hidden).map(i => i.id),
    // Names beside the icons by default (U5: nine unlabeled icons were the
    // complaint); icons alone stay a preference for people who know them.
    labels: true,
  }
}

/** A saved layout made valid against today's items. */
export function normalizeLayout(saved) {
  const base = defaultLayout()
  if (!saved || !Array.isArray(saved.order)) return base
  const order = saved.order.filter(id => KNOWN.has(id))
  for (const id of base.order) if (!order.includes(id)) order.push(id)
  const hidden = Array.isArray(saved.hidden) ? saved.hidden.filter(id => KNOWN.has(id)) : base.hidden
  // An item new since the layout was saved arrives with its default visibility.
  const savedIds = new Set(saved.order)
  for (const id of base.hidden) if (!savedIds.has(id) && !hidden.includes(id)) hidden.push(id)
  return { order: [...new Set(order)], hidden: [...new Set(hidden)], labels: Boolean(saved.labels) }
}

export function loadLayout() {
  try {
    return normalizeLayout(JSON.parse(localStorage.getItem(STORAGE_KEY) || 'null'))
  } catch {
    return defaultLayout()
  }
}

export function saveLayout(layout) {
  try {
    localStorage.setItem(STORAGE_KEY, JSON.stringify(normalizeLayout(layout)))
  } catch { /* a preference, not data */ }
}

/** Items in layout order, with the ones this person cannot use removed. */
export function ribbonItems(layout, { admin = false, chat = true } = {}) {
  const byId = Object.fromEntries(RIBBON_ITEMS.map(i => [i.id, i]))
  return normalizeLayout(layout).order
    .map(id => byId[id])
    .filter(item => (!item.adminOnly || admin) && (chat || (item.tab !== 'chat' && item.action !== 'new-chat')))
}

/** The items a layout hides, for the ribbon's "More" menu. */
export function moreItems(layout, options) {
  const hidden = new Set(normalizeLayout(layout).hidden)
  return ribbonItems(layout, options).filter(item => hidden.has(item.id))
}

export function visibleItems(layout, options) {
  const hidden = new Set(normalizeLayout(layout).hidden)
  return ribbonItems(layout, options).filter(item => !hidden.has(item.id))
}

export function moveItem(layout, id, delta) {
  const next = normalizeLayout(layout)
  const from = next.order.indexOf(id)
  const to = Math.max(0, Math.min(next.order.length - 1, from + delta))
  if (from < 0 || from === to) return next
  next.order.splice(to, 0, next.order.splice(from, 1)[0])
  return next
}

export function placeBefore(layout, id, beforeId) {
  const next = normalizeLayout(layout)
  const from = next.order.indexOf(id)
  if (from < 0 || id === beforeId) return next
  next.order.splice(from, 1)
  const to = beforeId ? next.order.indexOf(beforeId) : -1
  next.order.splice(to < 0 ? next.order.length : to, 0, id)
  return next
}

export function toggleHidden(layout, id) {
  const next = normalizeLayout(layout)
  next.hidden = next.hidden.includes(id) ? next.hidden.filter(x => x !== id) : [...next.hidden, id]
  return next
}

/** Is this item the place the app is showing now? */
/** Where a divider belongs: before an item whose group differs from the last. */
export function withDividers(items) {
  return items.map((item, i) => ({ item, divider: i > 0 && items[i - 1].group !== item.group }))
}

export function isActive(item, activeTab, researchView) {
  if (!item.tab || item.tab !== activeTab) return false
  return !item.view || item.view === researchView
}

/** Which shown item to light: the one for the exact place, else the Library
 *  for any of its views (the map, reviews and Cite & check have items of
 *  their own only when someone puts them on the ribbon). Null when none is
 *  shown, so "More" can light instead. */
export function activeItemId(shown, activeTab, researchView) {
  const exact = shown.find(item => isActive(item, activeTab, researchView))
  if (exact) return exact.id
  const library = shown.find(item => item.tab === activeTab && item.view === 'library')
  return library ? library.id : null
}
