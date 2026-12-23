<template>
  <!-- Split-Pane Engineering Workbench (Pillar 6):
       Left: SAPHIRE PRA Entity Tree w/ Missing Basis & Stale Revision filters
       Center: Entity Parameters, Candidate/Verified Trace Links & NQA-1 Ledger
       Right: Original-Passage Evidence Viewer w/ PDF BBox Highlight & SHA-256 -->
  <div class="h-full min-h-0 flex flex-col bg-base-100" data-testid="engineering-workbench">
    <header class="shrink-0 flex items-center justify-between gap-2 px-4 py-2 border-b border-base-300/60">
      <div class="flex items-center gap-2 min-w-0">
        <button
          type="button"
          class="btn btn-ghost btn-sm btn-square -ml-1"
          aria-label="Close Evidence Workbench"
          data-testid="workbench-close"
          @click="$emit('close')"
        >
          <ArrowLeft :size="16" aria-hidden="true" />
        </button>
        <h1 class="text-sm font-semibold truncate">
          {{ projectId || 'Evidence Workbench' }}
          <span v-if="selectedNativeId" class="font-mono font-normal text-base-content/60"> / {{ selectedNativeId }}</span>
        </h1>
      </div>
      <span
        v-if="auditChain"
        class="text-[11px] font-mono"
        :class="auditChain.valid ? 'text-base-content/50' : 'text-error font-semibold'"
        data-testid="workbench-audit-chain-badge"
      >
        {{ auditChain.valid ? `Audit OK (${auditChain.count})` : 'Audit integrity error' }}
      </span>
    </header>

    <div v-if="error" class="p-4 text-xs text-error bg-error/10 border-b border-error/30" role="alert">
      {{ error }}
    </div>

    <div class="flex-1 min-h-0 grid grid-cols-1 lg:grid-cols-[minmax(16rem,19rem)_minmax(20rem,1fr)_minmax(20rem,1.05fr)]">
      <PraEntityTreePane
        :projects="projects"
        :project-id="projectId"
        :entities="entities"
        :selected-native-id="selectedNativeId"
        :status-filter="statusFilter"
        :query="query"
        :loading="loadingEntities"
        @select-project="onSelectProject"
        @select-entity="onSelectEntity"
        @update:status-filter="onStatusFilter"
        @update:query="onQueryChange"
      />

      <SynthesisVerificationPane
        :collection-id="collectionId"
        :project-id="projectId"
        :basis="basis"
        :selected-citation-id="activeCitation?.citation_id || ''"
        :loading="loadingBasis"
        :proposing="proposing"
        :verifying="verifying"
        @select-citation="activeCitation = $event"
        @propose="onPropose"
        @verify="onVerify"
      />

      <EvidenceSpanViewer
        :collection-id="collectionId"
        :citation="activeCitation"
      />
    </div>
  </div>
</template>

<script setup>
import { onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { ArrowLeft } from 'lucide-vue-next'
import PraEntityTreePane from './PraEntityTreePane.vue'
import SynthesisVerificationPane from './SynthesisVerificationPane.vue'
import EvidenceSpanViewer from './EvidenceSpanViewer.vue'
import { workbenchApi } from '../../utils/workbenchApi'
import { workbenchPath } from '../../utils/route'

const props = defineProps({
  collectionId: { type: String, default: 'default' },
  initialProject: { type: String, default: '' },
  initialEventId: { type: String, default: '' },
  initialCitationId: { type: String, default: '' },
})

defineEmits(['close'])

const projects = ref([])
const projectId = ref(props.initialProject || '')
const entities = ref([])
const selectedNativeId = ref(props.initialEventId || '')
const statusFilter = ref('all')
const query = ref('')
const basis = ref(null)
const activeCitation = ref(null)
const auditChain = ref(null)
const error = ref('')

const loadingEntities = ref(false)
const loadingBasis = ref(false)
const proposing = ref(false)
const verifying = ref(false)

let queryTimer = null

function syncUrl() {
  if (!projectId.value || typeof window === 'undefined') return
  const next = workbenchPath({
    project: projectId.value,
    eventId: selectedNativeId.value || null,
    collectionId: props.collectionId,
    citationId: activeCitation.value?.citation_id || null,
  })
  if (window.location.pathname + window.location.search !== next) {
    window.history.replaceState({}, '', next)
  }
}

async function loadProjects() {
  error.value = ''
  try {
    const resp = await workbenchApi.projects(props.collectionId)
    projects.value = resp.projects || []
    if (!projectId.value && projects.value.length) {
      projectId.value = projects.value[0].project_id
    }
  } catch (err) {
    error.value = err?.message || 'Failed to load PRA projects.'
  }
}

async function loadEntities() {
  if (!projectId.value) {
    entities.value = []
    return
  }
  loadingEntities.value = true
  error.value = ''
  try {
    const resp = await workbenchApi.entities(props.collectionId, projectId.value, {
      status: statusFilter.value,
      entityType: 'BasicEvent,HumanErrorEvent,InitiatingEvent,FaultTree',
      q: query.value,
    })
    entities.value = resp.entities || []
    if (!selectedNativeId.value && entities.value.length) {
      selectedNativeId.value = entities.value[0].native_id
      await loadBasis()
    }
  } catch (err) {
    error.value = err?.message || 'Failed to load PRA entities.'
  } finally {
    loadingEntities.value = false
  }
}

async function loadBasis() {
  if (!projectId.value || !selectedNativeId.value) {
    basis.value = null
    activeCitation.value = null
    return
  }
  loadingBasis.value = true
  error.value = ''
  try {
    const resp = await workbenchApi.entityBasis(props.collectionId, projectId.value, selectedNativeId.value)
    basis.value = resp
    const links = resp.links || []
    if (props.initialCitationId) {
      const match = links.find(l => l.citation?.citation_id === props.initialCitationId)
      if (match) activeCitation.value = match.citation
    }
    if (!activeCitation.value && links.length) {
      activeCitation.value = links[0].citation
    } else if (activeCitation.value && links.length) {
      const refreshed = links.find(l => l.citation?.citation_id === activeCitation.value.citation_id)
      activeCitation.value = refreshed ? refreshed.citation : links[0].citation
    } else if (!links.length) {
      activeCitation.value = null
    }
    syncUrl()
  } catch (err) {
    error.value = err?.message || 'Failed to load entity basis.'
    basis.value = null
  } finally {
    loadingBasis.value = false
  }
}

async function refreshAuditChain() {
  try {
    auditChain.value = await workbenchApi.verifyAuditChain(props.collectionId)
  } catch {
    auditChain.value = null
  }
}

async function onSelectProject(nextProject) {
  projectId.value = nextProject
  selectedNativeId.value = ''
  basis.value = null
  activeCitation.value = null
  await loadEntities()
}

async function onSelectEntity(item) {
  selectedNativeId.value = item.native_id
  activeCitation.value = null
  await loadBasis()
}

async function onStatusFilter(next) {
  statusFilter.value = next
  await loadEntities()
}

function onQueryChange(val) {
  query.value = val
  clearTimeout(queryTimer)
  queryTimer = setTimeout(() => loadEntities(), 180)
}

async function onPropose() {
  if (!projectId.value || !selectedNativeId.value) return
  proposing.value = true
  error.value = ''
  try {
    await workbenchApi.proposeBasis(props.collectionId, projectId.value, selectedNativeId.value, {
      persistDrafts: true,
      topK: 8,
    })
    await Promise.all([loadBasis(), loadEntities(), refreshAuditChain()])
  } catch (err) {
    error.value = err?.message || 'Candidate citation search failed.'
  } finally {
    proposing.value = false
  }
}

async function onVerify(payload) {
  verifying.value = true
  error.value = ''
  try {
    await workbenchApi.verifyTrace({ collectionId: props.collectionId, ...payload })
    await Promise.all([loadBasis(), loadEntities(), refreshAuditChain()])
  } catch (err) {
    error.value = err?.message || 'Verification failed.'
  } finally {
    verifying.value = false
  }
}

let bridgeSocket = null

function disconnectBridgeSocket() {
  if (bridgeSocket) {
    try { bridgeSocket.close() } catch { /* ignore */ }
    bridgeSocket = null
  }
}

function connectBridgeSocket() {
  disconnectBridgeSocket()
  if (typeof window === 'undefined' || typeof window.WebSocket !== 'function') return
  if (!['http:', 'https:'].includes(window.location.protocol)) return
  try {
    const proto = window.location.protocol === 'https:' ? 'wss:' : 'ws:'
    const url = `${proto}//${window.location.host}/api/workbench/ws?collection_id=${encodeURIComponent(props.collectionId)}`
    const ws = new window.WebSocket(url)
    ws.onmessage = async (event) => {
      try {
        const msg = JSON.parse(event.data)
        if (msg?.type !== 'focus_entity' || !msg.native_id) return
        const nextProject = msg.project_id || projectId.value
        const projectChanged = nextProject && nextProject !== projectId.value
        if (projectChanged) {
          projectId.value = nextProject
          await loadEntities()
        }
        selectedNativeId.value = msg.native_id
        activeCitation.value = null
        await loadBasis()
      } catch { /* ignore malformed bridge payloads */ }
    }
    bridgeSocket = ws
  } catch { /* WebSocket unavailable in headless/test contexts */ }
}

watch(() => props.collectionId, async () => {
  await loadProjects()
  await loadEntities()
  await refreshAuditChain()
  connectBridgeSocket()
})

onMounted(async () => {
  await loadProjects()
  await loadEntities()
  if (selectedNativeId.value) {
    await loadBasis()
  }
  await refreshAuditChain()
  connectBridgeSocket()
})

onBeforeUnmount(() => {
  clearTimeout(queryTimer)
  disconnectBridgeSocket()
})
</script>
