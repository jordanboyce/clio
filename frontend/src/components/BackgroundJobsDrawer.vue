<template>
  <div
    v-if="open"
    class="fixed inset-0 z-[200]"
    @click.self="emit('close')"
    role="dialog"
    aria-modal="true"
    aria-labelledby="jobs-drawer-title"
    data-testid="jobs-drawer"
  >
    <!-- Backdrop -->
    <div class="absolute inset-0 bg-base-content/25 backdrop-blur-[1px]" @click="emit('close')" aria-hidden="true"></div>

    <!-- Drawer Panel -->
    <div
      ref="panelRef"
      tabindex="-1"
      class="absolute right-0 top-0 h-full w-[26rem] max-w-[92vw] bg-base-100 border-l border-base-300 shadow-2xl flex flex-col outline-none"
    >
      <!-- Header -->
      <div class="px-4 py-3.5 border-b border-base-300 space-y-2.5 bg-base-200/40">
        <div class="flex items-center justify-between gap-2">
          <div class="flex items-center gap-2.5 min-w-0">
            <h3 id="jobs-drawer-title" class="clio-display text-lg font-semibold leading-tight truncate">
              Background jobs
            </h3>
            <span
              class="inline-flex items-center gap-1.5 px-2 py-0.5 rounded-full text-[11px] font-mono border"
              :class="connectionBadgeClass"
              :title="connectionTooltip"
              data-testid="jobs-connection-status"
            >
              <span class="w-1.5 h-1.5 rounded-full" :class="connectionDotClass" aria-hidden="true"></span>
              {{ connectionLabel }}
            </span>
          </div>
          <div class="flex items-center gap-1 shrink-0">
            <button
              type="button"
              class="btn btn-ghost btn-xs btn-square"
              :disabled="refreshing"
              @click="handleRefresh"
              title="Refresh jobs from server"
              aria-label="Refresh background jobs"
              data-testid="jobs-refresh"
            >
              <RefreshCw :size="14" :class="{ 'animate-spin': refreshing }" />
            </button>
            <button
              type="button"
              class="btn btn-ghost btn-xs btn-circle"
              @click="emit('close')"
              aria-label="Close background jobs panel"
            >
              <X :size="18" />
            </button>
          </div>
        </div>

        <!-- Filter tabs -->
        <div v-if="jobsStore.allJobs.length > 0" class="flex items-center gap-1" role="tablist" aria-label="Filter jobs">
          <button
            v-for="tab in filterTabs"
            :key="tab.id"
            type="button"
            role="tab"
            :aria-selected="filter === tab.id"
            class="px-2.5 py-1 rounded-md text-xs font-medium transition-colors"
            :class="filter === tab.id
              ? 'bg-primary text-primary-content'
              : 'text-base-content/65 hover:text-base-content hover:bg-base-200'"
            :data-testid="`jobs-filter-${tab.id}`"
            @click="filter = tab.id"
          >
            {{ tab.label }}
            <span class="ml-1 font-mono text-[10px] opacity-80">{{ tab.count }}</span>
          </button>
        </div>
      </div>

      <!-- Content -->
      <div class="flex-1 overflow-y-auto p-4">
        <div v-if="jobsStore.allJobs.length === 0" class="text-center py-12 text-base-content/50">
          <Bell :size="28" class="mx-auto mb-3 opacity-40" aria-hidden="true" />
          <p class="clio-display text-base text-base-content/70">Nothing running</p>
          <p class="text-xs mt-1">Uploads, folder syncs, re-indexing, and deletions appear here while they run.</p>
        </div>

        <div v-else-if="filteredJobs.length === 0" class="text-center py-10 text-base-content/55 text-sm">
          <p>No jobs match this filter.</p>
          <button type="button" class="btn btn-ghost btn-xs mt-2" @click="filter = 'all'">Show all jobs</button>
        </div>

        <div v-else class="space-y-3">
          <article
            v-for="job in filteredJobs"
            :key="`${job.type}-${job.id}`"
            class="rounded-xl border bg-base-200/60 p-3.5 space-y-2.5 transition-colors"
            :class="jobCardBorderClass(job)"
            :data-testid="`job-card-${job.type}-${job.id}`"
          >
            <!-- Job Header -->
            <div class="flex items-start justify-between gap-2">
              <div class="flex items-start gap-2 min-w-0">
                <Loader2
                  v-if="jobsStore.isActiveStatus(job.status)"
                  :size="16"
                  class="animate-spin text-primary shrink-0 mt-0.5"
                  aria-hidden="true"
                />
                <CheckCircle
                  v-else-if="job.status === 'completed' && job.failedFiles.length === 0"
                  :size="16"
                  class="text-success shrink-0 mt-0.5"
                  aria-hidden="true"
                />
                <AlertTriangle
                  v-else-if="job.status === 'completed'"
                  :size="16"
                  class="text-warning shrink-0 mt-0.5"
                  aria-hidden="true"
                />
                <XCircle v-else :size="16" class="text-error shrink-0 mt-0.5" aria-hidden="true" />
                <div class="min-w-0">
                  <div class="flex items-center gap-1.5 flex-wrap">
                    <span class="font-semibold text-sm leading-tight truncate">{{ jobTitle(job) }}</span>
                    <button
                      v-if="collectionLabel(job.collectionId)"
                      type="button"
                      class="badge badge-ghost badge-xs gap-1 max-w-[10rem] truncate font-normal hover:badge-primary transition-colors"
                      :title="`Switch to ${collectionLabel(job.collectionId)}`"
                      data-testid="job-collection-badge"
                      @click="jumpToCollection(job.collectionId)"
                    >
                      <FolderOpen :size="10" class="shrink-0" aria-hidden="true" />
                      <span class="truncate">{{ collectionLabel(job.collectionId) }}</span>
                    </button>
                  </div>
                  <div v-if="durationText(job)" class="text-[11px] font-mono text-base-content/50 mt-0.5">
                    {{ durationText(job) }}
                  </div>
                </div>
              </div>
              <div class="flex items-center gap-1 shrink-0">
                <span class="badge badge-xs font-mono" :class="jobBadgeClass(job)">{{ jobStatusLabel(job) }}</span>
                <button
                  v-if="job.cancellable"
                  type="button"
                  @click="handleCancel(job)"
                  class="btn btn-ghost btn-xs btn-square text-error"
                  :disabled="job.cancelRequested"
                  :title="job.cancelRequested ? `Stopping after the current ${job.type === 'delete' ? 'batch' : 'file'}` : 'Cancel job'"
                  :aria-label="`Cancel ${job.type} job`"
                  data-testid="job-cancel"
                >
                  <XCircle :size="15" />
                </button>
              </div>
            </div>

            <!-- Queue position or current file -->
            <div v-if="job.queuePosition" class="text-xs text-base-content/75 flex items-center gap-1.5">
              <Clock :size="13" class="text-warning shrink-0" aria-hidden="true" />
              <span>Waiting for another job to finish — {{ ordinal(job.queuePosition) }} in line.</span>
            </div>
            <div
              v-else-if="job.currentFile"
              class="text-xs font-mono text-base-content/75 truncate bg-base-100/70 px-2 py-1 rounded-md border border-base-300/60"
              :title="job.currentFile"
            >
              {{ job.currentFile }}
            </div>

            <!-- 4-stage pipeline stepper for active indexing / reindex jobs -->
            <div
              v-if="showPhaseStepper(job)"
              class="grid grid-cols-4 gap-1"
              aria-label="Indexing stages"
              data-testid="job-phase-stepper"
            >
              <div
                v-for="stage in PIPELINE_STAGES"
                :key="stage.id"
                class="flex items-center gap-1 px-1.5 py-0.5 rounded text-[10px] font-mono transition-colors"
                :class="stageClass(job.phase, stage.id)"
              >
                <span
                  class="w-1.5 h-1.5 rounded-full shrink-0"
                  :class="stageDotClass(job.phase, stage.id)"
                  aria-hidden="true"
                ></span>
                <span class="truncate">{{ stage.label }}</span>
              </div>
            </div>

            <!-- Phase Detail & Passage Counts -->
            <div
              v-if="jobsStore.isActiveStatus(job.status) && !job.queuePosition && (job.phaseDetail || job.chunksTotal > 0)"
              class="flex items-center justify-between gap-2 text-[11px] text-base-content/60"
            >
              <span v-if="job.phaseDetail" class="truncate" :title="job.phaseDetail">{{ job.phaseDetail }}</span>
              <span v-if="job.chunksTotal > 0" class="font-mono shrink-0">
                {{ job.chunksProcessed.toLocaleString() }}/{{ job.chunksTotal.toLocaleString() }} passages
              </span>
            </div>

            <!-- Progress bar -->
            <div v-if="jobsStore.isActiveStatus(job.status)" class="space-y-1">
              <progress
                class="progress w-full h-1.5"
                :class="job.cancelRequested ? 'progress-warning' : 'progress-primary'"
                :value="job.queuePosition ? 0 : job.progress"
                max="100"
                :aria-label="`Progress: ${Math.round(job.progress || 0)}%`"
              ></progress>
              <div class="flex justify-between gap-2 text-[11px] font-mono text-base-content/60">
                <span>{{ Math.round(job.progress || 0) }}%</span>
                <span v-if="remainingLabel(job)" data-testid="job-remaining">{{ remainingLabel(job) }}</span>
                <span>{{ (job.processedFiles || 0).toLocaleString() }}/{{ (job.totalFiles || 0).toLocaleString() }} {{ jobUnit(job) }}</span>
              </div>
            </div>

            <!-- Outcome line for finished jobs -->
            <div v-else-if="!job.error" class="text-xs text-base-content/70">
              {{ jobOutcomeLine(job) }}
            </div>

            <!-- Error message -->
            <div v-if="job.error" class="text-xs text-error leading-relaxed bg-error/8 border border-error/20 rounded-md px-2.5 py-1.5 break-words max-h-32 overflow-y-auto">
              {{ job.error }}
            </div>

            <!-- Re-index recovery guidance -->
            <div
              v-if="reindexRecovery(job)"
              class="rounded-lg border border-base-300 bg-base-100/80 px-2.5 py-2 space-y-2 text-xs"
              data-testid="reindex-recovery"
            >
              <p class="text-base-content/75 leading-snug">{{ reindexRecovery(job).hint }}</p>
              <div class="flex flex-wrap items-center gap-1.5">
                <button
                  v-if="reindexRecovery(job).kind === 'cancelled'"
                  type="button"
                  class="btn btn-xs btn-primary gap-1"
                  :disabled="recoveringReindex"
                  data-testid="reindex-recover-resume"
                  @click="handleRecoverReindex(job, 'stored_text')"
                >
                  <RotateCcw :size="12" />
                  Resume re-index
                </button>
                <template v-else-if="reindexRecovery(job).kind === 'missing'">
                  <button
                    type="button"
                    class="btn btn-xs btn-primary gap-1"
                    :disabled="recoveringReindex"
                    data-testid="reindex-recover-stored"
                    @click="handleRecoverReindex(job, 'stored_text')"
                  >
                    <RotateCcw :size="12" />
                    Rebuild from saved text
                  </button>
                  <button
                    type="button"
                    class="btn btn-xs btn-outline gap-1"
                    :disabled="recoveringReindex"
                    data-testid="reindex-recover-skip"
                    @click="handleRecoverReindex(job, 'skip')"
                  >
                    Skip unavailable &amp; re-index
                  </button>
                </template>
                <template v-else-if="reindexRecovery(job).kind === 'provider'">
                  <button
                    type="button"
                    class="btn btn-xs btn-outline"
                    data-testid="reindex-recover-providers"
                    @click="openProviderSettings"
                  >
                    Provider settings
                  </button>
                  <button
                    type="button"
                    class="btn btn-xs btn-primary gap-1"
                    :disabled="recoveringReindex"
                    data-testid="reindex-recover-retry"
                    @click="handleRecoverReindex(job, 'stored_text')"
                  >
                    <RotateCcw :size="12" />
                    Try re-index again
                  </button>
                </template>
                <button
                  v-else
                  type="button"
                  class="btn btn-xs btn-primary gap-1"
                  :disabled="recoveringReindex"
                  data-testid="reindex-recover-retry"
                  @click="handleRecoverReindex(job, 'stored_text')"
                >
                  <RotateCcw :size="12" />
                  Try re-index again
                </button>
              </div>
            </div>

            <!-- Embedding mismatch recovery card -->
            <EmbeddingMismatchNotice
              v-if="job.errorCode === 'embedding_mismatch' && job.type !== 'reindex' && job.collectionId"
              :collection-id="job.collectionId"
            />

            <!-- Per-file failures & skipped items -->
            <JobFileOutcome :job="job" />

            <!-- Action footer for finished jobs -->
            <div
              v-if="!jobsStore.isActiveStatus(job.status)"
              class="flex items-center justify-end gap-1.5 pt-1 border-t border-base-300/60"
            >
              <button
                v-if="job.retryableFailed && job.retryableFailed.length > 0"
                type="button"
                class="btn btn-xs btn-outline gap-1"
                :disabled="retryingJobId === job.id"
                data-testid="job-retry-failed"
                @click="handleRetryFailed(job)"
              >
                <RotateCcw :size="12" />
                Retry {{ job.retryableFailed.length }} failed
              </button>
              <button
                v-if="job.canRerun"
                type="button"
                @click="handleRerun(job.id)"
                class="btn btn-xs btn-primary gap-1"
                data-testid="job-rerun"
                :aria-label="`Run ${job.type} job again`"
              >
                <RotateCcw :size="12" />
                Run again
              </button>
              <button
                type="button"
                class="btn btn-ghost btn-xs"
                data-testid="job-dismiss"
                @click="handleDismiss(job)"
              >
                Dismiss
              </button>
            </div>
          </article>
        </div>
      </div>

      <!-- Drawer Footer -->
      <div v-if="jobsStore.finishedJobs.length" class="px-4 py-3 border-t border-base-300 bg-base-200/30">
        <button
          type="button"
          class="btn btn-ghost btn-sm w-full"
          data-testid="jobs-clear-finished"
          @click="jobsStore.clearFinishedJobs()"
        >
          Clear {{ jobsStore.finishedJobs.length }} finished job{{ jobsStore.finishedJobs.length === 1 ? '' : 's' }}
        </button>
      </div>
    </div>
  </div>
</template>

<script setup>
import { ref, computed, watch, onBeforeUnmount } from 'vue'
import {
  AlertTriangle,
  Bell,
  CheckCircle,
  Clock,
  FolderOpen,
  Loader2,
  RefreshCw,
  RotateCcw,
  X,
  XCircle,
} from 'lucide-vue-next'
import { useBackgroundJobsStore } from '../stores/backgroundJobsStore'
import { useCollectionStore } from '../stores/collectionStore'
import { useUiStore } from '../stores/uiStore'
import { useOverlayFocus } from '../composables/useOverlayFocus'
import EmbeddingMismatchNotice from './EmbeddingMismatchNotice.vue'
import JobFileOutcome from './JobFileOutcome.vue'

const props = defineProps({
  open: { type: Boolean, default: false },
})

const emit = defineEmits(['close', 'select-collection'])

const jobsStore = useBackgroundJobsStore()
const collectionStore = useCollectionStore()
const ui = useUiStore()

const panelRef = ref(null)
const openRef = computed(() => props.open)
useOverlayFocus(openRef, panelRef, { onEscape: () => emit('close') })

const filter = ref('all')
const refreshing = ref(false)
const retryingJobId = ref(null)
const nowMs = ref(Date.now())
let tickTimer = null

const PIPELINE_STAGES = [
  { id: 'extracting', label: 'Extract' },
  { id: 'chunking', label: 'Split' },
  { id: 'embedding', label: 'Embed' },
  { id: 'saving', label: 'Save' },
]

const STAGE_ORDER = {
  preparing: -1,
  clearing: -1,
  extracting: 0,
  chunking: 1,
  embedding: 2,
  saving: 3,
  completed: 4,
}

watch(
  [openRef, () => jobsStore.hasActiveJobs],
  ([isOpen, hasActive]) => {
    if (tickTimer) {
      clearInterval(tickTimer)
      tickTimer = null
    }
    if (isOpen && hasActive) {
      nowMs.value = Date.now()
      tickTimer = setInterval(() => {
        nowMs.value = Date.now()
      }, 1000)
    }
  },
  { immediate: true },
)

onBeforeUnmount(() => {
  if (tickTimer) clearInterval(tickTimer)
})

const hasIssues = (job) =>
  job.status === 'failed' || job.status === 'cancelled' || (job.failedFiles?.length || 0) > 0

const activeJobsList = computed(() => jobsStore.allJobs.filter(j => jobsStore.isActiveStatus(j.status)))
const issueJobsList = computed(() => jobsStore.allJobs.filter(hasIssues))

const filterTabs = computed(() => [
  { id: 'all', label: 'All', count: jobsStore.allJobs.length },
  { id: 'active', label: 'Active', count: activeJobsList.value.length },
  { id: 'issues', label: 'Issues', count: issueJobsList.value.length },
])

const filteredJobs = computed(() => {
  if (filter.value === 'active') return activeJobsList.value
  if (filter.value === 'issues') return issueJobsList.value
  return jobsStore.allJobs
})

const connectionLabel = computed(() => {
  const mode = jobsStore.connectionMode
  if (mode === 'live') return 'Live'
  if (mode === 'polling') return 'Polling'
  if (mode === 'offline') return 'Offline'
  return 'Ready'
})

const connectionTooltip = computed(() => {
  const mode = jobsStore.connectionMode
  if (mode === 'live') return 'Receiving live server events'
  if (mode === 'polling') return 'Checking job progress periodically'
  if (mode === 'offline') return 'Cannot reach server; retrying automatically'
  return 'Connected and idle'
})

const connectionBadgeClass = computed(() => {
  const mode = jobsStore.connectionMode
  if (mode === 'live') return 'border-success/40 bg-success/10 text-success'
  if (mode === 'polling') return 'border-warning/40 bg-warning/10 text-warning'
  if (mode === 'offline') return 'border-error/40 bg-error/10 text-error'
  return 'border-base-300 bg-base-100 text-base-content/60'
})

const connectionDotClass = computed(() => {
  const mode = jobsStore.connectionMode
  if (mode === 'live') return 'bg-success animate-pulse'
  if (mode === 'polling') return 'bg-warning animate-pulse'
  if (mode === 'offline') return 'bg-error'
  return 'bg-base-content/35'
})

function collectionLabel(collectionId) {
  if (!collectionId) return ''
  const found = collectionStore.collections.find(c => c.id === collectionId)
  return found?.name || collectionId
}

function jumpToCollection(collectionId) {
  if (!collectionId) return
  emit('select-collection', collectionId)
  emit('close')
}

function showPhaseStepper(job) {
  if (!jobsStore.isActiveStatus(job.status) || job.queuePosition) return false
  if (job.type === 'delete') return false
  return Boolean(job.phase && job.phase !== 'pending')
}

function stageIndex(phase) {
  return STAGE_ORDER[phase] ?? -1
}

function stageClass(currentPhase, stageId) {
  const cur = stageIndex(currentPhase)
  const idx = stageIndex(stageId)
  if (cur === idx) return 'bg-primary/15 text-primary font-semibold border border-primary/30'
  if (cur > idx) return 'bg-success/10 text-success/80 border border-success/20'
  return 'bg-base-100/60 text-base-content/45 border border-base-300/60'
}

function stageDotClass(currentPhase, stageId) {
  const cur = stageIndex(currentPhase)
  const idx = stageIndex(stageId)
  if (cur === idx) return 'bg-primary animate-pulse'
  if (cur > idx) return 'bg-success'
  return 'bg-base-content/25'
}

function jobCardBorderClass(job) {
  if (jobsStore.isActiveStatus(job.status)) {
    return job.cancelRequested ? 'border-warning/50' : 'border-primary/35'
  }
  if (job.status === 'failed') return 'border-error/40'
  if (job.status === 'cancelled' || job.failedFiles.length > 0) return 'border-warning/40'
  return 'border-base-300'
}

function jobTitle(job) {
  if (job.type === 'reindex') return 'Re-indexing'
  if (job.type === 'upload') return 'Upload'
  if (job.type === 'import') return 'Import'
  if (job.type === 'delete') return 'Delete sources'
  return 'Indexing'
}

function jobUnit(job) {
  return job.type === 'delete' ? 'sources' : 'files'
}

function jobStatusLabel(job) {
  if (job.cancelRequested && jobsStore.isActiveStatus(job.status)) return 'cancelling'
  if (job.queuePosition) return 'queued'
  if (job.status === 'completed' && job.failedFiles.length) return 'with errors'
  return job.status
}

function jobBadgeClass(job) {
  if (job.cancelRequested || job.queuePosition) return 'badge-warning'
  if (job.status === 'running') return 'badge-info'
  if (job.status === 'pending') return 'badge-warning'
  if (job.status === 'completed') return job.failedFiles.length ? 'badge-warning' : 'badge-success'
  return 'badge-error'
}

function ordinal(n) {
  const suffix = ['th', 'st', 'nd', 'rd'][(n % 100 - 20) % 10] || ['th', 'st', 'nd', 'rd'][n % 100] || 'th'
  return `${n}${suffix}`
}

function formatDuration(seconds) {
  const s = Math.max(0, Math.round(seconds))
  if (s < 60) return `${s}s`
  const m = Math.floor(s / 60)
  if (m < 60) return `${m}m ${s % 60}s`
  const h = Math.floor(m / 60)
  return `${h}h ${m % 60}m`
}

function parseTimestamp(iso) {
  if (!iso) return null
  // Server timestamps are UTC ISO strings (sometimes without a trailing Z).
  const normalized = /[zZ]|[+-]\d{2}:\d{2}$/.test(iso) ? iso : `${iso}Z`
  const ms = Date.parse(normalized)
  return Number.isNaN(ms) ? null : ms
}

function durationText(job) {
  const start = parseTimestamp(job.startedAt)
  if (!start) return ''
  if (jobsStore.isActiveStatus(job.status)) {
    const elapsed = (nowMs.value - start) / 1000
    if (elapsed < 1) return 'Started just now'
    return `Elapsed ${formatDuration(elapsed)}`
  }
  const end = parseTimestamp(job.completedAt)
  if (!end || end < start) return ''
  return `Finished in ${formatDuration((end - start) / 1000)}`
}

function remainingLabel(job) {
  const seconds = job.remainingSeconds
  if (seconds == null || job.cancelRequested || job.queuePosition) return ''
  if (seconds < 60) return 'under a minute left'
  const minutes = Math.round(seconds / 60)
  if (minutes < 60) return `about ${minutes} min left`
  const hours = Math.floor(minutes / 60)
  return `about ${hours} h ${minutes % 60} min left`
}

function jobOutcomeLine(job) {
  const total = job.totalFiles || 0
  if (job.type === 'delete') {
    const deleted = job.indexedFiles ?? job.processedFiles ?? 0
    return `Deleted ${deleted.toLocaleString()} of ${total.toLocaleString()} source${total === 1 ? '' : 's'}`
  }
  if (job.status === 'completed') {
    const indexed = job.indexedFiles ?? job.processedFiles ?? 0
    return `Indexed ${indexed.toLocaleString()} of ${total.toLocaleString()} file${total === 1 ? '' : 's'}`
  }
  if (job.status === 'cancelled') {
    return `Stopped after ${(job.processedFiles || 0).toLocaleString()} of ${total.toLocaleString()} files`
  }
  return `Stopped at ${(job.processedFiles || 0).toLocaleString()} of ${total.toLocaleString()} files`
}

async function handleRefresh() {
  refreshing.value = true
  try {
    await jobsStore.refreshJobs()
  } finally {
    refreshing.value = false
  }
}

async function handleCancel(job) {
  try {
    if (job.type === 'reindex') {
      await jobsStore.cancelReindexJob(job.id)
    } else {
      await jobsStore.cancelUploadJob(job.id)
    }
  } catch (err) {
    ui.toastError(err, 'Could not cancel the job')
  }
}

async function handleRerun(jobId) {
  try {
    await jobsStore.rerunUploadJob(jobId)
  } catch (err) {
    ui.toastError(err, 'Could not run the job again')
  }
}

async function handleRetryFailed(job) {
  if (!job.retryableFailed?.length || !job.collectionId) return
  retryingJobId.value = job.id
  try {
    await jobsStore.retryFailed(job.collectionId, job.retryableFailed)
    ui.notify(
      `Retrying ${job.retryableFailed.length === 1 ? job.retryableFailed[0].filename : `${job.retryableFailed.length} files`}`,
      'info',
    )
  } catch (err) {
    ui.toastError(err, 'Could not retry failed files')
  } finally {
    retryingJobId.value = null
  }
}

const recoveringReindex = ref(false)

function reindexRecovery(job) {
  if (job.type !== 'reindex' || !job.collectionId) return null
  if (job.status === 'cancelled') {
    return {
      kind: 'cancelled',
      hint: 'Progress was saved before stopping. Resuming picks up from the remaining sources.',
    }
  }
  if (job.status !== 'failed') return null
  const msg = String(job.error || '')
  if (/not on disk|could not be found|missing|no saved text/i.test(msg)) {
    return {
      kind: 'missing',
      hint: 'Original files are missing from disk. Rebuild search vectors from saved text, or skip unavailable sources and continue.',
    }
  }
  if (/ollama|model|api key|reach|unavailable|401|403|404|timeout|connection|provider/i.test(msg)) {
    return {
      kind: 'provider',
      hint: 'The embedding provider could not be reached. Check provider settings, then try again.',
    }
  }
  return {
    kind: 'generic',
    hint: 'Review the error above, then retry. Sources with saved text will rebuild cleanly.',
  }
}

async function handleRecoverReindex(job, missingStrategy = 'stored_text') {
  if (!job.collectionId) return
  recoveringReindex.value = true
  try {
    await jobsStore.startCollectionReindex(job.collectionId, { missingStrategy })
    ui.notify('Re-indexing started', 'info')
  } catch (err) {
    ui.toastError(err, 'Could not start re-indexing')
  } finally {
    recoveringReindex.value = false
  }
}

function openProviderSettings() {
  ui.openSettings('providers')
  emit('close')
}

function handleDismiss(job) {
  if (job.type === 'reindex') {
    jobsStore.clearReindexJob()
  } else {
    jobsStore.removeUploadJob(job.id)
  }
}
</script>
