<template>
  <div class="max-w-3xl mx-auto space-y-4">
    <PageHeader
      title="Reports"
      subtitle="Turn this collection into a report grounded in the sources. Every claim cites the source it came from."
    />

    <template v-if="canEdit">
      <!-- Artifact type picker -->
      <div class="grid grid-cols-2 sm:grid-cols-3 gap-2">
        <button
          v-for="t in types"
          :key="t.type"
          class="text-left rounded-lg border p-3 transition-colors"
          :class="selectedType === t.type
            ? 'border-primary bg-primary/10'
            : 'border-base-300 bg-base-200/40 hover:bg-base-100'"
          :aria-pressed="selectedType === t.type"
          @click="selectedType = t.type"
        >
          <div class="font-medium text-sm">{{ t.label }}</div>
          <div class="text-xs text-base-content/60 mt-0.5">{{ t.description }}</div>
        </button>
      </div>

      <!-- Options -->
      <div class="space-y-2">
        <input
          v-model="focus"
          type="text"
          aria-label="Focus for the report"
          placeholder="Optional focus (e.g. a topic or a specific source)"
          class="input input-bordered input-sm w-full"
        />
        <textarea
          v-model="customInstructions"
          aria-label="Custom instructions for the report"
          rows="2"
          placeholder="Optional extra instructions"
          class="textarea textarea-bordered textarea-sm w-full"
        ></textarea>
      </div>

      <div class="flex flex-wrap items-center gap-x-3 gap-y-2">
        <button
          class="btn btn-primary btn-sm"
          :disabled="starting || !selectedType || !providerId"
          @click="generate"
        >
          <span v-if="starting" class="loading loading-spinner loading-xs" aria-hidden="true"></span>
          Generate
        </button>
        <template v-if="!providerId">
          <span class="text-xs text-base-content/70">A report is written by a model.</span>
          <button class="btn btn-xs" data-testid="reports-connect-model" @click="ui.connectModel()">Connect a model</button>
        </template>
        <span v-else class="text-xs text-base-content/60">
          Using {{ providerDisplayName(providerId) }}
        </span>
      </div>
    </template>

    <!-- Error -->
    <div v-if="error || listError" class="alert alert-error text-sm py-2" role="alert">
      {{ error || listError }}
    </div>

    <!-- The open artifact -->
    <div v-if="opened" class="rounded-lg border border-base-300 bg-base-100" data-testid="artifact-viewer">
      <div class="flex items-center justify-between gap-2 border-b border-base-300 px-4 py-2">
        <h3 class="font-semibold text-sm min-w-0 break-words">{{ opened.title }}</h3>
        <div class="flex gap-1 flex-shrink-0">
          <button class="btn btn-ghost btn-xs" @click="copyMarkdown">{{ copied ? 'Copied' : 'Copy' }}</button>
          <button class="btn btn-ghost btn-xs" @click="downloadMarkdown">Download</button>
          <a
            class="btn btn-ghost btn-xs"
            :href="pageHref"
            download
            title="One file with the report, the passages it cites and its sources, that opens with no network"
          >Download as a page</a>
          <a
            v-if="opened?.artifact_type === 'faq'"
            class="btn btn-ghost btn-xs"
            :href="`/api/artifacts/${encodeURIComponent(opened.id)}/cards?collection_id=${encodeURIComponent(collectionId)}`"
            download
            title="The questions and answers as cards Anki imports"
          >Study cards</a>
          <a
            v-if="opened?.artifact_type === 'briefing'"
            class="btn btn-ghost btn-xs"
            :href="`/api/artifacts/${encodeURIComponent(opened.id)}/slides?collection_id=${encodeURIComponent(collectionId)}`"
            download
            title="The briefing as slides, in Markdown for Marp or Reveal.js"
          >Slides</a>
          <button class="btn btn-ghost btn-xs" @click="closeArtifact">Close</button>
        </div>
      </div>

      <div v-if="opened.held" class="border-b border-base-300 bg-warning/10 px-4 py-2 text-xs">
        A source of this report is held for review, or was deleted while held. Only reviewers can see it.
      </div>
      <div v-if="opened.source_changes.length" class="border-b border-base-300 bg-warning/10 px-4 py-2 text-xs" data-testid="artifact-changes">
        Generated before these sources changed:
        <span v-for="(c, i) in opened.source_changes" :key="c.document_id">{{ i ? ', ' : ' ' }}{{ c.filename || 'a source' }} ({{ c.change }})</span>.
        It may no longer match them.
      </div>

      <!-- eslint-disable-next-line vue/no-v-html -- DOMPurify.sanitize in renderedContent -->
      <div class="prose prose-sm max-w-none p-4 text-sm artifact-markdown" v-html="renderedContent"></div>

      <div v-if="opened.sources.length" class="border-t border-base-300 px-4 py-3">
        <div class="text-xs font-semibold text-base-content/60 mb-1">Sources</div>
        <ul class="text-xs space-y-0.5">
          <li v-for="s in citedPages" :key="`${s.document_id}:${s.page_number}`" class="text-base-content/70">
            <a v-if="s.page_url" :href="s.page_url" target="_blank" class="link link-hover">
              {{ s.filename }}<span v-if="s.page_number"> · {{ locationLabel(s.filename, s.page_number) }}</span>
            </a>
            <span v-else>{{ s.filename }}<span v-if="s.page_number"> · {{ locationLabel(s.filename, s.page_number) }}</span></span>
          </li>
        </ul>
      </div>
    </div>

    <!-- Everything saved in this collection -->
    <section aria-label="Saved in this collection" class="space-y-2">
      <div class="flex items-center justify-between gap-2">
        <h3 class="text-sm font-semibold">Saved in this collection</h3>
        <template v-if="canEdit && artifacts.length > 1">
          <div v-if="confirmingAll" class="flex items-center gap-1">
            <button class="btn btn-xs btn-error" :disabled="deleting" data-testid="delete-all-reports-confirm" @click="removeAll">
              Delete all {{ artifacts.length }} permanently
            </button>
            <button class="btn btn-xs btn-ghost" @click="confirmingAll = false">Keep</button>
          </div>
          <button v-else class="btn btn-xs btn-ghost text-error" data-testid="delete-all-reports" @click="confirmingAll = true">
            Delete all
          </button>
        </template>
      </div>

      <p v-if="!loaded" class="text-sm text-base-content/60" role="status">Loading saved reports…</p>
      <p v-if="loaded && !artifacts.length && !listError" class="text-sm text-base-content/65" data-testid="artifacts-empty">
        Nothing yet.
        <template v-if="canEdit">Reports you make are kept here, even after you leave this page.</template>
        <template v-else>Reports generated by people with edit access will appear here.</template>
      </p>

      <ul v-if="artifacts.length" class="divide-y divide-base-300 rounded-lg border border-base-300">
        <li
          v-for="a in artifacts"
          :key="a.id"
          class="flex items-center gap-2 px-3 py-2"
          :class="{ 'bg-primary/10': openId === a.id }"
          data-testid="artifact-row"
        >
          <button
            class="flex-1 min-w-0 text-left disabled:cursor-default"
            :disabled="a.status !== 'done'"
            :aria-current="openId === a.id ? 'true' : undefined"
            @click="openArtifact(a.id)"
          >
            <span class="block text-sm font-medium truncate">{{ a.title }}</span>
            <span class="block text-xs text-base-content/60 truncate">
              {{ when(a.created_at) }}<template v-if="showCreator && a.created_by"> · {{ a.created_by }}</template>
            </span>
            <span v-if="a.status === 'failed'" class="block text-xs text-error break-words">{{ a.error }}</span>
          </button>

          <span v-if="isActive(a)" class="badge badge-sm badge-info gap-1 flex-shrink-0">
            <span class="loading loading-spinner loading-xs" aria-hidden="true"></span>
            {{ a.status === 'queued' ? 'Waiting' : 'Generating' }}
          </span>
          <span v-else-if="a.status === 'failed'" class="badge badge-sm badge-error flex-shrink-0">Failed</span>
          <span v-if="a.held" class="badge badge-sm badge-warning flex-shrink-0">Held</span>
          <span
            v-else-if="a.source_changes.length"
            class="badge badge-sm badge-warning badge-outline flex-shrink-0"
            :title="changeSummary(a)"
          >Sources changed</span>

          <template v-if="canEdit">
            <template v-if="confirmingId === a.id">
              <button class="btn btn-xs btn-error flex-shrink-0" :disabled="deleting" @click="remove(a)">Delete permanently</button>
              <button class="btn btn-xs btn-ghost flex-shrink-0" @click="confirmingId = null">Keep</button>
            </template>
            <button
              v-else
              class="btn btn-xs btn-ghost text-error flex-shrink-0"
              :aria-label="`Delete ${a.title}`"
              @click="confirmingId = a.id"
            >Delete</button>
          </template>
        </li>
      </ul>

      <p v-if="truncated" class="text-xs text-base-content/50">Showing the newest {{ artifacts.length }}.</p>
    </section>
  </div>
</template>

<script setup>
import { ref, computed, onBeforeUnmount, onMounted, watch } from 'vue'
import { marked } from 'marked'
import DOMPurify from 'dompurify'
import http from '../utils/http'
import { formatDateTime } from '../utils/format'
import PageHeader from './PageHeader.vue'
import { copyOrShow } from '../utils/clipboard'
import { locationLabel } from '../utils/fileTypes'
import { useCollectionStore } from '../stores/collectionStore'
import { useProviderStore } from '../stores/providerStore'
import { useUiStore } from '../stores/uiStore'
import { useSelectionStore } from '../stores/selectionStore'
import { useUserStore } from '../stores/userStore'
import {
  getAPIProviderName,
  buildProviderHeaders,
  getProviderDisplayName,
} from '../utils/aiProviders.js'

marked.setOptions({ gfm: true, breaks: true })

const POLL_MS = 2500

const collectionStore = useCollectionStore()
const selectionStore = useSelectionStore()
const userStore = useUserStore()
const ui = useUiStore()

const types = ref([])
const selectedType = ref('summary')
const focus = ref('')
const customInstructions = ref('')
const starting = ref(false)
const error = ref('')
const listError = ref('')
const copied = ref(false)

const artifacts = ref([])
const truncated = ref(false)
const loaded = ref(false)
const opened = ref(null)
const openId = ref(null)
const confirmingId = ref(null)
const confirmingAll = ref(false)
const deleting = ref(false)

// The one to open when it finishes, unless something else was opened first.
let openWhenDone = null
let pollTimer = null
let listSeq = 0
let openSeq = 0

const collectionId = computed(() => collectionStore.currentCollectionId)
const canEdit = computed(() => collectionStore.canEditCurrent)
const showCreator = computed(() => userStore.privateCollections)

// Generate has no per-surface override: it follows the app-wide default via
// the shared resolution chain and just displays "Using X". Reactivity comes
// from providerStore.version (bumped on every provider config write).
const providerStore = useProviderStore()
const providerId = computed(() => providerStore.activeProviderId)

const providerDisplayName = (id) => getProviderDisplayName(id)

const renderedContent = computed(() => {
  if (!opened.value?.content) return ''
  return DOMPurify.sanitize(marked.parse(String(opened.value.content)), { ADD_ATTR: ['target', 'rel'] })
})

// Several passages can come from one page; the list names each page once.
const citedPages = computed(() => {
  const pages = new Map()
  for (const s of opened.value?.sources || []) {
    const key = `${s.document_id}:${s.page_number}`
    if (!pages.has(key)) pages.set(key, s)
  }
  return [...pages.values()]
})

const isActive = (a) => a.status === 'queued' || a.status === 'running'

function when(iso) {
  return formatDateTime(iso, '')
}

function changeSummary(a) {
  return a.source_changes.map(c => `${c.filename || 'A source'} (${c.change})`).join(', ')
}

async function loadList() {
  clearTimeout(pollTimer)
  const mine = ++listSeq
  const requestedFor = collectionId.value
  try {
    const { data } = await http.get('/api/artifacts', { params: { collection_id: requestedFor } })
    if (mine !== listSeq) return
    artifacts.value = data.artifacts || []
    truncated.value = !!data.truncated
    loaded.value = true
    listError.value = ''
    settlePending()
  } catch (e) {
    if (mine !== listSeq) return
    loaded.value = true
    listError.value = e.message || 'Could not load the saved reports'
  }
  if (artifacts.value.some(isActive)) pollTimer = setTimeout(loadList, POLL_MS)
}

function settlePending() {
  if (!openWhenDone) return
  const artifact = artifacts.value.find(a => a.id === openWhenDone)
  if (artifact && isActive(artifact)) return
  const id = openWhenDone
  openWhenDone = null
  if (artifact?.status === 'done') openArtifact(id)
}

async function openArtifact(id) {
  const mine = ++openSeq
  openWhenDone = null
  openId.value = id
  error.value = ''
  try {
    const { data } = await http.get(`/api/artifacts/${id}`, { params: { collection_id: collectionId.value } })
    if (mine === openSeq) opened.value = data
  } catch (e) {
    if (mine !== openSeq) return
    closeArtifact()
    error.value = e.message || 'Could not open that report'
  }
}

function closeArtifact() {
  openSeq++
  openId.value = null
  opened.value = null
}

async function generate() {
  if (!selectedType.value || !providerId.value) return
  starting.value = true
  error.value = ''
  try {
    const { data } = await http.post('/api/artifacts', {
      artifact_type: selectedType.value,
      provider: getAPIProviderName(providerId.value),
      focus: focus.value || null,
      custom_instructions: customInstructions.value || null,
      // A report honours the same source selection as chat.
      document_ids: selectionStore.active ? selectionStore.currentIds : null,
    }, {
      params: { collection_id: collectionId.value },
      headers: buildProviderHeaders(providerId.value),
    })
    // A listing already on its way predates this row; drop it.
    listSeq++
    openWhenDone = data.id
    artifacts.value = [data, ...artifacts.value]
    clearTimeout(pollTimer)
    pollTimer = setTimeout(loadList, POLL_MS)
  } catch (e) {
    error.value = e.message || 'The report could not be generated'
  } finally {
    starting.value = false
  }
}

async function remove(artifact) {
  deleting.value = true
  error.value = ''
  try {
    await http.delete(`/api/artifacts/${artifact.id}`, { params: { collection_id: collectionId.value } })
    artifacts.value = artifacts.value.filter(a => a.id !== artifact.id)
    if (openId.value === artifact.id) closeArtifact()
    if (openWhenDone === artifact.id) openWhenDone = null
  } catch (e) {
    error.value = e.message || 'Could not delete that report'
  } finally {
    deleting.value = false
    confirmingId.value = null
  }
}

async function removeAll() {
  deleting.value = true
  error.value = ''
  try {
    await http.delete(`/api/collections/${encodeURIComponent(collectionId.value)}/outputs`, { params: { reports: true } })
    artifacts.value = []
    closeArtifact()
    openWhenDone = null
    // Ask again rather than assume: a report held from this person stays.
    await loadList()
  } catch (e) {
    error.value = e.message || 'Could not delete those reports'
  } finally {
    deleting.value = false
    confirmingAll.value = false
  }
}

const copyMarkdown = async () => {
  if (!opened.value?.content) return
  if (!(await copyOrShow(opened.value.content, 'Report'))) return
  copied.value = true
  setTimeout(() => (copied.value = false), 1500)
}

const pageHref = computed(() => opened.value
  ? `/api/artifacts/${encodeURIComponent(opened.value.id)}/page?collection_id=${encodeURIComponent(collectionId.value)}`
  : '#')

const downloadMarkdown = () => {
  if (!opened.value) return
  const blob = new Blob([opened.value.content], { type: 'text/markdown' })
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = `${(opened.value.title || 'artifact').replace(/[^a-z0-9]+/gi, '_').toLowerCase()}.md`
  a.click()
  URL.revokeObjectURL(url)
}

watch(collectionId, () => {
  closeArtifact()
  openWhenDone = null
  confirmingId.value = null
  error.value = ''
  listError.value = ''
  artifacts.value = []
  truncated.value = false
  loaded.value = false
  if (collectionId.value) loadList()
}, { immediate: true })

onMounted(async () => {
  // Server-stored team keys count as configured — providerStore bumps its
  // version once they're known, which re-resolves providerId.
  try {
    await providerStore.loadServerProviders()
  } catch { /* offline from server config is fine — local configs still count */ }

  try {
    const { data } = await http.get('/api/artifacts/types')
    types.value = data.types || []
    if (types.value.length && !types.value.some(t => t.type === selectedType.value)) {
      selectedType.value = types.value[0].type
    }
  } catch (e) {
    // Non-fatal: fall back to a minimal default set.
    types.value = [{ type: 'summary', label: 'Executive summary', description: 'Overview of the collection.' }]
  }
})

onBeforeUnmount(() => {
  clearTimeout(pollTimer)
  listSeq++
  openSeq++
})
</script>
