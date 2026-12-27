<template>
  <aside
    v-if="open && activeSource"
    class="flex flex-col h-full min-h-0 border-l border-base-300 bg-base-100 no-print"
    aria-label="Source reader"
    data-testid="source-reader-pane"
  >
    <!-- Header -->
    <div class="flex items-center justify-between gap-2 px-3 py-2 border-b border-base-300/80 flex-shrink-0">
      <div class="flex items-center gap-1.5 min-w-0">
        <BookOpen :size="14" class="text-primary flex-shrink-0" aria-hidden="true" />
        <h2 class="text-xs font-semibold uppercase tracking-wider text-base-content/70 truncate">Source reader</h2>
        <span class="text-xs text-base-content/50 tabular-nums flex-shrink-0">
          · {{ activeIndex + 1 }} / {{ sources.length }}
        </span>
      </div>
      <div class="flex items-center gap-0.5 flex-shrink-0">
        <button
          type="button"
          class="btn btn-ghost btn-xs btn-square"
          :disabled="activeIndex <= 0"
          title="Previous cited source (Left arrow)"
          aria-label="Previous cited source"
          data-testid="reader-prev"
          @click="$emit('select', activeIndex - 1)"
        >
          <ChevronLeft :size="14" aria-hidden="true" />
        </button>
        <button
          type="button"
          class="btn btn-ghost btn-xs btn-square"
          :disabled="activeIndex >= sources.length - 1"
          title="Next cited source (Right arrow)"
          aria-label="Next cited source"
          data-testid="reader-next"
          @click="$emit('select', activeIndex + 1)"
        >
          <ChevronRight :size="14" aria-hidden="true" />
        </button>
        <button
          type="button"
          class="btn btn-ghost btn-xs btn-square"
          title="Close source reader (Esc)"
          aria-label="Close source reader"
          data-testid="reader-close"
          @click="$emit('close')"
        >
          <X :size="14" aria-hidden="true" />
        </button>
      </div>
    </div>

    <!-- Quick number strip to jump between cited passages -->
    <div
      v-if="sources.length > 1"
      class="flex items-center gap-1 px-3 py-2 border-b border-base-300/60 overflow-x-auto flex-shrink-0"
      role="tablist"
      aria-label="Cited sources"
    >
      <button
        v-for="(src, idx) in sources"
        :key="`${src.document_id}-${src.page_number}-${idx}`"
        type="button"
        role="tab"
        :aria-selected="idx === activeIndex"
        class="btn btn-xs h-6 min-h-0 px-2 font-mono tabular-nums flex-shrink-0"
        :class="idx === activeIndex ? 'btn-primary' : 'btn-ghost border border-base-300 text-base-content/70'"
        :title="`${src.filename}${src.page_number ? ` · ${locationLabel(src.filename, src.page_number)}` : ''}`"
        :data-testid="`reader-tab-${idx + 1}`"
        @click="$emit('select', idx)"
      >
        {{ idx + 1 }}
      </button>
    </div>

    <!-- Body -->
    <div class="flex-1 min-h-0 overflow-y-auto px-4 py-3 space-y-3">
      <div>
        <div class="flex flex-wrap items-baseline gap-x-2 gap-y-1">
          <span class="font-mono text-xs text-primary font-semibold">[Source {{ activeIndex + 1 }}]</span>
          <span class="text-sm font-semibold break-all text-base-content">{{ activeSource.filename }}</span>
        </div>
        <div class="flex flex-wrap items-center gap-1.5 mt-1 text-xs text-base-content/60">
          <span v-if="activeSource.page_number" class="font-mono">
            {{ locationLabel(activeSource.filename, activeSource.page_number) }}
          </span>
          <span
            v-if="showLabel(activeSource.sensitivity)"
            class="badge badge-xs"
            :class="labelBadgeClass(activeSource.sensitivity)"
          >{{ activeSource.sensitivity }}</span>
        </div>
      </div>

      <SupersedeNote :source="activeSource" />
      <InstructionTextNote :source="activeSource" />

      <!-- Page preview thumbnail -->
      <div v-if="previewHref(activeSource)" class="rounded-lg border border-base-300 bg-base-200/40 p-2">
        <PagePreview :source="activeSource" :href="sourceHref(activeSource)" />
      </div>

      <!-- Cited passage -->
      <div class="space-y-1">
        <div class="text-[11px] font-semibold uppercase tracking-wider text-base-content/50">Cited passage</div>
        <p
          class="text-sm leading-relaxed whitespace-pre-wrap break-words text-base-content/90"
          :class="{ 'border-s-2 border-warning ps-3': activeSource.instruction_text }"
        >{{ activeSource.text_snippet || 'No passage preview available.' }}</p>
      </div>

      <!-- Extracted figures from this page -->
      <FigureStrip :source="activeSource" />

      <!-- Actions -->
      <div class="pt-2 border-t border-base-300/60 flex flex-wrap items-center gap-2">
        <a
          v-if="praTargetFor(activeSource)"
          :href="praHref(praTargetFor(activeSource))"
          class="btn btn-xs btn-primary gap-1"
          @click="openModel($event, activeSource)"
        >
          <span>Open the model</span>
        </a>
        <a
          v-else-if="sourceHref(activeSource)"
          :href="sourceHref(activeSource)"
          target="_blank"
          rel="noopener noreferrer"
          class="btn btn-xs btn-outline gap-1"
          :aria-label="`Open ${activeSource.filename}, page or section ${activeSource.page_number || 1}, in a new tab`"
        >
          <span>{{ activeSource.source_format === 'pdf' && activeSource.page_number ? `Open page ${activeSource.page_number}` : 'Open original' }}</span>
          <ExternalLink :size="12" aria-hidden="true" />
        </a>
        <button
          v-if="activeSource.text_snippet"
          type="button"
          class="btn btn-xs btn-ghost border border-base-300 gap-1"
          :title="`Copy passage with ${styleLabel(citationStyle)} citation`"
          aria-label="Copy passage with citation"
          data-testid="reader-copy-quote"
          @click="copyPassageWithCitation"
        >
          <Check v-if="copiedQuote" :size="12" class="text-success" aria-hidden="true" />
          <Quote v-else :size="12" aria-hidden="true" />
          <span>{{ copiedQuote ? 'Copied' : 'Copy quote' }}</span>
        </button>
      </div>
    </div>
  </aside>
</template>

<script setup>
import { computed, onBeforeUnmount, onMounted, ref } from 'vue'
import { BookOpen, Check, ChevronLeft, ChevronRight, ExternalLink, Quote, X } from 'lucide-vue-next'
import { previewHref, sourceHref } from '../utils/answerEvidence'
import { locationLabel } from '../utils/fileTypes'
import { labelBadgeClass, showLabel } from '../utils/governance'
import { isPlainClick, praHref, praTargetFor } from '../utils/praFormat'
import { styleLabel, useCitationStyle } from '../utils/citations.js'
import { researchApi } from '../utils/researchApi.js'
import { copyOrShow } from '../utils/clipboard'
import { useUiStore } from '../stores/uiStore'
import SupersedeNote from './SupersedeNote.vue'
import InstructionTextNote from './InstructionTextNote.vue'
import PagePreview from './PagePreview.vue'
import FigureStrip from './FigureStrip.vue'

const props = defineProps({
  open: { type: Boolean, default: false },
  sources: { type: Array, default: () => [] },
  activeIndex: { type: Number, default: 0 },
  collectionId: { type: String, default: '' },
})

const emit = defineEmits(['close', 'select'])

const citationStyle = useCitationStyle()
const copiedQuote = ref(false)
let copyTimer = null

const activeSource = computed(() => {
  if (!props.sources.length) return null
  const idx = Math.max(0, Math.min(props.activeIndex, props.sources.length - 1))
  return props.sources[idx] || null
})

function openModel(event, source) {
  if (!isPlainClick(event)) return
  event.preventDefault()
  useUiStore().openPra(praTargetFor(source))
}

async function copyPassageWithCitation() {
  const src = activeSource.value
  if (!src?.text_snippet) return
  const snippet = String(src.text_snippet).trim()
  let text = `“${snippet}” (${src.filename}${src.page_number ? `, ${locationLabel(src.filename, src.page_number)}` : ''})`
  if (props.collectionId && src.document_id) {
    try {
      const out = await researchApi.citations(props.collectionId, {
        passages: [{ document_id: src.document_id, page: src.page_number || null }],
        style: citationStyle.value,
      })
      const cite = out?.passages?.[0]
      if (cite?.in_text) {
        text = `“${snippet}” ${cite.in_text}${cite.reference ? `\n\n${cite.reference}` : ''}`
      }
    } catch {
      // Fallback to filename/page citation when no formatted record is available.
    }
  }
  if (!(await copyOrShow(text, 'Quote with citation'))) return
  copiedQuote.value = true
  clearTimeout(copyTimer)
  copyTimer = setTimeout(() => { copiedQuote.value = false }, 1600)
}

function isEditableTarget(el) {
  if (!el) return false
  const tag = (el.tagName || '').toUpperCase()
  return tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' || Boolean(el.isContentEditable)
}

function onKeydown(event) {
  if (!props.open) return
  if (event.key === 'Escape') {
    emit('close')
    return
  }
  if (isEditableTarget(event.target) || event.metaKey || event.ctrlKey || event.altKey) return
  if (event.key === 'ArrowLeft' && props.activeIndex > 0) {
    event.preventDefault()
    emit('select', props.activeIndex - 1)
  } else if (event.key === 'ArrowRight' && props.activeIndex < props.sources.length - 1) {
    event.preventDefault()
    emit('select', props.activeIndex + 1)
  }
}

onMounted(() => window.addEventListener('keydown', onKeydown))
onBeforeUnmount(() => {
  window.removeEventListener('keydown', onKeydown)
  clearTimeout(copyTimer)
})
</script>
