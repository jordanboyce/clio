<template>
  <!-- Center pane: calm event overview, evidence links, and progressive-disclosure verification. -->
  <main class="h-full min-h-0 overflow-y-auto px-5 py-4 space-y-5 bg-base-100" data-testid="workbench-center-pane">
    <div v-if="loading" class="py-12 text-center text-xs text-base-content/55">
      <span class="loading loading-spinner loading-sm mr-2" aria-hidden="true" />Loading…
    </div>

    <div v-else-if="!basis" class="py-12 text-center text-sm text-base-content/55">
      Select an event on the left to review its supporting evidence.
    </div>

    <template v-else>
      <!-- Quiet Entity Header + Compact Inline Parameters -->
      <header class="space-y-2 pb-3 border-b border-base-300/60">
        <div class="flex items-start justify-between gap-3">
          <div class="min-w-0">
            <div class="flex items-center gap-2">
              <h2 class="text-base font-semibold font-mono truncate" data-testid="workbench-entity-title">
                {{ basis.entity.native_id }}
              </h2>
              <span
                class="text-xs font-medium"
                :class="summaryTextClass(basis.basis_summary.status)"
                data-testid="workbench-basis-status"
              >
                {{ friendlySummary(basis.basis_summary.status) }}
              </span>
            </div>
            <p v-if="basis.entity.description" class="text-sm text-base-content/75 mt-0.5 leading-snug">
              {{ basis.entity.description }}
            </p>
          </div>
          <div class="flex items-center gap-1.5 shrink-0">
            <button
              type="button"
              class="btn btn-sm btn-ghost border border-base-300"
              :disabled="proposing"
              data-testid="workbench-propose-btn"
              @click="$emit('propose')"
            >
              <Sparkles :size="13" aria-hidden="true" />
              <span>{{ proposing ? 'Finding…' : 'Find basis' }}</span>
            </button>

            <details class="dropdown dropdown-end" data-testid="workbench-export-menu">
              <summary class="btn btn-sm btn-ghost border border-base-300 list-none [&::-webkit-details-marker]:hidden">
                <Download :size="13" aria-hidden="true" />
                <span>Export</span>
              </summary>
              <ul class="dropdown-content menu menu-xs bg-base-100 rounded-md border border-base-300 shadow-sm w-36 mt-1 p-1 z-20">
                <li>
                  <a :href="bundleHref('pdf')" download data-testid="export-bundle-pdf">Verification PDF</a>
                </li>
                <li>
                  <a :href="bundleHref('md')" download data-testid="export-bundle-md">Markdown (.md)</a>
                </li>
                <li>
                  <a :href="bundleHref('json')" download data-testid="export-bundle-json">Signed JSON</a>
                </li>
              </ul>
            </details>
          </div>
        </div>

        <p v-if="inlineFacts.length" class="text-xs text-base-content/60 font-mono tabular-nums">
          {{ inlineFacts.join(' · ') }}
        </p>
      </header>

      <!-- Calm Left-Bordered Stale Revision Notice -->
      <div
        v-if="basis.basis_summary.stale_count > 0"
        class="border-l-2 border-warning pl-3 py-1 text-xs text-base-content/80 space-y-0.5"
        role="alert"
        data-testid="workbench-stale-alert"
      >
        <p class="font-medium text-warning">
          Source revision updated
        </p>
        <p class="text-base-content/70">
          {{ basis.basis_summary.stale_count }} linked citation{{ basis.basis_summary.stale_count === 1 ? '' : 's' }} came from a superseded source. Review the active revision below.
        </p>
      </div>

      <!-- Linked & Candidate Evidence -->
      <section class="space-y-3">
        <h3 class="text-xs font-medium text-base-content/55">
          Supporting evidence ({{ basis.links.length }})
        </h3>

        <div v-if="!basis.links.length" class="py-8 text-center text-xs text-base-content/60 space-y-1">
          <p>No supporting passages linked yet.</p>
          <p>Use <strong>Find basis</strong> to search active sources.</p>
        </div>

        <article
          v-for="link in basis.links"
          :key="link.link_id"
          class="rounded-lg border p-3.5 space-y-2 transition-colors cursor-pointer"
          :class="selectedCitationId === link.citation.citation_id ? 'border-primary/60 bg-base-200/40' : 'border-base-300/70 hover:border-base-content/25'"
          :data-testid="`workbench-link-${link.citation.citation_id}`"
          @click="$emit('select-citation', link.citation)"
        >
          <div class="flex items-baseline justify-between gap-2">
            <div class="min-w-0">
              <span class="text-sm font-medium break-all">{{ link.citation.filename }}</span>
              <span class="text-xs text-base-content/55 font-mono ml-1.5">p.{{ link.citation.page_number }}</span>
            </div>
            <span class="text-[11px] font-medium shrink-0" :class="stateTextClass(link.lifecycle_state)">
              {{ friendlyState(link.lifecycle_state) }}
            </span>
          </div>

          <p v-if="link.citation.section_path" class="text-xs text-base-content/60">
            {{ link.citation.section_path }}
          </p>

          <p class="text-xs text-base-content/80 line-clamp-3 leading-relaxed">
            {{ link.citation.excerpt }}
          </p>

          <div v-if="link.stale_warning" class="space-y-1.5" @click.stop>
            <p class="text-xs text-warning">
              Superseded by {{ link.stale_warning.superseding_filename || link.stale_warning.superseding_doc_id }}
              <span v-if="link.stale_warning.superseding_revision"> ({{ link.stale_warning.superseding_revision }})</span>.
            </p>
            <details
              v-if="link.stale_warning.cited_document_id && link.stale_warning.superseding_doc_id"
              class="text-xs"
              :data-testid="`revision-diff-disclosure-${link.link_id}`"
              @toggle="onDiffToggle($event, link)"
            >
              <summary class="cursor-pointer text-base-content/65 hover:text-base-content">
                Compare revisions
              </summary>
              <div class="mt-2 rounded-md border border-base-300/70 bg-base-200/35 p-2.5 space-y-2">
                <p v-if="diffState[link.link_id]?.loading" class="text-base-content/55">
                  Comparing revisions…
                </p>
                <p v-else-if="diffState[link.link_id]?.error" class="text-error">
                  {{ diffState[link.link_id].error }}
                </p>
                <template v-else-if="diffState[link.link_id]?.data">
                  <div v-if="diffState[link.link_id].data.numeric_deltas?.length" class="flex flex-wrap gap-1.5">
                    <span
                      v-for="(delta, dIdx) in diffState[link.link_id].data.numeric_deltas"
                      :key="dIdx"
                      class="rounded bg-warning/15 text-warning px-1.5 py-0.5 font-mono text-[11px]"
                      data-testid="revision-numeric-delta"
                    >
                      {{ delta.from }} → {{ delta.to }}
                    </span>
                  </div>
                  <div
                    v-for="(sec, sIdx) in (diffState[link.link_id].data.sections || []).slice(0, 3)"
                    :key="sIdx"
                    class="space-y-1"
                  >
                    <p class="font-medium text-base-content/75">
                      {{ sec.section_path }}
                      <span class="font-normal text-base-content/50">({{ sec.change_type }})</span>
                    </p>
                    <pre
                      v-if="sec.diff_lines?.length"
                      class="font-mono text-[11px] leading-snug whitespace-pre-wrap text-base-content/75 overflow-x-auto"
                    >{{ sec.diff_lines.slice(0, 8).join('\n') }}</pre>
                  </div>
                  <p v-if="!(diffState[link.link_id].data.sections || []).length" class="text-base-content/55">
                    No text changes detected between indexed spans.
                  </p>
                </template>
              </div>
            </details>
          </div>

          <p v-if="link.rationale && link.lifecycle_state === 'ENGINEER_VERIFIED'" class="text-xs text-base-content/65">
            {{ link.rationale }}
            <span v-if="link.verified_by" class="text-base-content/45"> — {{ link.verified_by }}</span>
          </p>

          <!-- Quiet Action Bar -->
          <div class="pt-1 flex items-center gap-3 text-xs" @click.stop>
            <button
              v-if="link.lifecycle_state !== 'ENGINEER_VERIFIED' && link.citation.is_active_revision"
              type="button"
              class="btn btn-xs btn-primary"
              :data-testid="`verify-open-${link.citation.citation_id}`"
              @click="openVerifyForm(link)"
            >
              <ShieldCheck :size="12" aria-hidden="true" />
              Verify
            </button>
            <button
              v-if="link.lifecycle_state === 'DRAFT_AI_PROPOSED'"
              type="button"
              class="link link-hover text-base-content/60"
              @click="quickTransition(link, 'UNDER_REVIEW')"
            >
              Mark for review
            </button>
            <button
              v-if="link.lifecycle_state !== 'REJECTED'"
              type="button"
              class="link link-hover text-base-content/50 hover:text-error"
              @click="quickTransition(link, 'REJECTED')"
            >
              Dismiss
            </button>
          </div>

          <!-- Inline Verification Form -->
          <form
            v-if="verifyingLinkId === link.link_id"
            class="mt-2 pt-2 border-t border-base-300/60 space-y-2"
            @submit.prevent="submitVerify(link)"
            @click.stop
          >
            <textarea
              v-model="verifyRationale"
              rows="2"
              required
              class="textarea textarea-bordered textarea-xs w-full"
              placeholder="Brief engineering rationale for this basis…"
              data-testid="verify-rationale-input"
            />
            <div class="flex items-center justify-end gap-2">
              <button type="button" class="btn btn-xs btn-ghost" @click="verifyingLinkId = null">Cancel</button>
              <button
                type="submit"
                class="btn btn-xs btn-primary"
                :disabled="verifying || !verifyRationale.trim()"
                data-testid="verify-submit-btn"
              >
                {{ verifying ? 'Saving…' : 'Record verification' }}
              </button>
            </div>
          </form>
        </article>
      </section>

      <!-- Collapsed Verification History -->
      <details v-if="basis.verifications?.length" class="pt-2 border-t border-base-300/50 text-xs">
        <summary class="cursor-pointer text-base-content/55 hover:text-base-content">
          Verification history ({{ basis.verifications.length }})
        </summary>
        <ul class="mt-2 space-y-1 text-[11px] text-base-content/65 font-mono">
          <li v-for="v in basis.verifications" :key="v.verification_id" class="flex justify-between gap-2">
            <span>#{{ v.sequence_num }} {{ friendlyState(v.new_state) }} · {{ v.reviewer_id }}</span>
            <span class="text-base-content/45" :title="v.record_sha256">{{ v.record_sha256.slice(0, 10) }}</span>
          </li>
        </ul>
      </details>
    </template>
  </main>
</template>

<script setup>
import { computed, reactive, ref, watch } from 'vue'
import { Download, ShieldCheck, Sparkles } from 'lucide-vue-next'
import { workbenchApi } from '../../utils/workbenchApi'

const props = defineProps({
  collectionId: { type: String, default: 'default' },
  projectId: { type: String, default: '' },
  basis: { type: Object, default: null },
  selectedCitationId: { type: String, default: '' },
  loading: { type: Boolean, default: false },
  proposing: { type: Boolean, default: false },
  verifying: { type: Boolean, default: false },
})

const emit = defineEmits(['select-citation', 'propose', 'verify'])

const verifyingLinkId = ref(null)
const verifyRationale = ref('')
const diffState = reactive({})

watch(() => props.basis?.entity?.canonical_entity_id, () => {
  verifyingLinkId.value = null
  for (const k of Object.keys(diffState)) delete diffState[k]
})

function bundleHref(format) {
  const proj = props.projectId || props.basis?.entity?.project_id || ''
  const nativeId = props.basis?.entity?.native_id || ''
  if (!proj || !nativeId) return '#'
  return workbenchApi.entityBundleUrl(props.collectionId, proj, nativeId, format)
}

async function onDiffToggle(event, link) {
  if (!event?.target?.open) return
  if (diffState[link.link_id]?.data || diffState[link.link_id]?.loading) return
  diffState[link.link_id] = { loading: true, data: null, error: '' }
  try {
    const data = await workbenchApi.revisionDiff(props.collectionId, {
      fromDocId: link.stale_warning.cited_document_id,
      toDocId: link.stale_warning.superseding_doc_id,
    })
    diffState[link.link_id] = { loading: false, data, error: '' }
  } catch (err) {
    diffState[link.link_id] = { loading: false, data: null, error: err?.message || 'Could not load revision diff.' }
  }
}

const inlineFacts = computed(() => {
  const e = props.basis?.entity
  if (!e) return []
  const items = []
  if (e.mean_probability != null) items.push(`p = ${formatNum(e.mean_probability)}`)
  if (e.failure_rate != null) items.push(`λ = ${formatNum(e.failure_rate)}/h`)
  if (e.mission_time_hr != null) items.push(`${e.mission_time_hr} h`)
  if (e.distribution_type) items.push(e.distribution_type)
  if (e.importance?.fv != null) items.push(`FV ${formatNum(e.importance.fv)}`)
  if (e.importance?.raw != null) items.push(`RAW ${formatNum(e.importance.raw)}`)
  return items
})

function openVerifyForm(link) {
  verifyingLinkId.value = link.link_id
  verifyRationale.value = link.rationale && !link.rationale.startsWith('Proposed by Clio') ? link.rationale : ''
}

function submitVerify(link) {
  emit('verify', {
    entityId: props.basis.entity.canonical_entity_id,
    citationId: link.citation.citation_id,
    relationType: link.relation_type,
    targetState: 'ENGINEER_VERIFIED',
    rationale: verifyRationale.value.trim(),
  })
  verifyingLinkId.value = null
  verifyRationale.value = ''
}

function quickTransition(link, targetState) {
  emit('verify', {
    entityId: props.basis.entity.canonical_entity_id,
    citationId: link.citation.citation_id,
    relationType: link.relation_type,
    targetState,
    rationale: targetState === 'REJECTED' ? 'Dismissed during basis review.' : 'Marked for formal review.',
  })
}

function summaryTextClass(status) {
  if (status === 'STALE_BASIS_WARNING') return 'text-warning'
  if (status === 'VERIFIED') return 'text-success'
  if (status === 'UNDER_REVIEW') return 'text-info'
  return 'text-base-content/50'
}

function friendlySummary(status) {
  return {
    STALE_BASIS_WARNING: 'Stale revision',
    VERIFIED: 'Verified',
    UNDER_REVIEW: 'In review',
    CANDIDATE_ONLY: 'Draft',
    MISSING_BASIS: 'Unlinked',
  }[status] || status
}

function stateTextClass(state) {
  if (state === 'ENGINEER_VERIFIED') return 'text-success'
  if (state === 'SUPERSEDED_BY_DOC_UPDATE') return 'text-warning'
  if (state === 'UNDER_REVIEW') return 'text-info'
  if (state === 'REJECTED') return 'text-base-content/40 line-through'
  return 'text-base-content/55'
}

function friendlyState(state) {
  return {
    ENGINEER_VERIFIED: 'Verified',
    SUPERSEDED_BY_DOC_UPDATE: 'Superseded',
    UNDER_REVIEW: 'In review',
    DRAFT_AI_PROPOSED: 'Suggested',
    REJECTED: 'Dismissed',
  }[state] || state
}

function formatNum(val) {
  if (val == null) return '—'
  const n = Number(val)
  if (!Number.isFinite(n)) return '—'
  return n !== 0 && Math.abs(n) < 0.01 ? n.toExponential(2) : n.toPrecision(3)
}
</script>
