import { praOn } from '../utils/praFormat'
import { ref } from 'vue'
import { defineStore } from 'pinia'

// Global UI feedback: the toast stack and the backend-unreachable flag.
//
// Before this store existed, ~15 failure paths (collection CRUD, share
// create/revoke, job cancel, stats) logged to the console and showed the
// user nothing. Every surface now reports through here; the Toaster
// component in App.vue renders the stack. Deliberately flat API — a
// message string and a type cover every call site we have.
export const useUiStore = defineStore('ui', () => {
  const toasts = ref([])
  // True while requests are failing at the network layer (server down or
  // unreachable). Cleared by the first response that makes it through.
  const offline = ref(false)
  // D2: a request came back 401. One sign-in prompt for the whole app, and
  // background polling stops until the page is reloaded after signing in.
  const authRequired = ref(false)
  // Onboarding hand-off: pulses the Add Sources control after provider
  // setup completes with an empty collection; cleared on first interaction.
  const highlightAddSources = ref(false)
  // Bumped by any surface that added or removed sources outside the Sources
  // panel (the sample set, for one); the panel reloads its list on change.
  const sourcesVersion = ref(0)
  function sourcesChanged() {
    sourcesVersion.value++
  }

  // Which Library view is showing (library | map | reviews | write); the
  // ribbon can open the Library straight onto its citation map or reviews.
  const researchView = ref('library')

  // The PRA model viewer (PraViewer.vue), when a PRA source is open:
  // { documentId, collectionId, filename, focus }. App.vue shows it over the
  // current tab, which keeps its state underneath.
  const praViewer = ref(null)
  function openPra({ documentId, collectionId = 'default', filename = '', focus = null }) {
    if (!documentId || !praOn.value) return  // PRA models are off on this server
    praViewer.value = { documentId, collectionId, filename, focus, openedAt: Date.now() }
  }
  function closePra() {
    praViewer.value = null
  }

  // Split-Pane Engineering Workbench (EngineeringWorkbench.vue) for PRA-to-Evidence traceability.
  const workbench = ref(null)
  function openWorkbench({ project = '', eventId = '', citationId = '', collectionId = 'default' } = {}) {
    if (!praOn.value) return
    praViewer.value = null
    workbench.value = { project, eventId, citationId, collectionId, openedAt: Date.now() }
  }
  function closeWorkbench() {
    workbench.value = null
    if (typeof window !== 'undefined' && window.location.pathname.startsWith('/workbench/')) {
      window.history.replaceState({}, '', '/')
    }
  }

  // A request to open Settings on one section ({ id, at }): any view can
  // ask, App.vue switches to Settings and the section scrolls into view.
  // "Connect a model" always lands on the providers (C3).
  const settingsRequest = ref(null)
  function openSettings(id) {
    settingsRequest.value = { id, at: Date.now() }
  }
  function connectModel() {
    openSettings('providers')
  }
  // Any view may ask to open another ({ tab, at }); App.vue switches.
  const viewRequest = ref(null)
  function openView(tab) {
    viewRequest.value = { tab, at: Date.now() }
  }

  // Cross-tab handoffs: jump directly into the Library graph (optionally with
  // Find matches lit up) or open the Export modal scoped to the current selection.
  const graphHighlightFind = ref(false)
  function openGraph({ highlightFind = false } = {}) {
    graphHighlightFind.value = Boolean(highlightFind)
    researchView.value = 'map'
    openView('research')
  }

  const exportRequest = ref(null)
  function openExport(collection, { mode = 'portable', scoped = false } = {}) {
    if (!collection) return
    exportRequest.value = { collection, mode, scoped: Boolean(scoped), at: Date.now() }
  }

  // D5: one confirm dialog for the whole app (ConfirmDialog.vue).
  //   if (!(await ui.confirm({ title, message, confirmLabel, danger }))) return
  // Resolves true for the confirm button, false for Cancel, Escape or the
  // backdrop. A second request while one is open answers the first "No".
  const confirmRequest = ref(null)
  // D6: { label, text } to show for a manual copy when the browser would not copy.
  const manualCopy = ref(null)
  function confirm({ title, message = '', confirmLabel = 'Confirm', cancelLabel = 'Cancel', danger = false } = {}) {
    settleConfirm(false)
    return new Promise((resolve) => {
      confirmRequest.value = { title, message, confirmLabel, cancelLabel, danger, resolve }
    })
  }
  function settleConfirm(value) {
    const pending = confirmRequest.value
    confirmRequest.value = null
    pending?.resolve(Boolean(value))
  }

  let nextId = 1

  // `action`: { label, run } renders one button on the toast ("Undo all");
  // pressing it runs the action and dismisses the toast. A toast with an
  // action asks for a decision, so it stays until it is answered or closed
  // unless its caller sets a duration (C8).
  function notify(message, type = 'info', { action = null, duration = action ? 0 : 4000 } = {}) {
    const id = nextId++
    toasts.value.push({ id, message, type, action })
    if (duration > 0) {
      setTimeout(() => dismiss(id), duration)
    }
    return id
  }

  function dismiss(id) {
    const i = toasts.value.findIndex((t) => t.id === id)
    if (i !== -1) toasts.value.splice(i, 1)
  }

  // Normalized-error helper: accepts anything a catch block receives —
  // the interceptor's {status, message}, an axios error, or a plain Error.
  function toastError(err, fallback = 'Something went wrong') {
    // Only a sentence reaches the reader: an error object with no message
    // of its own (or a validation list) falls back, never "[object Object]".
    const detail = err?.response?.data?.detail
    const message =
      (typeof err === 'string' && err)
      || (typeof err?.message === 'string' && err.message)
      || (typeof detail === 'string' && detail)
      || fallback
    // Errors linger a little longer than info toasts.
    return notify(message, 'error', { duration: 6000 })
  }

  return { toasts, offline, authRequired, confirmRequest, confirm, settleConfirm, manualCopy, viewRequest, openView, graphHighlightFind, openGraph, exportRequest, openExport, highlightAddSources, sourcesVersion, sourcesChanged, researchView, praViewer, openPra, closePra, workbench, openWorkbench, closeWorkbench, notify, dismiss, toastError, settingsRequest, openSettings, connectModel }
})
