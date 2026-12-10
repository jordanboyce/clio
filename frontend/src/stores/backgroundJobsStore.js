import { ref, computed } from 'vue'
import { defineStore } from 'pinia'
import http from '../utils/http'
import { useUiStore } from './uiStore'
import { groupFailures, nothingToIndex } from '../utils/indexOutcome'

// Indexing jobs, as the rest of the app sees them.
//
// A job is created by the server, runs in a server thread, and outlives
// the tab that started it. This store is only a view of that: it opens an
// SSE stream per job, polls as a fallback, and keeps finished jobs around
// so the drawer can still answer "did those files actually go in?".
//
// Three things it deliberately does that the first version did not:
//  - finished jobs are loaded from the server on startup, not just active
//    ones, because a job's failed-file list is the only record a person
//    has of sources that silently did not make it in;
//  - a job waiting for a slot reports its place in line, since the server
//    now queues jobs instead of refusing them;
//  - cancellation is shown as "cancelling" until the server confirms it,
//    because a running job stops at the next file boundary, not at once.
export const useBackgroundJobsStore = defineStore('backgroundJobs', () => {
  // State
  const uploadJobs = ref([]) // { jobId, collectionId, status, progress, currentFile, ... }
  const reindexJob = ref(null) // Only one reindex job at a time
  const pollingInterval = ref(null)
  const eventSources = ref({}) // SSE connections per job
  // Job ids the person has cleared from the drawer, plus the newest server
  // completion timestamp cleared via "Clear finished". Persisted in
  // localStorage (user-scoped by storageScope) so refreshing the page does
  // not resurrect old or dismissed jobs.
  const DISMISSED_KEY = 'clio_dismissed_job_ids'
  const CLEARED_BEFORE_KEY = 'clio_jobs_cleared_before'
  const MAX_DISMISSED_IDS = 250
  // How long finished jobs remain eligible to restore on a fresh page load
  // if the person never explicitly dismissed them: cleanly completed jobs
  // fade quickly, while failed/partial jobs stay visible for a day so
  // overnight errors are still surfaced.
  const FINISHED_CLEAN_MAX_AGE_MS = 60 * 60 * 1000 // 1 hour
  const FINISHED_ISSUE_MAX_AGE_MS = 24 * 60 * 60 * 1000 // 24 hours

  function readDismissedIds() {
    try {
      const raw = JSON.parse(localStorage.getItem(DISMISSED_KEY) || '[]')
      if (!Array.isArray(raw)) return new Set()
      return new Set(raw.slice(-MAX_DISMISSED_IDS).map(String))
    } catch {
      return new Set()
    }
  }

  function saveDismissedIds() {
    try {
      const list = Array.from(dismissedJobIds.value).slice(-MAX_DISMISSED_IDS)
      localStorage.setItem(DISMISSED_KEY, JSON.stringify(list))
    } catch {
      /* storage unavailable */
    }
  }

  function readClearedBefore() {
    try {
      const raw = Number(localStorage.getItem(CLEARED_BEFORE_KEY))
      return Number.isFinite(raw) && raw > 0 ? raw : null
    } catch {
      return null
    }
  }

  function saveClearedBefore(ms) {
    clearedBeforeMs.value = ms
    try {
      if (ms == null) localStorage.removeItem(CLEARED_BEFORE_KEY)
      else localStorage.setItem(CLEARED_BEFORE_KEY, String(ms))
    } catch {
      /* storage unavailable */
    }
  }

  function parseServerTimestamp(iso) {
    if (!iso) return null
    const str = String(iso).trim()
    if (!str) return null
    const normalized = /[zZ]|[+-]\d{2}:\d{2}$/.test(str) ? str : `${str}Z`
    const ms = Date.parse(normalized)
    return Number.isNaN(ms) ? null : ms
  }

  function hasJobIssues(jobData) {
    if (!jobData) return false
    if (jobData.status === 'failed' || jobData.can_rerun) return true
    const failed = jobData.result_summary?.failed_files
    return Array.isArray(failed) && failed.length > 0
  }

  function shouldRestoreFinishedJob(jobData) {
    if (dismissedJobIds.value.has(String(jobData.job_id))) return false
    const finishedMs = parseServerTimestamp(jobData.completed_at) ?? parseServerTimestamp(jobData.started_at)
    if (finishedMs != null) {
      if (clearedBeforeMs.value != null && finishedMs <= clearedBeforeMs.value) return false
      const maxAge = hasJobIssues(jobData) ? FINISHED_ISSUE_MAX_AGE_MS : FINISHED_CLEAN_MAX_AGE_MS
      if (Date.now() - finishedMs > maxAge) return false
    }
    return true
  }

  const dismissedJobIds = ref(readDismissedIds())
  const clearedBeforeMs = ref(readClearedBefore())

  const ACTIVE_STATUSES = ['pending', 'queued', 'running', 'cancelling']
  const isActiveStatus = (status) => ACTIVE_STATUSES.includes(status)

  // Browsers allow six connections per origin over HTTP/1.1, shared by every
  // tab, and a stream holds one for as long as its job runs. A stream per job
  // meant a queue of six jobs left no connection for anything else: every
  // request in the app hung, which looked like the whole UI had frozen. Jobs
  // beyond this many are followed by polling instead.
  const MAX_SSE_STREAMS = 2

  // How long the work so far says the rest will take, measured from when this
  // tab first saw it making progress. Not from the job's start: a job that sat
  // in the queue for an hour has not been slow.
  const _progressMarks = new Map() // job key -> { at, progress }
  const ETA_MIN_MS = 3000
  function remainingSeconds(key, status, progress) {
    if (!isActiveStatus(status)) {
      _progressMarks.delete(key)
      return null
    }
    if (!progress) return null
    const mark = _progressMarks.get(key)
    if (!mark) {
      _progressMarks.set(key, { at: Date.now(), progress })
      return null
    }
    const elapsed = Date.now() - mark.at
    const gained = progress - mark.progress
    if (elapsed < ETA_MIN_MS || gained <= 0) return null
    return Math.round(((100 - progress) * elapsed) / gained / 1000)
  }

  // Computed
  const hasActiveJobs = computed(() => {
    const activeUploads = uploadJobs.value.some(j => isActiveStatus(j.status))
    const activeReindex = reindexJob.value && isActiveStatus(reindexJob.value.status)
    return activeUploads || activeReindex
  })

  const activeJobCount = computed(() => {
    let count = uploadJobs.value.filter(j => isActiveStatus(j.status)).length
    if (reindexJob.value && isActiveStatus(reindexJob.value.status)) count += 1
    return count
  })

  function failedFilesOf(job) {
    const summary = job.resultSummary
    if (!summary || !Array.isArray(summary.failed_files)) return []
    return summary.failed_files
  }

  // U2: files that could not be added stay listed in the Sources panel, with
  // the reason and Retry, until retried or dismissed there: dismissing the
  // job card no longer discards the only record of them. Kept per browser.
  const FAILED_KEY = 'clio_failed_sources'
  const failedSources = ref(readFailed())
  function readFailed() {
    try {
      const list = JSON.parse(localStorage.getItem(FAILED_KEY) || '[]')
      return Array.isArray(list) ? list.slice(0, 200) : []
    } catch { return [] }
  }
  function saveFailed() {
    try { localStorage.setItem(FAILED_KEY, JSON.stringify(failedSources.value.slice(0, 200))) } catch { /* a convenience */ }
  }
  function rememberFailures(job) {
    if (job.jobType === 'delete') return
    const known = new Set(failedSources.value.map(f => f.key))
    const added = failedFilesOf(job)
      .map(f => ({
        key: `${job.jobId}:${f.filename}`,
        collectionId: job.collectionId,
        filename: f.filename,
        reason: f.reason || f.error || 'It could not be indexed.',
        fix: f.fix || '',
        retry: f.retry || null,
        // A file picked from this computer is retried from where it is: the
        // path came from this browser's own request, never from the server.
        retryPath: f.retry ? null : (sourcePaths.get(job.jobId)?.get(f.filename) || null),
        at: job.completedAt || new Date().toISOString(),
      }))
      .filter(f => !known.has(f.key))
    if (!added.length) return
    failedSources.value = [...added, ...failedSources.value]
    saveFailed()
  }
  // Files refused before any job took them (a kind Clio cannot read, a file
  // over the size limit, a path the server may not read). No job names
  // them, so without this they were mentioned once in a line that closed.
  function rememberRefused(collectionId, entries) {
    const at = new Date().toISOString()
    const known = new Set(failedSources.value.map(f => f.key))
    const added = (entries || [])
      .filter(f => f && f.filename)
      .map(f => ({
        key: `refused:${collectionId}:${f.filename}`,
        collectionId,
        filename: f.filename,
        reason: f.reason || f.error || 'It could not be added.',
        fix: f.fix || '',
        retry: null,
        retryPath: null,
        at,
      }))
      .filter(f => !known.has(f.key))
    if (!added.length) return
    failedSources.value = [...added, ...failedSources.value]
    saveFailed()
  }
  function failedFor(collectionId) {
    return failedSources.value.filter(f => f.collectionId === collectionId)
  }
  function dismissFailed(keys) {
    const drop = new Set(Array.isArray(keys) ? keys : [keys])
    failedSources.value = failedSources.value.filter(f => !drop.has(f.key))
    saveFailed()
  }
  // Index again from the copy the server kept, or from the file's own place
  // on this computer; a file that is gone says so.
  async function retryFailed(collectionId, entries) {
    const kept = entries.filter(f => f.retry)
    const picked = entries.filter(f => !f.retry && f.retryPath)
    let data = null
    if (kept.length) {
      data = (await http.post('/documents/retry-failed', { collection_id: collectionId, items: kept.map(f => f.retry) })).data
      // The new job carries any failure again; these entries are done.
      dismissFailed(kept.map(f => f.key))
      if (data?.job_id) {
        try { addUploadJob(data) } catch { /* the job still runs; the drawer finds it on its next poll */ }
      }
    }
    if (picked.length) {
      const paths = picked.map(f => f.retryPath)
      data = (await http.post('/documents/index-local-async', { file_paths: paths, collection_id: collectionId, copy_to_library: false })).data
      dismissFailed(picked.map(f => f.key))
      if (data?.job_id) {
        try { addUploadJob(data, { localPaths: paths }) } catch { /* as above */ }
      }
    }
    return data
  }

  const allJobs = computed(() => {
    const jobs = []

    uploadJobs.value.forEach(job => {
      const failed = failedFilesOf(job)
      jobs.push({
        type: job.jobType || 'upload',
        id: job.jobId,
        collectionId: job.collectionId,
        status: job.status,
        progress: job.progressPercent || 0,
        remainingSeconds: remainingSeconds(`upload-${job.jobId}`, job.status, job.progressPercent),
        currentFile: job.currentFile,
        totalFiles: job.totalFiles,
        processedFiles: job.processedFiles,
        error: job.error,
        startedAt: job.startedAt,
        completedAt: job.completedAt,
        // Granular progress
        phase: job.phase,
        phaseProgress: job.phaseProgress || 0,
        phaseDetail: job.phaseDetail,
        chunksProcessed: job.chunksProcessed || 0,
        chunksTotal: job.chunksTotal || 0,
        // Queue + cancellation
        queuePosition: job.queuePosition,
        cancelRequested: job.cancelRequested || false,
        // Interrupted by a restart or a stall, with its inputs still there
        canRerun: job.canRerun || false,
        // Outcome, kept for finished jobs
        indexedFiles: job.resultSummary?.documents_processed ?? null,
        failedFiles: failed,
        retryableFailed: failed
          .map(f => ({
            key: `${job.jobId}:${f.filename}`,
            collectionId: job.collectionId,
            filename: f.filename,
            retry: f.retry || null,
            retryPath: f.retry ? null : (sourcePaths.get(job.jobId)?.get(f.filename) || null),
          }))
          .filter(f => f.retry || f.retryPath),
        // Read without trouble, and nothing in them to search: not failures.
        nothingToIndex: nothingToIndex(job.resultSummary),
        // Stable identifier of why the job failed (e.g. embedding_mismatch),
        // from the job itself or, failing that, its first coded file failure.
        errorCode: job.resultSummary?.error_code || failed.find(f => f.code)?.code || null,
        skippedFiles: job.skippedFiles || [],
        // Emptying a collection cannot stop half way, so once it is running
        // there is nothing a Cancel button could do.
        cancellable: job.jobType !== 'reindex' && isActiveStatus(job.status) &&
          !(job.deletingEverything && !job.queuePosition),
        deletingEverything: job.deletingEverything,
      })
    })

    if (reindexJob.value) {
      const reindex = reindexJob.value
      const total = reindex.total_documents || 0
      // Whole files done, plus how far into the current one: a single large
      // PDF can be many minutes of work on one step of the count.
      const done = (reindex.processed_documents || 0) + (reindex.phase_progress || 0) / 100
      const progress = total > 0 ? Math.min(100, Math.round((done / total) * 100)) : 0
      jobs.push({
        type: 'reindex',
        id: reindex.id,
        collectionId: reindex.collection_id,
        status: reindex.status,
        progress,
        remainingSeconds: remainingSeconds(`reindex-${reindex.id}`, reindex.status, progress),
        currentFile: reindex.current_file,
        totalFiles: total,
        processedFiles: reindex.processed_documents,
        error: reindex.error,
        startedAt: reindex.started_at,
        completedAt: reindex.completed_at,
        phase: reindex.phase,
        phaseProgress: reindex.phase_progress || 0,
        phaseDetail: reindex.phase_detail,
        chunksProcessed: reindex.chunks_processed || 0,
        chunksTotal: reindex.chunks_total || 0,
        cancelRequested: Boolean(reindex.cancel_requested),
        failedFiles: [],
        retryableFailed: [],
        skippedFiles: [],
        cancellable: isActiveStatus(reindex.status),
      })
    }

    // Newest first: the job someone just started is the one they are
    // looking for, and it used to land at the bottom of the list.
    return jobs.sort((a, b) => {
      const activeDelta = Number(isActiveStatus(b.status)) - Number(isActiveStatus(a.status))
      if (activeDelta !== 0) return activeDelta
      return String(b.startedAt || '').localeCompare(String(a.startedAt || ''))
    })
  })

  const finishedJobs = computed(() => allJobs.value.filter(j => !isActiveStatus(j.status)))

  const connectionMode = computed(() => {
    const ui = useUiStore()
    if (ui.offline) return 'offline'
    if (Object.keys(eventSources.value).length > 0) return 'live'
    if (hasActiveJobs.value) return 'polling'
    return 'idle'
  })

  // The sources a running delete job in this collection has yet to reach, as
  // far as this tab knows: { everything, ids }. A tab that did not start the
  // job does not know which, and just sees the list shrink as it refreshes.
  function pendingDeletion(collectionId) {
    const ids = new Set()
    let everything = false
    for (const job of uploadJobs.value) {
      if (job.jobType !== 'delete' || job.collectionId !== collectionId || !isActiveStatus(job.status)) continue
      everything = everything || job.deletingEverything
      for (const id of job.deletingIds || []) ids.add(id)
    }
    return { everything, ids }
  }

  // Live-refresh signal: while a job is indexing, bump dataRefreshTick so
  // the sources sidebar and header/footer stats can update mid-job instead
  // of waiting for completion. Throttled to at most every ~10s, or sooner
  // once ~200 more files have been processed since the last signal, but never
  // faster than the floor: a job through small files can pass 200 several
  // times a second, and each signal re-fetches the source list.
  const REFRESH_INTERVAL_MS = 10000
  const REFRESH_MIN_GAP_MS = 2000
  const REFRESH_FILE_STEP = 200
  const dataRefreshTick = ref(0)
  const dataRefreshCollectionId = ref(null)
  const _refreshMarks = {} // job key -> { at, processed }

  function maybeSignalDataRefresh(jobKey, status, collectionId, processedFiles) {
    if (!isActiveStatus(status)) {
      delete _refreshMarks[jobKey]
      return
    }
    const processed = processedFiles || 0
    const mark = _refreshMarks[jobKey]
    if (!mark) {
      // First progress event starts the throttle clock; no refresh yet.
      _refreshMarks[jobKey] = { at: Date.now(), processed }
      return
    }
    const now = Date.now()
    const sinceLast = now - mark.at
    if (sinceLast >= REFRESH_INTERVAL_MS ||
        (sinceLast >= REFRESH_MIN_GAP_MS && processed - mark.processed >= REFRESH_FILE_STEP)) {
      mark.at = now
      mark.processed = processed
      dataRefreshCollectionId.value = collectionId
      dataRefreshTick.value++
    }
  }

  // Shape one server job row into the record this store keeps.
  function toJobRecord(jobData) {
    return {
      jobId: jobData.job_id,
      collectionId: jobData.collection_id,
      status: jobData.status,
      totalFiles: jobData.total_files,
      processedFiles: jobData.processed_files,
      currentFile: jobData.current_file,
      progressPercent: jobData.progress_percent,
      error: jobData.error,
      resultSummary: jobData.result_summary,
      startedAt: jobData.started_at,
      completedAt: jobData.completed_at,
      phase: jobData.phase,
      phaseProgress: jobData.phase_progress,
      phaseDetail: jobData.phase_detail,
      chunksProcessed: jobData.chunks_processed,
      chunksTotal: jobData.chunks_total,
      jobType: jobData.job_type || 'upload',
      queuePosition: jobData.queue_position ?? null,
      cancelRequested: jobData.cancel_requested || false,
      canRerun: jobData.can_rerun || false,
      skippedFiles: jobData.skipped_files || [],
      // What a delete job is removing. Only this tab's own request says.
      deletingIds: jobData.deleting_ids || null,
      deletingEverything: jobData.deleting_everything || false,
      // Set once the sidebar has reloaded its list for this job's finish.
      reloaded: false,
      // announced: the outcome toast has been shown (or deliberately
      // suppressed for history restored at startup).
      // finalized: the final row has been fetched, so the failed-file list
      // is in hand. Two flags, not one: a job restored while still running
      // must not toast its start, but must still report how it ended.
      announced: false,
      finalized: false,
    }
  }

  // Actions
  // Job id → (file name → the path this browser sent), for Retry (U2).
  const sourcePaths = new Map()
  function addUploadJob(jobData, { localPaths = null } = {}) {
    const record = toJobRecord(jobData)
    if (localPaths?.length) {
      sourcePaths.set(record.jobId, new Map(localPaths.map(p => [String(p).split(/[\\/]/).pop(), p])))
    }
    if (dismissedJobIds.value.delete(String(record.jobId))) {
      saveDismissedIds()
    }
    uploadJobs.value = uploadJobs.value.filter(j => j.jobId !== record.jobId)
    uploadJobs.value.push(record)

    if (isActiveStatus(record.status)) {
      startSSEStream(record.jobId)
      // Polling as a fallback: SSE may not connect (proxies that buffer
      // event streams), and a job can finish before the stream is up.
      startPolling()
    }
    return record
  }

  // Ask the server to delete these sources, or with no ids all of them, and
  // follow the job. Returns its record, or null when there was nothing to do.
  async function deleteSources({ collectionId, documentIds = null }) {
    const response = await http.post('/documents/bulk-delete', documentIds
      ? { collection_id: collectionId, document_ids: documentIds }
      : { collection_id: collectionId, everything: true })
    const data = response.data
    if (data.job_id == null) return null
    addUploadJob({
      ...data,
      deleting_ids: documentIds,
      deleting_everything: !documentIds,
    })
    const job = uploadJobs.value.find(j => j.jobId === data.job_id)
    // A small delete can be over before this response is.
    if (!isActiveStatus(job.status)) onJobFinished(job)
    return job
  }

  function updateUploadJob(jobData) {
    const job = uploadJobs.value.find(j => j.jobId === jobData.job_id)
    if (!job) return
    const previousStatus = job.status
    Object.assign(job, {
      status: jobData.status,
      processedFiles: jobData.processed_files,
      currentFile: jobData.current_file,
      progressPercent: jobData.progress_percent,
      error: jobData.error,
      resultSummary: jobData.result_summary ?? job.resultSummary,
      completedAt: jobData.completed_at,
    })
    if (jobData.phase !== undefined) job.phase = jobData.phase
    if (jobData.phase_progress !== undefined) job.phaseProgress = jobData.phase_progress
    if (jobData.phase_detail !== undefined) job.phaseDetail = jobData.phase_detail
    if (jobData.chunks_processed !== undefined) job.chunksProcessed = jobData.chunks_processed
    if (jobData.chunks_total !== undefined) job.chunksTotal = jobData.chunks_total
    if (jobData.job_type !== undefined) job.jobType = jobData.job_type
    if (jobData.queue_position !== undefined) job.queuePosition = jobData.queue_position
    if (jobData.cancel_requested !== undefined) job.cancelRequested = jobData.cancel_requested
    if (jobData.can_rerun !== undefined) job.canRerun = jobData.can_rerun

    maybeSignalDataRefresh(job.jobId, job.status, job.collectionId, job.processedFiles)
    if (isActiveStatus(previousStatus) && !isActiveStatus(job.status)) onJobFinished(job)
  }

  function updateFromSSEEvent(jobId, eventData) {
    const job = uploadJobs.value.find(j => j.jobId === jobId)
    if (!job) return
    const previousStatus = job.status

    if (eventData.phase) job.phase = eventData.phase
    if (eventData.phase_progress !== undefined) job.phaseProgress = eventData.phase_progress
    if (eventData.phase_detail) job.phaseDetail = eventData.phase_detail
    if (eventData.current_file) job.currentFile = eventData.current_file
    if (eventData.total_files !== undefined && eventData.total_files > 0) {
      job.totalFiles = eventData.total_files
    }
    if (eventData.chunks_processed !== undefined) job.chunksProcessed = eventData.chunks_processed
    if (eventData.chunks_total !== undefined) job.chunksTotal = eventData.chunks_total
    if (eventData.overall_percent !== undefined) job.progressPercent = eventData.overall_percent
    if (eventData.error) job.error = eventData.error

    // file_index is the 1-based index of the file being worked on, so it
    // only counts as processed once that file resolves. Treating a
    // file_start as progress made the count run one ahead of reality.
    if (eventData.file_index !== undefined &&
        ['file_complete', 'file_error', 'file_skipped'].includes(eventData.event_type)) {
      job.processedFiles = eventData.file_index
    }

    switch (eventData.event_type) {
      case 'job_complete':
        job.status = 'completed'
        job.progressPercent = 100
        job.currentFile = null
        break
      case 'job_error':
        job.status = 'failed'
        job.currentFile = null
        break
      case 'job_cancelled':
        job.status = 'cancelled'
        job.currentFile = null
        break
      case 'job_cancelling':
        job.cancelRequested = true
        break
      case 'file_start':
      case 'file_complete':
      case 'file_error':
      case 'file_skipped':
      case 'phase_progress':
        job.status = 'running'
        job.queuePosition = null
        break
      default:
        break
    }

    maybeSignalDataRefresh(job.jobId, job.status, job.collectionId, job.processedFiles)
    if (isActiveStatus(previousStatus) && !isActiveStatus(job.status)) onJobFinished(job)
  }

  // When a job ends, pull its final row once: the SSE terminal event
  // carries no result summary, and the summary is where the failed files
  // are. Without this the drawer could only say "failed", never which.
  async function onJobFinished(job) {
    if (job.finalized) return
    job.finalized = true
    try {
      const response = await http.get(`/documents/upload/${job.jobId}/status`)
      const fresh = response.data
      job.resultSummary = fresh.result_summary ?? job.resultSummary
      job.processedFiles = fresh.processed_files
      job.totalFiles = fresh.total_files
      job.progressPercent = fresh.progress_percent
      job.error = fresh.error
      job.completedAt = fresh.completed_at
      job.status = fresh.status
      job.canRerun = Boolean(fresh.can_rerun)
      job.currentFile = null
      job.queuePosition = null
      job.cancelRequested = false
    } catch {
      // The summary is a nicety; the terminal status already landed.
    }
    if (!job.announced) {
      job.announced = true
      announceOutcome(job)
    }
  }

  // One toast per finished job. Files failing inside an otherwise
  // successful job was the quietest failure in the app: the job went
  // green and the sources were simply missing.
  function announceOutcome(job) {
    const ui = useUiStore()
    const failed = failedFilesOf(job)
    rememberFailures(job)
    if (job.jobType === 'delete') {
      announceDeletion(ui, job, failed)
      return
    }
    const noun = job.jobType === 'upload' ? 'Upload' : 'Indexing'
    if (job.status === 'failed') {
      ui.notify(`${noun} failed: ${job.error || 'unknown error'}`, 'error', { duration: 8000 })
      return
    }
    if (job.status === 'cancelled') {
      ui.notify(job.error || `${noun} cancelled`, 'warning')
      return
    }
    if (job.status !== 'completed') return
    const indexed = job.resultSummary?.documents_processed ?? job.processedFiles ?? 0
    // Files with nothing in them to search are said in passing, never as a warning.
    const nothing = nothingToIndex(job.resultSummary)
    const also = nothing.count ? ` ${nothing.text}.` : ''
    if (failed.length > 0) {
      // D1: one failure says why, and so do many that share a cause; several
      // causes point at the list in Sources.
      const groups = groupFailures(failed)
      let why = ' The Sources panel lists them with the reason.'
      if (failed.length === 1) why = ` ${failed[0].filename}: ${failed[0].reason || failed[0].error || ''}`
      else if (groups.length === 1) why = ` All for one reason: ${groups[0].reason}`
      ui.notify(
        `Indexed ${indexed} file${indexed === 1 ? '' : 's'}, ` +
        `${failed.length} could not be added.${why}${also}`,
        'warning',
        { duration: 9000 },
      )
    } else if (also) {
      ui.notify(`Indexed ${indexed} file${indexed === 1 ? '' : 's'}.${also}`, 'success', { duration: 7000 })
    } else {
      ui.notify(`Indexed ${indexed} file${indexed === 1 ? '' : 's'}`, 'success')
    }
  }

  function announceDeletion(ui, job, failed) {
    if (job.status === 'failed') {
      ui.notify(`Deleting sources failed: ${job.error || 'unknown error'}`, 'error', { duration: 8000 })
      return
    }
    if (job.status === 'cancelled') {
      ui.notify(job.error || 'Delete stopped', 'warning')
      return
    }
    if (job.status !== 'completed') return
    const deleted = job.resultSummary?.documents_processed ?? job.processedFiles ?? 0
    const what = job.resultSummary?.filename || `${deleted.toLocaleString()} source${deleted === 1 ? '' : 's'}`
    if (failed.length > 0) {
      ui.notify(
        `Deleted ${what}, but ${failed.length} stored file${failed.length === 1 ? '' : 's'} could not be removed — ` +
        'open Background jobs for the list.',
        'warning',
        { duration: 9000 },
      )
      return
    }
    ui.notify(`Deleted ${what}`, 'success')
  }

  function announceReindex(job) {
    const ui = useUiStore()
    if (job.status === 'completed') {
      ui.notify('Re-index complete', 'success')
    } else if (job.status === 'cancelled') {
      ui.notify(job.error || 'Re-index stopped', 'warning', { duration: 7000 })
    } else if (job.status === 'failed') {
      const raw = String(job.error || 'unknown error').replace(/\s+/g, ' ').trim()
      const detail = raw.length > 170
        ? `${raw.slice(0, 169).trimEnd()}… Open Background jobs for recovery options.`
        : raw
      ui.notify(`Re-index failed: ${detail}`, 'error', { duration: 9000 })
    }
  }

  // Jobs whose SSE stream errored out stay on polling instead of thrashing.
  const sseFallbackJobIds = new Set()

  function promoteSSEStreams() {
    if (Object.keys(eventSources.value).length >= MAX_SSE_STREAMS) return
    for (const job of uploadJobs.value) {
      if (Object.keys(eventSources.value).length >= MAX_SSE_STREAMS) break
      if (!isActiveStatus(job.status)) continue
      if (eventSources.value[job.jobId] || sseFallbackJobIds.has(job.jobId)) continue
      startSSEStream(job.jobId)
    }
  }

  function startSSEStream(jobId) {
    if (eventSources.value[jobId]) return // no duplicate connections
    if (Object.keys(eventSources.value).length >= MAX_SSE_STREAMS) return // polling has this one

    const eventSource = new EventSource(`/documents/upload/${jobId}/stream`)
    const onEvent = (e) => {
      try {
        updateFromSSEEvent(jobId, JSON.parse(e.data))
      } catch {
        // A malformed frame is not worth tearing the stream down for.
      }
    }
    const onTerminal = (e) => {
      onEvent(e)
      closeSSEStream(jobId)
      promoteSSEStreams()
      stopPollingIfNoActiveJobs()
    }

    for (const name of ['connected', 'file_start', 'phase_progress', 'file_complete',
                        'file_error', 'file_skipped', 'job_cancelling']) {
      eventSource.addEventListener(name, onEvent)
    }
    for (const name of ['job_complete', 'job_error', 'job_cancelled']) {
      eventSource.addEventListener(name, onTerminal)
    }

    eventSource.onerror = () => {
      // Includes normal end-of-stream. Close, fall back to polling for this
      // job, and promote another queued/running job if a slot freed up.
      sseFallbackJobIds.add(jobId)
      closeSSEStream(jobId)
      promoteSSEStreams()
      if (hasActiveJobs.value) startPolling()
    }

    eventSources.value[jobId] = eventSource
  }

  function closeSSEStream(jobId) {
    if (eventSources.value[jobId]) {
      eventSources.value[jobId].close()
      delete eventSources.value[jobId]
    }
  }

  function closeAllSSEStreams() {
    Object.keys(eventSources.value).forEach(jobId => closeSSEStream(jobId))
  }

  function stopPollingIfNoActiveJobs() {
    if (!hasActiveJobs.value) stopPolling()
  }

  function removeUploadJob(jobId) {
    closeSSEStream(jobId)
    sseFallbackJobIds.delete(jobId)
    dismissedJobIds.value.add(String(jobId))
    saveDismissedIds()
    uploadJobs.value = uploadJobs.value.filter(j => j.jobId !== jobId)
    promoteSSEStreams()
    stopPollingIfNoActiveJobs()
  }

  // Clear the finished jobs out of the drawer (client-side only; the
  // server keeps its history). Persisted so a refresh does not bring them back.
  function clearFinishedJobs() {
    let newestClearedMs = clearedBeforeMs.value ?? 0
    let changed = false
    uploadJobs.value = uploadJobs.value.filter(job => {
      if (isActiveStatus(job.status)) return true
      closeSSEStream(job.jobId)
      sseFallbackJobIds.delete(job.jobId)
      dismissedJobIds.value.add(String(job.jobId))
      changed = true
      const finishedMs = parseServerTimestamp(job.completedAt) ?? parseServerTimestamp(job.startedAt)
      if (finishedMs != null && finishedMs > newestClearedMs) {
        newestClearedMs = finishedMs
      }
      return false
    })
    if (changed) saveDismissedIds()
    if (newestClearedMs > 0 && newestClearedMs !== clearedBeforeMs.value) {
      saveClearedBefore(newestClearedMs)
    }
    if (reindexJob.value && !isActiveStatus(reindexJob.value.status)) {
      clearReindexJob()
    }
  }

  async function cancelUploadJob(jobId) {
    const job = uploadJobs.value.find(j => j.jobId === jobId)
    // Reflect the request straight away: a running job stops at the next
    // file boundary, which can be a minute on a large PDF, and a button
    // that looks inert gets pressed again.
    if (job) job.cancelRequested = true
    try {
      const response = await http.post(`/documents/upload/${jobId}/cancel`)
      if (response.data.status === 'cancelled' && job) {
        job.status = 'cancelled'
        job.error = job.error || response.data.message
        job.currentFile = null
        job.queuePosition = null
        closeSSEStream(jobId)
        promoteSSEStreams()
        onJobFinished(job)
        stopPollingIfNoActiveJobs()
      }
      return response.data
    } catch (err) {
      if (job) job.cancelRequested = false
      throw err
    }
  }

  async function cancelReindexJob(jobId = null) {
    if (reindexJob.value) {
      reindexJob.value = { ...reindexJob.value, cancel_requested: true }
    }
    try {
      const response = await http.post('/api/reindex/cancel', null, {
        params: jobId ? { job_id: jobId } : undefined,
      })
      if (response.data.status === 'cancelled' && reindexJob.value) {
        reindexJob.value = {
          ...reindexJob.value,
          status: 'cancelled',
          cancel_requested: false,
          current_file: null,
          error: response.data.message || 'Cancelled',
        }
        announceReindex(reindexJob.value)
        stopPollingIfNoActiveJobs()
      } else {
        startPolling()
      }
      return response.data
    } catch (err) {
      if (reindexJob.value) {
        reindexJob.value = { ...reindexJob.value, cancel_requested: false }
      }
      throw err
    }
  }

  function setReindexJob(jobData) {
    reindexJob.value = jobData
    if (jobData && isActiveStatus(jobData.status)) startPolling()
  }

  function clearReindexJob() {
    reindexJob.value = null
    stopPollingIfNoActiveJobs()
  }

  async function startCollectionReindex(collectionId, { embeddingModel = null, missingStrategy = null } = {}) {
    const url = `/api/collections/${collectionId}/reindex`
    const payload = {}
    if (embeddingModel) payload.embedding_model = embeddingModel
    if (missingStrategy) payload.missing_strategy = missingStrategy
    const response = Object.keys(payload).length
      ? await http.post(url, payload)
      : await http.post(url)
    const data = response.data
    setReindexJob({
      id: data.job_id,
      collection_id: collectionId,
      status: 'pending',
      total_documents: 0,
      processed_documents: 0,
      current_file: null,
      started_at: new Date().toISOString(),
    })
    startPolling()
    return data
  }

  // A job with a stream is still polled now and then: a proxy that buffers
  // event streams delivers nothing and raises no error, and without this such
  // a job would sit at its first percent until the page was reloaded.
  const STREAMED_JOB_POLL_EVERY = 5
  let pollCount = 0
  // A slow server must not get a new round of requests on top of a round it
  // has not answered yet.
  let pollInFlight = false

  async function pollAllJobs() {
    if (pollInFlight) return
    pollInFlight = true
    pollCount += 1
    try {
      // Poll upload jobs (fallback when SSE is not available)
      for (const job of uploadJobs.value) {
        if (!isActiveStatus(job.status)) continue
        if (eventSources.value[job.jobId] && pollCount % STREAMED_JOB_POLL_EVERY !== 0) continue
        try {
          const response = await http.get(`/documents/upload/${job.jobId}/status`)
          updateUploadJob(response.data)
        } catch (err) {
          // A job row that has gone missing is not coming back; drop it
          // rather than polling a 404 forever.
          if (err?.status === 404) removeUploadJob(job.jobId)
        }
      }

      // Poll reindex job
      if (reindexJob.value && isActiveStatus(reindexJob.value.status)) {
        try {
          const response = await http.get('/api/reindex/status')
          reindexJob.value = response.data
          if (reindexJob.value) {
            maybeSignalDataRefresh(
              'reindex',
              reindexJob.value.status,
              reindexJob.value.collection_id,
              reindexJob.value.processed_documents,
            )
            if (!isActiveStatus(reindexJob.value.status)) announceReindex(reindexJob.value)
          }
        } catch (err) {
          if (err?.status === 404) reindexJob.value = null
        }
      }
    } finally {
      pollInFlight = false
    }

    stopPollingIfNoActiveJobs()
  }

  // D2: the poll waits longer after each failure in a row (up to 30 s), skips
  // a hidden tab, and stops for good once the server says the person is
  // signed out. A self-rescheduling timer, so the wait can change.
  const POLL_BASE_MS = 1500
  const POLL_MAX_MS = 30000
  let pollFailures = 0
  let pollPaused = false

  function nextPollDelay() {
    return Math.min(POLL_MAX_MS, POLL_BASE_MS * 2 ** Math.min(pollFailures, 5))
  }

  function scheduleNextPoll() {
    pollingInterval.value = setTimeout(async () => {
      pollingInterval.value = null
      const ui = useUiStore()
      if (ui.authRequired) return
      if (typeof document !== 'undefined' && document.hidden) {
        pollPaused = true
        return
      }
      const before = ui.offline
      await pollAllJobs()
      pollFailures = ui.offline ? pollFailures + 1 : 0
      if (!before && ui.offline) pollFailures = Math.max(pollFailures, 1)
      if (hasActiveJobs.value && !pollingInterval.value) scheduleNextPoll()
    }, nextPollDelay())
  }

  function startPolling() {
    if (pollingInterval.value) return // Already polling
    if (useUiStore().authRequired) return
    scheduleNextPoll()
  }

  function stopPolling() {
    if (pollingInterval.value) {
      clearTimeout(pollingInterval.value)
      pollingInterval.value = null
    }
  }

  if (typeof document !== 'undefined') {
    document.addEventListener('visibilitychange', () => {
      if (!document.hidden && pollPaused) {
        pollPaused = false
        if (hasActiveJobs.value) {
          pollAllJobs()
          startPolling()
        }
      }
    })
  }

  // Restore state on startup: jobs still running (they live in server
  // threads and survive the tab), plus recent finished ones so their
  // outcomes are still readable after a refresh.
  async function checkActiveJobs() {
    try {
      const reindexResponse = await http.get('/api/reindex/status')
      if (reindexResponse.data && (isActiveStatus(reindexResponse.data.status) || reindexJob.value?.id === reindexResponse.data.id)) {
        setReindexJob(reindexResponse.data)
      }
    } catch {
      // No active reindex job
    }

    try {
      // Pick up dismissals saved by another tab before evaluating history.
      for (const id of readDismissedIds()) dismissedJobIds.value.add(id)
      const storedCleared = readClearedBefore()
      if (storedCleared != null && (clearedBeforeMs.value == null || storedCleared > clearedBeforeMs.value)) {
        clearedBeforeMs.value = storedCleared
      }

      const response = await http.get('/documents/jobs', { params: { limit: 15 } })
      for (const job of response.data || []) {
        if (uploadJobs.value.some(j => j.jobId === job.job_id)) {
          updateUploadJob(job)
          continue
        }
        if (!isActiveStatus(job.status) && !shouldRestoreFinishedJob(job)) continue
        const record = addUploadJob(job)
        // History restored at startup is already known, so it does not
        // toast. A job restored while still running keeps its flags clear:
        // when it ends, this tab reports the outcome like any other.
        if (!isActiveStatus(job.status)) {
          record.announced = true
          record.finalized = true
          record.reloaded = true
        }
      }
    } catch {
      // History is a nicety — fall back to active jobs alone.
      try {
        const active = await http.get('/documents/upload/active')
        for (const job of active.data || []) {
          if (uploadJobs.value.some(j => j.jobId === job.job_id)) {
            updateUploadJob(job)
            continue
          }
          addUploadJob(job)
        }
      } catch {
        // Nothing to restore.
      }
    }
  }

  // Cleanup on unmount
  function cleanup() {
    stopPolling()
    closeAllSSEStreams()
    sseFallbackJobIds.clear()
  }

  // Public method to refresh jobs from the server (e.g., after starting a new job)
  async function refreshJobs() {
    await checkActiveJobs()
  }

  // "Run again": a new job for what an interrupted one did not finish.
  async function rerunUploadJob(jobId) {
    const response = await http.post(`/documents/upload/${jobId}/rerun`)
    const old = uploadJobs.value.find(j => j.jobId === jobId)
    if (old) old.canRerun = false
    addUploadJob({
      job_id: response.data.job_id,
      collection_id: response.data.collection_id ?? old?.collectionId,
      status: response.data.status || 'pending',
      total_files: response.data.total_files ?? 0,
      processed_files: response.data.processed_files ?? 0,
      job_type: response.data.job_type ?? old?.jobType,
      queue_position: response.data.queue_position ?? null,
    })
    startPolling()
    return response.data
  }

  return {
    // State
    uploadJobs,
    reindexJob,

    // Computed
    hasActiveJobs,
    activeJobCount,
    allJobs,
    finishedJobs,
    connectionMode,

    // Helpers
    isActiveStatus,
    pendingDeletion,

    // Live-refresh signal (throttled; watched by App and SourcesSidebar)
    dataRefreshTick,
    dataRefreshCollectionId,

    // U2: failed files, kept until retried or dismissed
    failedSources,
    failedFor,
    dismissFailed,
    retryFailed,
    rememberFailures,
    rememberRefused,

    // Actions
    addUploadJob,
    deleteSources,
    updateUploadJob,
    removeUploadJob,
    clearFinishedJobs,
    cancelUploadJob,
    cancelReindexJob,
    startCollectionReindex,
    rerunUploadJob,
    setReindexJob,
    clearReindexJob,
    pollAllJobs,
    startPolling,
    stopPolling,
    checkActiveJobs,
    refreshJobs,
    cleanup,
    startSSEStream,
    closeSSEStream,
  }
})
