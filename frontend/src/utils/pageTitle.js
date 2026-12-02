// The browser tab's title, and what a screen reader hears when the view
// changes: "Find · Agency records · Clio". With several Clio tabs open, the
// tab strip, the history list and a bookmark each say which view and which
// collection they are, instead of five tabs all called "Clio".

import { RIBBON_ITEMS } from './ribbon'

export const APP_NAME = 'Clio'

// Views that work on the open collection; the others (Settings, Connect,
// Administration, the collection list itself) are about the deployment.
const COLLECTION_VIEWS = new Set(['chat', 'search', 'research', 'generate'])

/** The name people see for a tab (and, in the Library, its view). */
export function viewLabel(tab, researchView = null) {
  if (tab === 'settings') return 'Settings'
  if (!tab) return ''
  const items = RIBBON_ITEMS.filter(i => i.tab === tab)
  if (!items.length) return ''
  if (tab === 'research') {
    return (items.find(i => i.view === researchView) || items.find(i => i.view === 'library') || items[0]).label
  }
  return items[0].label
}

/** The parts of the title, most specific first, without the product name. */
export function titleParts({ tab, researchView = null, collectionName = '' } = {}) {
  const parts = [viewLabel(tab, researchView)]
  if (COLLECTION_VIEWS.has(tab) && collectionName) parts.push(String(collectionName).trim())
  return parts.filter(Boolean)
}

/** "Find · Agency records · Clio" */
export function pageTitle(state) {
  return [...titleParts(state), APP_NAME].join(' · ')
}
