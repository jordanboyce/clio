<template>
  <!-- Right pane: clean Original-Passage Evidence Viewer.
       PDF highlight + verbatim excerpt front and center; hashes/offsets tucked cleanly below. -->
  <section class="h-full min-h-0 flex flex-col border-l border-base-300/60 bg-base-100" data-testid="workbench-evidence-viewer">
    <header v-if="citation" class="shrink-0 px-4 py-3 border-b border-base-300/60 space-y-1">
      <div class="flex items-center justify-between gap-2">
        <h3 class="text-sm font-semibold truncate" :title="citation.filename">
          {{ citation.filename || citation.document_id }}
        </h3>
        <a
          v-if="isPdf && originalPdfHref"
          :href="originalPdfHref"
          target="_blank"
          rel="noopener noreferrer"
          class="text-xs link link-hover text-base-content/60 inline-flex items-center gap-1 shrink-0"
        >
          Open p.{{ citation.page_number }}
          <ExternalLink :size="11" aria-hidden="true" />
        </a>
      </div>

      <div class="flex flex-wrap items-center gap-2 text-xs text-base-content/60">
        <span data-testid="evidence-revision-badge" :class="citation.is_active_revision ? 'text-success' : 'text-warning'">
          {{ citation.revision_label || 'Rev 1' }} · {{ citation.is_active_revision ? 'Active' : 'Superseded' }}
        </span>
        <span v-if="citation.classification_tier && citation.classification_tier !== 'PUBLIC'" class="badge badge-xs badge-outline font-mono" data-testid="evidence-classification-badge">
          {{ citation.classification_tier }}
        </span>
        <span v-if="citation.section_path" class="truncate text-base-content/70" data-testid="evidence-section-path">
          · {{ citation.section_path }}
        </span>
      </div>
    </header>

    <div v-if="!citation" class="flex-1 flex items-center justify-center p-6 text-center text-xs text-base-content/55">
      Select a citation to inspect the original page and excerpt.
    </div>

    <div v-else class="flex-1 min-h-0 overflow-y-auto p-4 space-y-4">
      <!-- PDF Page Canvas with Coordinate Bounding-Box Highlight Overlay -->
      <div
        v-if="isPdf && previewUrl && !previewFailed"
        class="max-h-[26rem] overflow-y-auto rounded-md border border-base-300/80 bg-base-200"
        data-testid="evidence-pdf-canvas"
      >
        <div class="relative w-full">
          <img
            :src="previewUrl"
            :alt="`${citation.filename} page ${citation.page_number}`"
            class="block w-full h-auto select-none"
            @error="previewFailed = true"
          />
          <div
            v-for="(box, idx) in normalizedBoxes"
            :key="idx"
            class="absolute pointer-events-none rounded-sm border-2 border-warning bg-warning/25"
            :style="box.style"
            data-testid="evidence-bbox-highlight"
          />
        </div>
      </div>

      <!-- Verbatim Passage -->
      <blockquote
        class="rounded-md border-l-2 border-primary/70 bg-base-200/40 px-3.5 py-2.5 text-xs leading-relaxed whitespace-pre-wrap break-words"
        data-testid="evidence-excerpt-text"
      >
        {{ citation.excerpt }}
      </blockquote>

      <!-- Progressive Disclosure for Technical Provenance Metadata -->
      <details class="text-xs text-base-content/60 pt-1">
        <summary class="cursor-pointer hover:text-base-content">
          Source fingerprint &amp; span details
        </summary>
        <dl class="mt-2 space-y-1 font-mono text-[11px]">
          <div class="flex justify-between gap-2">
            <dt class="text-base-content/50">Citation</dt>
            <dd data-testid="evidence-citation-id">{{ citation.citation_id }}</dd>
          </div>
          <div v-if="citation.doc_sha256" class="flex justify-between gap-2">
            <dt class="text-base-content/50">SHA-256</dt>
            <dd :title="citation.doc_sha256" data-testid="evidence-doc-hash">{{ citation.doc_sha256.slice(0, 16) }}…</dd>
          </div>
          <div v-if="citation.char_start != null" class="flex justify-between gap-2">
            <dt class="text-base-content/50">Offsets</dt>
            <dd>p.{{ citation.page_number }}, chars {{ citation.char_start }}–{{ citation.char_end }}</dd>
          </div>
          <div v-if="citation.extracted_tags?.length" class="pt-1 flex flex-wrap gap-1">
            <span
              v-for="tag in citation.extracted_tags"
              :key="tag"
              class="badge badge-xs badge-ghost border border-base-300"
            >
              {{ tag }}
            </span>
          </div>
        </dl>
      </details>
    </div>
  </section>
</template>

<script setup>
import { computed, ref, watch } from 'vue'
import { ExternalLink } from 'lucide-vue-next'

const props = defineProps({
  collectionId: { type: String, default: 'default' },
  citation: { type: Object, default: null },
})

const previewFailed = ref(false)
watch(() => props.citation?.citation_id, () => {
  previewFailed.value = false
})

const isPdf = computed(() => {
  const c = props.citation
  if (!c) return false
  return c.source_format === 'pdf' || String(c.filename || '').toLowerCase().endsWith('.pdf')
})

const previewUrl = computed(() => {
  const c = props.citation
  if (!c?.document_id || !c?.page_number) return ''
  return `/documents/${encodeURIComponent(c.document_id)}/preview?collection_id=${encodeURIComponent(props.collectionId)}&page=${encodeURIComponent(c.page_number)}&width=640`
})

const originalPdfHref = computed(() => {
  const c = props.citation
  if (!c?.document_id) return ''
  const pageHash = c.page_number ? `#page=${c.page_number}` : ''
  return `/documents/${encodeURIComponent(c.document_id)}/pdf?collection_id=${encodeURIComponent(props.collectionId)}${pageHash}`
})

const normalizedBoxes = computed(() => {
  const boxes = props.citation?.bbox
  if (!Array.isArray(boxes)) return []
  return boxes
    .filter(b => b && b.page_w > 0 && b.page_h > 0)
    .map(b => {
      const left = Math.max(0, Math.min(100, (b.x0 / b.page_w) * 100))
      const top = Math.max(0, Math.min(100, (b.y0 / b.page_h) * 100))
      const width = Math.max(1, Math.min(100 - left, ((b.x1 - b.x0) / b.page_w) * 100))
      const height = Math.max(1, Math.min(100 - top, ((b.y1 - b.y0) / b.page_h) * 100))
      return {
        style: {
          left: `${left.toFixed(2)}%`,
          top: `${top.toFixed(2)}%`,
          width: `${width.toFixed(2)}%`,
          height: `${height.toFixed(2)}%`,
        },
      }
    })
})
</script>
