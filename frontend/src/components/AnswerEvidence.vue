<template>
  <div
    class="relative"
    @mouseover="onCitationHover"
    @mouseout="onCitationLeave"
    @focusin="onCitationFocus"
    @focusout="onCitationLeave"
    @keydown.esc="closePopover"
  >
    <!-- Required AI disclaimer label (CLIO_PROFILE=public or REQUIRE_AI_DISCLAIMER=true) -->
    <div
      v-if="disclaimerLabel"
      class="mb-2 inline-flex items-center gap-1.5 rounded-md border border-base-300 bg-base-200/70 px-2.5 py-1 text-xs font-medium text-base-content/80"
      role="note"
      data-testid="ai-disclaimer"
    >
      {{ disclaimerLabel }}
    </div>
    <!-- eslint-disable-next-line vue/no-v-html -- renderEvidenceMarkdown sanitizes with DOMPurify, then adds controls from text nodes only -->
    <div class="chat-markdown" :class="{ 'is-answer': answer }" @click="reviewCitation" v-html="html"></div>

    <!-- Hover / focus citation preview popover (Perplexity-style in-place check) -->
    <div
      v-if="hoveredSource"
      class="citation-popover fixed z-[140] w-80 max-w-[calc(100vw-1.5rem)] rounded-xl border border-base-300 bg-base-100 shadow-xl p-3 text-left no-print"
      :style="popoverStyle"
      role="tooltip"
      data-testid="citation-popover"
      @mouseenter="cancelClosePopover"
      @mouseleave="scheduleClosePopover"
    >
      <div class="flex items-start justify-between gap-2">
        <div class="min-w-0">
          <div class="flex items-center gap-1.5 flex-wrap">
            <span class="font-mono text-[11px] font-semibold text-primary">[Source {{ hoveredIndex + 1 }}]</span>
            <span v-if="hoveredSource.page_number" class="font-mono text-[11px] text-base-content/55">
              {{ locationLabel(hoveredSource.filename, hoveredSource.page_number) }}
            </span>
            <span
              v-if="showLabel(hoveredSource.sensitivity)"
              class="badge badge-xs"
              :class="labelBadgeClass(hoveredSource.sensitivity)"
            >{{ hoveredSource.sensitivity }}</span>
          </div>
          <p class="text-xs font-semibold text-base-content truncate mt-0.5" :title="hoveredSource.filename">
            {{ hoveredSource.filename }}
          </p>
        </div>
      </div>
      <p v-if="hoveredSource.superseded_by" class="mt-1 text-[11px] text-warning font-medium">
        Older version — replaced by {{ hoveredSource.superseded_by.filename || hoveredSource.superseded_by }}
      </p>
      <p
        v-if="hoveredCheck"
        class="mt-1 text-[11px] text-warning font-medium"
        data-testid="popover-check-warning"
      >
        {{ hoveredCheck.reason === 'polarity_mismatch' ? 'Polarity differs from passage' : 'Not matched in passage' }}<template v-if="hoveredCheck.missing?.length">: {{ hoveredCheck.missing.join(', ') }}</template>
      </p>
      <div class="mt-1.5 flex items-start gap-2">
        <img
          v-if="hoveredPreviewUrl"
          :src="hoveredPreviewUrl"
          :alt="previewAlt(hoveredSource)"
          loading="lazy"
          decoding="async"
          class="w-12 h-16 object-cover rounded border border-base-300 bg-base-200 flex-shrink-0"
          data-testid="popover-preview"
        >
        <p class="text-xs leading-relaxed text-base-content/80 line-clamp-4 whitespace-pre-wrap break-words min-w-0 flex-1">
          {{ hoveredSnippet }}
        </p>
      </div>
      <div class="mt-2 pt-2 border-t border-base-300/60 flex items-center justify-between gap-2 text-[11px]">
        <button
          type="button"
          class="link link-primary font-medium"
          data-testid="popover-inspect"
          @click="inspectHovered"
        >Inspect passage</button>
        <a
          v-if="sourceHref(hoveredSource)"
          :href="sourceHref(hoveredSource)"
          target="_blank"
          rel="noopener noreferrer"
          class="inline-flex items-center gap-1 text-base-content/65 hover:text-base-content"
        >
          <span>{{ hoveredSource.source_format === 'pdf' && hoveredSource.page_number ? `Page ${hoveredSource.page_number}` : 'Open original' }}</span>
          <ExternalLink :size="11" aria-hidden="true" />
        </a>
      </div>
    </div>

    <!-- Specifics the answer states that no evidence holds: sentences that
         cite nothing, checked against every passage, the question, the
         overview and table results (services/answer_check.py). -->
    <div v-if="!streaming && uncited.length" class="mt-3 border-s-2 border-warning ps-3 py-1" data-testid="uncited-claims">
      <p class="text-xs font-medium">
        Not in any retrieved passage. Check {{ uncited.length === 1 ? 'this' : 'these' }} before relying on {{ uncited.length === 1 ? 'it' : 'them' }}:
      </p>
      <ul class="mt-1 space-y-1">
        <li v-for="(claim, index) in uncited" :key="index" class="text-xs leading-relaxed text-base-content/80">
          “{{ claim.sentence }}”
          <span class="text-warning whitespace-nowrap">· {{ (claim.missing || []).join(', ') }}</span>
        </li>
      </ul>
    </div>
    <!-- An answer that cites nothing: say what was looked through, so a
         "not found" can be judged rather than trusted. -->
    <p v-if="unsourced" class="mt-3 text-xs text-base-content/70 leading-relaxed" data-testid="answer-unsourced">
      This answer cites none of the {{ sources.length }} passage{{ sources.length === 1 ? '' : 's' }} found in
      <span class="font-medium">{{ searched || 'the sources searched' }}</span><template v-if="closest.length">; the closest {{ closest.length === 1 ? 'was' : 'were' }} {{ closest.join(', ') }}</template>.
      <button type="button" class="link link-primary" @click="openAll">Review them</button>,
      or try Find for the exact words if you expected an answer.
    </p>

    <!-- Cited figures & diagrams rail: surfaces real plots/schematics from cited
         passages directly beside the answer (only when figures exist). -->
    <div
      v-if="answer && !streaming && citedFigures.length"
      class="mt-3 pt-2 border-t border-base-300/60"
      data-testid="cited-figures-rail"
    >
      <div class="text-[11px] font-medium text-base-content/55 mb-1.5">
        Figures from cited sources
      </div>
      <div class="flex items-stretch gap-2 overflow-x-auto pb-1">
        <div
          v-for="fig in citedFigures"
          :key="fig.key"
          class="group flex-shrink-0 w-36 rounded-lg border border-base-300 bg-base-200/40 hover:border-primary/50 overflow-hidden transition-colors flex flex-col"
        >
          <a
            :href="fig.href"
            target="_blank"
            rel="noopener noreferrer"
            class="h-20 bg-base-200 flex items-center justify-center overflow-hidden"
            :title="fig.caption || fig.alt"
            :aria-label="`Open ${fig.alt}`"
          >
            <img
              :src="fig.href"
              :alt="fig.alt"
              loading="lazy"
              decoding="async"
              class="w-full h-full object-contain"
              @error="failedFigures.add(fig.key)"
            >
          </a>
          <div class="px-2 py-1 text-[11px] leading-tight">
            <div class="flex items-center gap-1 text-base-content/60 font-mono">
              <button
                type="button"
                class="text-primary font-semibold hover:underline flex-shrink-0"
                :title="`Inspect source ${fig.sourceNumber}: ${fig.filename}`"
                :aria-label="`Inspect source ${fig.sourceNumber}`"
                :data-testid="`figure-inspect-${fig.sourceNumber}`"
                @click="openSourceAt(fig.sourceNumber)"
              >[{{ fig.sourceNumber }}]</button>
              <span class="truncate">{{ fig.filename }}</span>
            </div>
            <p v-if="fig.caption" class="text-base-content/75 truncate mt-0.5">{{ fig.caption }}</p>
          </div>
        </div>
      </div>
    </div>

    <!-- Source strip: every passage behind the answer, one glance, one click
         to the evidence. Numbers match the [Source N] citations in the prose. -->
    <div v-if="sources.length && !streaming" class="mt-3 flex flex-wrap gap-1.5" role="list" aria-label="Sources" @click="reviewCitation">
      <button
        v-for="(source, index) in visibleSources" :key="index" type="button" role="listitem"
        class="btn btn-xs btn-ghost h-auto min-h-0 py-1 px-2 gap-1.5 font-normal max-w-full border border-base-300 hover:border-base-content/30"
        :data-source-chip="index + 1"
        :title="chipTitle(source)"
        :aria-label="`Review source ${index + 1}: ${source.filename}`"
      >
        <span class="font-mono text-base-content/60 tabular-nums">{{ index + 1 }}</span>
        <span class="truncate max-w-[12rem]">{{ source.filename }}</span>
        <span v-if="source.page_number" class="text-base-content/50">{{ locationLabel(source.filename, source.page_number) }}</span>
      </button>
      <button
        v-if="sources.length > MAX_CHIPS" type="button"
        class="btn btn-xs btn-ghost h-auto min-h-0 py-1 px-2 font-normal text-base-content/60"
        :aria-label="`Review all ${sources.length} sources`"
        @click.stop="openAll"
      >+{{ sources.length - MAX_CHIPS }} more</button>
    </div>
    <details v-if="sources.length" ref="evidencePanel" class="group mt-4 border-t border-base-300 pt-3">
      <summary class="cursor-pointer list-none [&::-webkit-details-marker]:hidden text-sm font-medium py-1 flex items-center flex-wrap gap-x-2 gap-y-1">
        <ChevronRight :size="14" class="text-base-content/50 transition-transform group-open:rotate-90 shrink-0" aria-hidden="true" />
        <span>Review evidence <span class="font-normal text-base-content/65">· {{ sources.length }} {{ sources.length === 1 ? 'passage' : 'passages' }}</span></span>
        <span
          v-if="verificationStatus"
          class="inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-[11px] font-medium"
          :class="verificationStatus.ok ? 'bg-success/12 text-success' : 'bg-warning/15 text-warning'"
          :title="verificationStatus.title"
          data-testid="answer-check-badge"
        >
          <ShieldCheck v-if="verificationStatus.ok" :size="12" aria-hidden="true" />
          <AlertTriangle v-else :size="12" aria-hidden="true" />
          <span>{{ verificationStatus.label }}</span>
        </span>
      </summary>
      <p class="text-xs text-base-content/60 mt-2 mb-3 leading-relaxed">
        Cited figures, dates, identifiers, quotes and polarity are checked in code. Verify wording and exceptions in the original.
      </p>
      <ol class="divide-y divide-base-300">
        <li v-for="(source, index) in sources" :key="index" :id="`${id}-source-${index + 1}`"
          tabindex="-1" class="py-3 px-2.5 -mx-2.5 scroll-mt-4 rounded-lg transition-colors"
          :class="{ 'bg-primary/[0.06]': selected === index + 1 }">
          <div class="flex flex-wrap items-baseline gap-x-2 gap-y-1 text-sm">
            <span class="font-mono text-xs text-primary/85 font-medium">[Source {{ index + 1 }}]</span>
            <span class="font-semibold break-all">{{ source.filename }}</span>
            <span v-if="source.page_number" class="text-xs text-base-content/65 font-mono">{{ locationLabel(source.filename, source.page_number) }}</span>
            <span v-if="showLabel(source.sensitivity)" class="badge badge-sm" :class="labelBadgeClass(source.sensitivity)">{{ source.sensitivity }}</span>
          </div>
          <SupersedeNote :source="source" />
          <InstructionTextNote :source="source" />
          <div class="flex items-start gap-3 mt-2">
            <PagePreview :source="source" :href="sourceHref(source)" />
            <div class="min-w-0 flex-1">
              <p class="text-sm leading-relaxed whitespace-pre-wrap break-words max-w-prose" :class="{ 'quoted-passage': source.instruction_text }">{{ source.text_snippet || 'No passage preview available.' }}</p>
              <FigureStrip :source="source" />
              <a v-if="praTargetFor(source)" :href="praHref(praTargetFor(source))"
                class="inline-flex items-center gap-1.5 min-h-9 text-sm font-medium text-primary hover:underline mt-1"
                data-testid="open-pra-model"
                :aria-label="`Open the model ${source.filename}`"
                @click="openModel($event, source)">Open the model</a>
              <a v-else-if="sourceHref(source)" :href="sourceHref(source)" target="_blank" rel="noopener noreferrer"
                class="inline-flex items-center gap-1.5 min-h-9 text-sm font-medium text-primary hover:underline mt-1"
                :aria-label="`Open ${source.filename}, page or section ${source.page_number || 1}, in a new tab`">
                <span>{{ source.source_format === 'pdf' && source.page_number ? `Open page ${source.page_number}` : 'Open original' }}</span>
                <ExternalLink :size="13" aria-hidden="true" />
              </a>
            </div>
          </div>
        </li>
      </ol>
    </details>
    <p v-else-if="!streaming && content" class="mt-3 text-xs text-base-content/70 leading-relaxed">
      No passages attached. Review any table results in Search activity, or ask for supporting passages.
    </p>
  </div>
</template>

<script setup>
import { computed, getCurrentInstance, nextTick, onBeforeUnmount, reactive, ref, useId, watch } from 'vue'
import { AlertTriangle, ChevronRight, ExternalLink, ShieldCheck } from 'lucide-vue-next'
import { citesASource, closestFiles, figureAlt, figureHref, previewAlt, previewHref, renderEvidenceMarkdown, sourceHref } from '../utils/answerEvidence'
import { locationLabel } from '../utils/fileTypes'
import { labelBadgeClass, showLabel } from '../utils/governance'
import { isPlainClick, praHref, praTargetFor } from '../utils/praFormat'
import { useUiStore } from '../stores/uiStore'
import { useUserStore } from '../stores/userStore'
import SupersedeNote from './SupersedeNote.vue'
import InstructionTextNote from './InstructionTextNote.vue'
import PagePreview from './PagePreview.vue'
import FigureStrip from './FigureStrip.vue'

const props = defineProps({
  content: { type: String, default: '' },
  sources: { type: Array, default: () => [] },
  streaming: Boolean,
  // C4: cited sentences not supported by their passage (from the server).
  checks: { type: Array, default: () => [] },
  // Sentences that cite nothing and state what no evidence holds (from the server).
  uncited: { type: Array, default: () => [] },
  // Where the turn looked, in words ("Operations", "all collections").
  searched: { type: String, default: '' },
  // Long-form answer on the page: gets the reading measure. Off for
  // compact places (search synthesis) that set their own width.
  answer: Boolean,
  // Optional server-provided AI disclaimer override.
  disclaimer: { type: String, default: '' },
  // When true, clicking a citation opens the parent's side-by-side reader
  // pane instead of expanding the inline drawer at the bottom.
  readerMode: { type: Boolean, default: false },
})

const emit = defineEmits(['inspect-source'])

const activePinia = getCurrentInstance()?.appContext?.config?.globalProperties?.$pinia || null
const userStore = activePinia ? useUserStore(activePinia) : null
const disclaimerLabel = computed(() => {
  if (props.disclaimer) return props.disclaimer
  if (userStore?.requireAiDisclaimer && userStore?.aiDisclaimerText) return userStore.aiDisclaimerText
  return ''
})
const verificationStatus = computed(() => {
  if (!props.answer || props.streaming || !props.sources.length || !props.content) return null
  if (!citesASource(props.content)) return null
  const flagged = (props.checks?.length || 0) + (props.uncited?.length || 0)
  if (flagged > 0) {
    return {
      ok: false,
      label: `${flagged} ${flagged === 1 ? 'check' : 'checks'} to review`,
      title: 'Deterministic code check flagged specifics that did not match the cited passages.',
    }
  }
  return {
    ok: true,
    label: 'Specifics checked',
    title: 'Deterministic code check: cited figures, dates, identifiers, quotes and polarity matched the cited passages.',
  }
})
const id = useId()
const selected = ref(null)
const evidencePanel = ref(null)

// ── Cited figures & diagrams rail ────────────────────────────────────────
const failedFigures = reactive(new Set())
watch(() => props.sources, () => failedFigures.clear())

const citedFigures = computed(() => {
  const seen = new Set()
  const out = []
  for (let i = 0; i < (props.sources || []).length; i += 1) {
    const src = props.sources[i]
    for (const fig of src?.figures || []) {
      const href = figureHref(src, fig)
      if (!href) continue
      const key = `${src.document_id}:${fig.figure_number}:${href}`
      if (seen.has(key) || failedFigures.has(key)) continue
      seen.add(key)
      out.push({
        key,
        href,
        alt: figureAlt(src, fig),
        caption: fig.caption || '',
        sourceNumber: i + 1,
        filename: src.filename || '',
      })
      if (out.length >= 8) return out
    }
  }
  return out
})

// ── Citation hover / focus popover ───────────────────────────────────────
const hoveredIndex = ref(-1)
const popoverPos = ref({ top: 0, left: 0 })
let hoverCloseTimer = null

const hoveredSource = computed(() => {
  if (hoveredIndex.value < 0 || hoveredIndex.value >= props.sources.length) return null
  return props.sources[hoveredIndex.value] || null
})

const hoveredPreviewUrl = computed(() => (hoveredSource.value ? previewHref(hoveredSource.value) : ''))

const hoveredCheck = computed(() => {
  if (props.streaming || hoveredIndex.value < 0) return null
  const num = hoveredIndex.value + 1
  return (props.checks || []).find(c => Array.isArray(c?.sources) && c.sources.includes(num)) || null
})

const hoveredSnippet = computed(() => {
  const raw = String(hoveredSource.value?.text_snippet || '').replace(/\s+/g, ' ').trim()
  if (!raw) return 'No passage preview available.'
  return raw.length > 280 ? `${raw.slice(0, 277)}…` : raw
})

const popoverStyle = computed(() => ({
  top: `${popoverPos.value.top}px`,
  left: `${popoverPos.value.left}px`,
}))

function cancelClosePopover() {
  if (hoverCloseTimer) {
    clearTimeout(hoverCloseTimer)
    hoverCloseTimer = null
  }
}

function closePopover() {
  cancelClosePopover()
  hoveredIndex.value = -1
}

function scheduleClosePopover() {
  cancelClosePopover()
  hoverCloseTimer = setTimeout(() => {
    hoveredIndex.value = -1
  }, 140)
}

function openPopoverForButton(button) {
  const num = Number(button?.dataset?.sourceNumber || button?.dataset?.sourceChip)
  if (!Number.isFinite(num) || num < 1 || num > props.sources.length) return
  cancelClosePopover()
  hoveredIndex.value = num - 1
  const rect = button.getBoundingClientRect?.()
  if (!rect) return
  const POPOVER_W = 320
  const POPOVER_H = 190
  const vw = window.innerWidth || 1024
  const vh = window.innerHeight || 768
  const left = Math.max(12, Math.min(rect.left, vw - POPOVER_W - 12))
  const placeAbove = rect.bottom + POPOVER_H + 12 > vh && rect.top > POPOVER_H + 12
  const top = placeAbove ? Math.max(12, rect.top - POPOVER_H - 8) : Math.min(vh - 48, rect.bottom + 8)
  popoverPos.value = { top: Math.round(top), left: Math.round(left) }
}

function onCitationHover(event) {
  const button = event.target?.closest?.('button[data-source-number], button[data-source-chip]')
  if (button) openPopoverForButton(button)
}

function onCitationFocus(event) {
  const button = event.target?.closest?.('button[data-source-number], button[data-source-chip]')
  if (button) openPopoverForButton(button)
}

function onCitationLeave(event) {
  const button = event.target?.closest?.('button[data-source-number], button[data-source-chip]')
  if (!button) return
  const related = event.relatedTarget
  if (related?.closest?.('[data-testid="citation-popover"]')) return
  scheduleClosePopover()
}

function inspectHovered() {
  const idx = hoveredIndex.value
  if (idx < 0) return
  closePopover()
  openSourceAt(idx + 1)
}

// Markdown and sanitising run over the whole answer, so while text streams
// in they run a few times a second, not once per piece of text (C1).
const RENDER_EVERY_MS = 150
const html = ref('')
let renderTimer = null
const render = () => {
  renderTimer = null
  html.value = renderEvidenceMarkdown(
    props.content,
    props.sources,
    props.streaming ? [] : props.checks,
    props.streaming ? [] : props.uncited,
  )
}
watch(() => [props.content, props.sources, props.streaming, props.checks, props.uncited], () => {
  if (!props.streaming || !html.value) {
    clearTimeout(renderTimer)
    render()
  } else if (!renderTimer) {
    renderTimer = setTimeout(render, RENDER_EVERY_MS)
  }
}, { immediate: true })
onBeforeUnmount(() => {
  clearTimeout(renderTimer)
  cancelClosePopover()
})

// Printed (or saved as a PDF), an answer carries its evidence: the passages
// open for the print and go back to how the reader had them afterwards.
let openBeforePrint = null
const openForPrint = () => {
  if (!evidencePanel.value) return
  openBeforePrint = evidencePanel.value.open
  evidencePanel.value.open = true
}
const restoreAfterPrint = () => {
  if (evidencePanel.value && openBeforePrint !== null) evidencePanel.value.open = openBeforePrint
  openBeforePrint = null
}
window.addEventListener('beforeprint', openForPrint)
window.addEventListener('afterprint', restoreAfterPrint)
onBeforeUnmount(() => {
  window.removeEventListener('beforeprint', openForPrint)
  window.removeEventListener('afterprint', restoreAfterPrint)
})

// A PRA model opens in its viewer, here, at the tree the passage is from.
function openModel(event, source) {
  if (!isPlainClick(event)) return
  event.preventDefault()
  // The store is asked for on click: these lists also render where no app is mounted.
  useUiStore().openPra(praTargetFor(source))
}

const MAX_CHIPS = 8
const unsourced = computed(() => props.answer && !props.streaming && !!props.content &&
  props.sources.length > 0 && !citesASource(props.content))
const closest = computed(() => closestFiles(props.sources))
const visibleSources = computed(() => props.sources.slice(0, MAX_CHIPS))
const chipTitle = (source) => {
  const snippet = String(source.text_snippet || '').replace(/\s+/g, ' ').trim()
  const prefix = (source.superseded_by ? 'Older version. ' : '') +
    (source.instruction_text ? 'Contains instruction-like text (quoted as data). ' : '')
  return snippet ? prefix + (snippet.length > 220 ? snippet.slice(0, 217) + '…' : snippet) : source.filename
}

function openAll() {
  if (!evidencePanel.value) return
  evidencePanel.value.open = true
  evidencePanel.value.scrollIntoView?.({ block: 'nearest' })
}

async function openSourceAt(sourceNumber) {
  if (!Number.isFinite(sourceNumber) || sourceNumber < 1 || sourceNumber > props.sources.length) return
  selected.value = sourceNumber
  emit('inspect-source', {
    index: sourceNumber - 1,
    sourceNumber,
    sources: props.sources,
  })
  if (!evidencePanel.value) return
  evidencePanel.value.open = true
  await nextTick()
  const passage = evidencePanel.value.querySelector(`[id="${id}-source-${selected.value}"]`)
  passage?.focus({ preventScroll: true })
  if (!props.readerMode) passage?.scrollIntoView?.({ block: 'nearest' })
}

async function reviewCitation(event) {
  const button = event.target.closest('button[data-source-number], button[data-source-chip]')
  if (!button) return
  closePopover()
  const num = Number(button.dataset.sourceNumber || button.dataset.sourceChip)
  await openSourceAt(num)
}
</script>

<style scoped>
.chat-markdown { line-height: 1.7; overflow-wrap: anywhere; }
.chat-markdown :deep(p + p),
.chat-markdown :deep(ul),
.chat-markdown :deep(ol) { margin-top: 0.75rem; }
.chat-markdown :deep(ul) { list-style: disc; padding-inline-start: 1.5rem; }
.chat-markdown :deep(ol) { list-style: decimal; padding-inline-start: 1.5rem; }
.chat-markdown :deep(li + li) { margin-top: 0.25rem; }
.chat-markdown :deep(h1),
.chat-markdown :deep(h2),
.chat-markdown :deep(h3) { font-weight: 650; line-height: 1.3; margin-block: 1.25rem 0.5rem; }
.chat-markdown :deep(h1) { font-size: 1.5rem; }
.chat-markdown :deep(h2) { font-size: 1.25rem; }
.chat-markdown :deep(h3) { font-size: 1rem; }
.chat-markdown :deep(pre) { overflow-x: auto; padding: 0.75rem; border-radius: var(--radius-field); }
.chat-markdown :deep(table) { display: block; max-width: 100%; overflow-x: auto; border-collapse: collapse; margin-block: 0.75rem; }
.chat-markdown :deep(th),
.chat-markdown :deep(td) { padding: 0.5rem; border: 1px solid var(--color-base-300); text-align: start; }
.quoted-passage { border-inline-start: 3px solid var(--color-warning); padding-inline-start: 0.75rem; }
</style>
