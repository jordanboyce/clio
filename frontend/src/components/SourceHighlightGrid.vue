<template>
  <section
    v-if="model.tiles.length > 0"
    class="source-highlight-section no-print"
    :class="{ 'is-compact': compact }"
    aria-label="Matching sources map"
    data-testid="source-highlight-grid"
  >
    <!-- Header row: quiet summary, view filter, folder grouping, scope & handoffs -->
    <div class="flex flex-wrap items-center justify-between gap-2 mb-2">
      <div class="flex flex-wrap items-center gap-2 min-w-0">
        <span class="text-xs font-medium text-base-content/75 tabular-nums" data-testid="source-highlight-summary">
          {{ summaryText }}
        </span>
        <button
          v-if="activeSourceId"
          type="button"
          class="btn btn-ghost btn-xs h-6 min-h-0 px-2 gap-1 text-primary"
          data-testid="clear-source-filter"
          @click="$emit('filter-source', '')"
        >
          <X :size="11" aria-hidden="true" />
          Show all matches
        </button>
      </div>

      <div class="flex flex-wrap items-center gap-1.5">
        <div
          v-if="!collapsed && hasUnmatched"
          class="join"
          role="group"
          aria-label="Source map filter"
        >
          <button
            type="button"
            class="btn btn-xs join-item h-6 min-h-0 px-2 font-normal"
            :class="!matchedOnly ? 'btn-active' : 'btn-ghost text-base-content/65'"
            :aria-pressed="!matchedOnly"
            data-testid="map-mode-all"
            @click="matchedOnly = false"
          >All</button>
          <button
            type="button"
            class="btn btn-xs join-item h-6 min-h-0 px-2 font-normal"
            :class="matchedOnly ? 'btn-active' : 'btn-ghost text-base-content/65'"
            :aria-pressed="matchedOnly"
            data-testid="map-mode-matched"
            @click="matchedOnly = true"
          >Matched</button>
        </div>

        <button
          v-if="!collapsed && hasFolders"
          type="button"
          class="btn btn-ghost btn-xs h-6 min-h-0 px-2 gap-1 font-normal"
          :class="groupByFolder ? 'btn-active text-base-content' : 'text-base-content/65'"
          :aria-pressed="groupByFolder"
          title="Group sources by their folder"
          data-testid="map-group-folder"
          @click="groupByFolder = !groupByFolder"
        >
          <FolderTree :size="12" aria-hidden="true" />
          <span>By folder</span>
        </button>

        <button
          v-if="matchedIds.length > 0"
          type="button"
          class="btn btn-ghost btn-xs h-6 min-h-0 px-2 gap-1 font-normal"
          :class="allMatchedInScope ? 'text-primary' : 'text-base-content/70'"
          :aria-pressed="allMatchedInScope"
          :title="allMatchedInScope ? 'Clear scope back to every source' : 'Limit Ask, Find and reports to the matching sources'"
          data-testid="scope-to-matches"
          @click="$emit('select-matched', allMatchedInScope ? [] : matchedIds)"
        >
          <CheckSquare :size="12" aria-hidden="true" />
          <span>{{ allMatchedInScope ? 'Clear scope' : 'Scope to matches' }}</span>
        </button>

        <button
          type="button"
          class="btn btn-ghost btn-xs h-6 min-h-0 px-2 gap-1 font-normal text-base-content/65"
          :aria-expanded="!collapsed"
          data-testid="toggle-source-map"
          @click="collapsed = !collapsed"
        >
          <ChevronDown
            :size="12"
            class="transition-transform"
            :class="collapsed ? '-rotate-90' : ''"
            aria-hidden="true"
          />
          <span>{{ collapsed ? 'Show map' : 'Hide map' }}</span>
        </button>
      </div>
    </div>

    <!-- Visual canvas with subtle curved connector arcs and miniature page tiles -->
    <div
      v-if="!collapsed"
      ref="canvasRef"
      class="source-map-canvas relative rounded-xl border border-base-300 bg-base-200/45 px-3 sm:px-4 pt-5 pb-3.5 overflow-hidden"
    >
      <!-- Top origin anchor dot (beneath the search bar) -->
      <span
        class="pointer-events-none absolute top-0 left-1/2 -translate-x-1/2 -translate-y-1/2 w-2.5 h-2.5 rounded-full bg-primary/35 ring-4 ring-primary/10"
        aria-hidden="true"
      />

      <!-- Curved SVG connector arcs from search bar center to matched tiles -->
      <svg
        v-if="canvasSize.width > 0 && connectors.length > 0"
        class="pointer-events-none absolute inset-0 w-full h-full"
        :viewBox="`0 0 ${canvasSize.width} ${canvasSize.height}`"
        preserveAspectRatio="none"
        aria-hidden="true"
        data-testid="source-highlight-arcs"
      >
        <path
          v-for="arc in connectors"
          :key="arc.id"
          :d="arc.d"
          fill="none"
          class="connector-arc"
          :class="{
            'is-focused': arc.id === focusedTileId,
          }"
        />
      </svg>

      <!-- Grouped-by-folder view -->
      <div v-if="groupByFolder && hasFolders" class="relative z-10 space-y-3" data-testid="source-folder-groups">
        <div v-for="group in folderGroups" :key="group.folder" class="space-y-1.5">
          <div class="flex items-center justify-between gap-2 text-[11px] text-base-content/65">
            <span class="font-medium truncate">{{ group.folder }}</span>
            <span class="tabular-nums shrink-0">
              {{ group.matchedCount }}/{{ group.tiles.length }} matched
            </span>
          </div>
          <div
            class="grid grid-cols-2 sm:grid-cols-3 md:grid-cols-4 xl:grid-cols-6 gap-2.5"
            role="list"
            :aria-label="`Sources in ${group.folder}`"
          >
            <div
              v-for="tile in group.tiles"
              :key="tile.id"
              :ref="(el) => setTileRef(tile.id, el)"
              role="listitem"
              class="source-tile-wrap relative group"
            >
              <input
                type="checkbox"
                class="checkbox checkbox-xs tile-select-check"
                :class="{ 'is-visible': selectedSet.has(tile.id) }"
                :checked="selectedSet.has(tile.id)"
                :aria-label="`Select ${tile.displayName}`"
                @click.stop
                @change="$emit('toggle-select', tile.id)"
              />
              <button
                type="button"
                class="source-tile w-full text-left rounded-lg border p-2.5 transition-all flex flex-col items-center gap-2"
                :class="{
                  'is-matched': tile.matched,
                  'is-unmatched': !tile.matched,
                  'is-active': tile.id === activeSourceId,
                  'is-selected': selectedSet.has(tile.id),
                }"
                :aria-pressed="tile.matched ? tile.id === activeSourceId : selectedSet.has(tile.id)"
                :aria-label="tileAriaLabel(tile)"
                :title="tileTooltip(tile)"
                :data-testid="tile.matched ? 'source-tile-matched' : 'source-tile-unmatched'"
                :data-source-id="tile.id"
                :data-matched="tile.matched ? 'true' : 'false'"
                @click="onTileClick(tile)"
                @mouseenter="hoveredId = tile.id"
                @mouseleave="hoveredId === tile.id && (hoveredId = '')"
                @focus="hoveredId = tile.id"
                @blur="hoveredId === tile.id && (hoveredId = '')"
              >
                <span
                  v-if="tile.matched"
                  class="tile-hit-badge tabular-nums"
                  :class="tile.id === activeSourceId ? 'is-active' : ''"
                  :title="countOf(tile.hitCount, 'matching passage')"
                >{{ tile.hitCount }}</span>
                <span class="mini-page" :class="{ 'is-matched': tile.matched }" aria-hidden="true">
                  <span class="mini-line mini-line-title"></span>
                  <span class="mini-line mini-line-full"></span>
                  <span class="mini-line mini-line-med"></span>
                  <span class="mini-line mini-line-short"></span>
                </span>
                <span class="w-full min-w-0 text-center">
                  <span class="block text-[11px] leading-snug line-clamp-2 break-words" :class="tile.matched ? 'font-semibold text-base-content' : 'font-normal text-base-content/70'">
                    {{ tile.shortName }}
                  </span>
                  <span class="mt-0.5 flex items-center justify-center gap-1 text-[10px] text-base-content/55 tabular-nums">
                    <span v-if="tile.extLabel" class="uppercase">{{ tile.extLabel }}</span>
                    <span v-if="tile.matched && pageHint(tile)" aria-hidden="true">·</span>
                    <span v-if="tile.matched && pageHint(tile)">{{ pageHint(tile) }}</span>
                    <span v-if="tile.superseded" class="text-warning">· replaced</span>
                  </span>
                </span>
              </button>
            </div>
          </div>
        </div>
      </div>

      <!-- Flat responsive grid of miniature source-page tiles -->
      <div
        v-else
        class="relative z-10 grid grid-cols-2 sm:grid-cols-3 md:grid-cols-4 xl:grid-cols-6 gap-2.5"
        role="list"
        aria-label="Collection sources"
      >
        <div
          v-for="tile in model.tiles"
          :key="tile.id"
          :ref="(el) => setTileRef(tile.id, el)"
          role="listitem"
          class="source-tile-wrap relative group"
        >
          <!-- Corner selection checkbox (hover or active selection) -->
          <input
            type="checkbox"
            class="checkbox checkbox-xs tile-select-check"
            :class="{ 'is-visible': selectedSet.has(tile.id) }"
            :checked="selectedSet.has(tile.id)"
            :aria-label="`Select ${tile.displayName}`"
            @click.stop
            @change="$emit('toggle-select', tile.id)"
          />

          <button
            type="button"
            class="source-tile w-full text-left rounded-lg border p-2.5 transition-all flex flex-col items-center gap-2"
            :class="{
              'is-matched': tile.matched,
              'is-unmatched': !tile.matched,
              'is-active': tile.id === activeSourceId,
              'is-selected': selectedSet.has(tile.id),
            }"
            :aria-pressed="tile.matched ? tile.id === activeSourceId : selectedSet.has(tile.id)"
            :aria-label="tileAriaLabel(tile)"
            :title="tileTooltip(tile)"
            :data-testid="tile.matched ? 'source-tile-matched' : 'source-tile-unmatched'"
            :data-source-id="tile.id"
            :data-matched="tile.matched ? 'true' : 'false'"
            @click="onTileClick(tile)"
            @mouseenter="hoveredId = tile.id"
            @mouseleave="hoveredId === tile.id && (hoveredId = '')"
            @focus="hoveredId = tile.id"
            @blur="hoveredId === tile.id && (hoveredId = '')"
          >
            <!-- Hit count badge on matched sources -->
            <span
              v-if="tile.matched"
              class="tile-hit-badge tabular-nums"
              :class="tile.id === activeSourceId ? 'is-active' : ''"
              :title="countOf(tile.hitCount, 'matching passage')"
            >{{ tile.hitCount }}</span>

            <!-- Miniature page illustration (inspired by NIVA / Neutron source view) -->
            <span class="mini-page" :class="{ 'is-matched': tile.matched }" aria-hidden="true">
              <span class="mini-line mini-line-title"></span>
              <span class="mini-line mini-line-full"></span>
              <span class="mini-line mini-line-med"></span>
              <span class="mini-line mini-line-short"></span>
            </span>

            <!-- Source title & compact metadata -->
            <span class="w-full min-w-0 text-center">
              <span class="block text-[11px] leading-snug line-clamp-2 break-words" :class="tile.matched ? 'font-semibold text-base-content' : 'font-normal text-base-content/70'">
                {{ tile.shortName }}
              </span>
              <span class="mt-0.5 flex items-center justify-center gap-1 text-[10px] text-base-content/55 tabular-nums">
                <span v-if="tile.extLabel" class="uppercase">{{ tile.extLabel }}</span>
                <span v-if="tile.matched && pageHint(tile)" aria-hidden="true">·</span>
                <span v-if="tile.matched && pageHint(tile)">{{ pageHint(tile) }}</span>
                <span v-if="tile.superseded" class="text-warning">· replaced</span>
              </span>
            </span>
          </button>
        </div>
      </div>

      <!-- Hover / active passage peek strip (instant verification without clicking) -->
      <div
        v-if="peekTile && peekTile.topSnippet"
        class="relative z-10 mt-3 rounded-lg border border-primary/25 bg-base-100/95 px-3 py-2 text-xs shadow-xs"
        data-testid="tile-passage-peek"
      >
        <div class="flex flex-wrap items-center gap-x-2 gap-y-0.5 mb-1">
          <span class="font-semibold text-base-content truncate max-w-[18rem]">{{ peekTile.displayName }}</span>
          <span v-if="peekTile.folder" class="text-[11px] text-base-content/55">{{ peekTile.folder }}</span>
          <span v-if="pageHint(peekTile)" class="text-[11px] text-primary tabular-nums">{{ pageHint(peekTile) }}</span>
          <span v-if="peekTile.superseded" class="badge badge-warning badge-xs">Replaced version</span>
        </div>
        <p class="text-base-content/80 leading-relaxed line-clamp-2">“{{ peekTile.topSnippet }}”</p>
      </div>

      <!-- Workbench handoff footer: chat directly with matches, compare, view on graph, or export -->
      <div
        v-if="matchedIds.length > 0"
        class="relative z-10 mt-3 pt-2.5 border-t border-base-300/60 flex flex-wrap items-center justify-between gap-2"
        data-testid="find-workbench-handoffs"
      >
        <p v-if="!matchedOnly && model.overflowCount > 0" class="text-[11px] text-base-content/55 tabular-nums">
          +{{ model.overflowCount.toLocaleString() }} more {{ model.overflowCount === 1 ? 'source' : 'sources' }} in this collection
        </p>
        <span v-else class="text-[11px] text-base-content/55">
          Act on {{ countOf(matchedIds.length, 'matching source') }}
        </span>
        <div class="flex flex-wrap items-center gap-1.5">
          <button
            type="button"
            class="btn btn-xs btn-primary btn-soft gap-1 font-normal"
            data-testid="ask-matches"
            @click="$emit('ask-matches', matchedIds)"
          >
            <MessageSquare :size="12" aria-hidden="true" />
            <span>Ask about matches</span>
          </button>
          <button
            v-if="matchedIds.length >= 2"
            type="button"
            class="btn btn-xs btn-ghost border border-base-300 bg-base-100/80 gap-1 font-normal"
            data-testid="compare-matches"
            @click="$emit('compare-matches', matchedIds)"
          >
            <Columns2 :size="12" aria-hidden="true" />
            <span>Compare</span>
          </button>
          <button
            type="button"
            class="btn btn-xs btn-ghost border border-base-300 bg-base-100/80 gap-1 font-normal"
            data-testid="open-graph-from-find"
            @click="$emit('open-graph')"
          >
            <Network :size="12" aria-hidden="true" />
            <span>See on graph</span>
          </button>
          <button
            type="button"
            class="btn btn-xs btn-ghost border border-base-300 bg-base-100/80 gap-1 font-normal"
            data-testid="export-matches"
            @click="$emit('export-matches', matchedIds)"
          >
            <Download :size="12" aria-hidden="true" />
            <span>Export</span>
          </button>
        </div>
      </div>
    </div>
  </section>
</template>

<script setup>
import { computed, nextTick, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import { CheckSquare, ChevronDown, Columns2, Download, FolderTree, MessageSquare, Network, X } from 'lucide-vue-next'
import { countOf } from '../utils/format'
import {
  buildHighlightTiles,
  computeConnectorPaths,
  formatTilePages,
  groupTilesByFolder,
} from '../utils/sourceHighlight'

const COLLAPSE_KEY = 'clio_find_source_map_collapsed'

const props = defineProps({
  collectionSources: { type: Array, default: () => [] },
  totalSources: { type: Number, default: 0 },
  results: { type: Array, default: () => [] },
  activeSourceId: { type: String, default: '' },
  selectedIds: { type: Array, default: () => [] },
  maxTiles: { type: Number, default: 24 },
  compact: { type: Boolean, default: false },
})

const emit = defineEmits([
  'filter-source',
  'toggle-select',
  'select-matched',
  'ask-matches',
  'compare-matches',
  'open-graph',
  'export-matches',
])

const matchedOnly = ref(false)
const groupByFolder = ref(false)
const hoveredId = ref('')
const collapsed = ref(loadCollapsed())

function loadCollapsed() {
  try {
    return localStorage.getItem(COLLAPSE_KEY) === '1'
  } catch {
    return false
  }
}

watch(collapsed, (val) => {
  try {
    localStorage.setItem(COLLAPSE_KEY, val ? '1' : '0')
  } catch { /* storage unavailable */ }
  if (!val) nextTick(measureConnectors)
})

const model = computed(() =>
  buildHighlightTiles(props.collectionSources, props.results, {
    maxTiles: props.maxTiles,
    matchedOnly: matchedOnly.value,
    totalDocuments: props.totalSources,
  }),
)

const fullModel = computed(() =>
  matchedOnly.value
    ? buildHighlightTiles(props.collectionSources, props.results, {
      maxTiles: props.maxTiles,
      matchedOnly: false,
      totalDocuments: props.totalSources,
    })
    : model.value,
)

const folderGroups = computed(() => groupTilesByFolder(model.value.tiles))
const hasFolders = computed(() => {
  const names = new Set(fullModel.value.tiles.map(t => t.folder).filter(Boolean))
  return names.size >= 2
})

const hasUnmatched = computed(() => fullModel.value.tiles.some(t => !t.matched))

const matchedIds = computed(() =>
  fullModel.value.tiles.filter(t => t.matched).map(t => t.id),
)

const selectedSet = computed(() => new Set(props.selectedIds))

const allMatchedInScope = computed(() =>
  matchedIds.value.length > 0
  && selectedSet.value.size === matchedIds.value.length
  && matchedIds.value.every(id => selectedSet.value.has(id)),
)

const summaryText = computed(() => {
  const m = model.value.matchedCount
  const total = model.value.totalCount
  if (total > m) return `${m.toLocaleString()} of ${total.toLocaleString()} sources matched`
  return `${countOf(m, 'matching source')}`
})

const focusedTileId = computed(() => hoveredId.value || props.activeSourceId)

const peekTile = computed(() => {
  const targetId = hoveredId.value || props.activeSourceId
  if (!targetId) return null
  const found = model.value.tiles.find(t => t.id === targetId)
  return found?.matched ? found : null
})

function pageHint(tile) {
  return formatTilePages(tile.pages, tile.extLabel)
}

function tileAriaLabel(tile) {
  if (tile.matched) {
    const filterNote = tile.id === props.activeSourceId ? ' (showing only this source; click to show all)' : ' (click to filter passages)'
    return `${tile.displayName}: ${countOf(tile.hitCount, 'matching passage')}${filterNote}`
  }
  return `${tile.displayName}: no matching passages in this search`
}

function tileTooltip(tile) {
  if (tile.matched) {
    return `${tile.displayName} — ${countOf(tile.hitCount, 'matching passage')}. Click to filter passages below.`
  }
  return `${tile.displayName} — no passages matched this search. Click to toggle selection.`
}

function onTileClick(tile) {
  if (tile.matched) {
    emit('filter-source', tile.id === props.activeSourceId ? '' : tile.id)
  } else {
    emit('toggle-select', tile.id)
  }
}

// ── Dynamic SVG connector paths ──────────────────────────────────────────────
const canvasRef = ref(null)
const tileEls = new Map()
const canvasSize = ref({ width: 0, height: 0 })
const connectors = ref([])
let resizeObserver = null

function setTileRef(id, el) {
  if (el) tileEls.set(id, el)
  else tileEls.delete(id)
}

function measureConnectors() {
  const canvas = canvasRef.value
  if (!canvas || collapsed.value) {
    connectors.value = []
    return
  }
  const box = canvas.getBoundingClientRect()
  if (!box.width || !box.height) {
    canvasSize.value = { width: 0, height: 0 }
    connectors.value = []
    return
  }
  canvasSize.value = { width: box.width, height: box.height }
  const origin = { x: box.width / 2, y: 0 }
  const targets = []
  for (const tile of model.value.tiles) {
    if (!tile.matched) continue
    const el = tileEls.get(tile.id)
    if (!el) continue
    const r = el.getBoundingClientRect()
    targets.push({
      id: tile.id,
      x: (r.left - box.left) + r.width / 2,
      y: Math.max(4, r.top - box.top),
    })
  }
  connectors.value = computeConnectorPaths(origin, targets)
}

watch(
  () => [model.value.tiles, matchedOnly.value, groupByFolder.value, collapsed.value],
  () => nextTick(measureConnectors),
  { flush: 'post' },
)

onMounted(() => {
  nextTick(measureConnectors)
  if (typeof ResizeObserver !== 'undefined') {
    resizeObserver = new ResizeObserver(() => measureConnectors())
    if (canvasRef.value) resizeObserver.observe(canvasRef.value)
  }
})

watch(canvasRef, (el, prev) => {
  if (!resizeObserver) return
  if (prev) resizeObserver.unobserve(prev)
  if (el) {
    resizeObserver.observe(el)
    nextTick(measureConnectors)
  }
})

onBeforeUnmount(() => {
  resizeObserver?.disconnect()
  resizeObserver = null
  tileEls.clear()
})
</script>

<style scoped>
.source-tile {
  position: relative;
  cursor: pointer;
  background-color: var(--color-base-100);
  border-color: color-mix(in oklch, var(--color-base-content) 12%, transparent);
}

.source-tile.is-unmatched {
  opacity: 0.58;
  background-color: color-mix(in oklch, var(--color-base-100) 82%, transparent);
}

.source-tile.is-unmatched:hover,
.source-tile.is-unmatched:focus-visible {
  opacity: 0.88;
  border-color: color-mix(in oklch, var(--color-base-content) 28%, transparent);
}

.source-tile.is-matched {
  opacity: 1;
  border-color: color-mix(in oklch, var(--color-primary) 78%, transparent);
  box-shadow: 0 2px 10px -4px color-mix(in oklch, var(--color-primary) 30%, transparent);
}

.source-tile.is-matched:hover,
.source-tile.is-matched:focus-visible {
  border-color: var(--color-primary);
  background-color: color-mix(in oklch, var(--color-primary) 5%, var(--color-base-100));
  transform: translateY(-1px);
}

.source-tile.is-active {
  border-color: var(--color-primary);
  box-shadow: 0 0 0 2px color-mix(in oklch, var(--color-primary) 30%, transparent),
    0 4px 14px -4px color-mix(in oklch, var(--color-primary) 35%, transparent);
  background-color: color-mix(in oklch, var(--color-primary) 7%, var(--color-base-100));
}

.source-tile.is-selected:not(.is-matched) {
  opacity: 0.92;
  border-color: color-mix(in oklch, var(--color-base-content) 38%, transparent);
}

/* Miniature sheet-of-paper folio icon with subtle dog-ear corner */
.mini-page {
  position: relative;
  width: 2.15rem;
  height: 2.65rem;
  border-radius: 0.25rem 0.45rem 0.25rem 0.25rem;
  padding: 0.38rem 0.32rem 0.3rem;
  display: flex;
  flex-direction: column;
  gap: 0.22rem;
  border: 1px solid color-mix(in oklch, var(--color-base-content) 16%, transparent);
  background-color: var(--color-base-100);
  transition: border-color 150ms ease, box-shadow 150ms ease;
  overflow: hidden;
}

.mini-page::after {
  content: '';
  position: absolute;
  top: 0;
  right: 0;
  width: 0.48rem;
  height: 0.48rem;
  background: linear-gradient(
    225deg,
    color-mix(in oklch, var(--color-base-200) 90%, transparent) 48%,
    color-mix(in oklch, var(--color-base-content) 16%, transparent) 50%,
    color-mix(in oklch, var(--color-base-100) 95%, transparent) 54%
  );
}

.mini-page.is-matched {
  border-color: var(--color-primary);
  border-width: 1.5px;
  box-shadow: 0 2px 6px -2px color-mix(in oklch, var(--color-primary) 26%, transparent);
}

.mini-page.is-matched::after {
  background: linear-gradient(
    225deg,
    color-mix(in oklch, var(--color-base-200) 85%, transparent) 46%,
    color-mix(in oklch, var(--color-secondary) 55%, transparent) 50%,
    color-mix(in oklch, var(--color-secondary) 22%, var(--color-base-100)) 54%
  );
}

.mini-line {
  display: block;
  height: 2px;
  border-radius: 999px;
  background-color: color-mix(in oklch, var(--color-base-content) 16%, transparent);
}

.mini-line-title {
  width: 66%;
  height: 2.5px;
  margin-bottom: 1px;
  background-color: color-mix(in oklch, var(--color-base-content) 30%, transparent);
}

.mini-page.is-matched .mini-line-title {
  background-color: var(--color-primary);
}

.mini-page.is-matched .mini-line:not(.mini-line-title) {
  background-color: color-mix(in oklch, var(--color-primary) 30%, transparent);
}

.mini-line-full { width: 100%; }
.mini-line-med { width: 82%; }
.mini-line-short { width: 58%; }

/* Hit count folio stamp */
.tile-hit-badge {
  position: absolute;
  top: 0.35rem;
  right: 0.35rem;
  min-width: 1.2rem;
  height: 1.15rem;
  padding-inline: 0.32rem;
  border-radius: 999px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  font-family: var(--font-mono);
  font-size: 10px;
  font-weight: 600;
  line-height: 1;
  border: 1px solid color-mix(in oklch, var(--color-primary) 28%, transparent);
  background-color: color-mix(in oklch, var(--color-primary) 12%, var(--color-base-100));
  color: var(--color-primary);
}

.tile-hit-badge.is-active {
  background-color: var(--color-primary);
  color: var(--color-primary-content);
}

/* Selection checkbox stays quiet until hover or selection */
.tile-select-check {
  position: absolute;
  top: 0.4rem;
  left: 0.4rem;
  z-index: 20;
  width: 0.85rem;
  height: 0.85rem;
  opacity: 0;
  transition: opacity 120ms ease;
}

.source-tile-wrap:hover .tile-select-check,
.tile-select-check.is-visible,
.tile-select-check:focus-visible {
  opacity: 1;
}

/* Subtle curved connector arcs from search bar to matched sources */
.connector-arc {
  stroke: color-mix(in oklch, var(--color-primary) 26%, transparent);
  stroke-width: 1.25;
  stroke-dasharray: 3 4;
  transition: stroke 150ms ease, stroke-width 150ms ease;
}

.connector-arc.is-focused {
  stroke: color-mix(in oklch, var(--color-primary) 72%, transparent);
  stroke-width: 1.75;
  stroke-dasharray: none;
}

@media (pointer: coarse) {
  .tile-select-check { opacity: 0.85; }
}

.source-highlight-section.is-compact .source-map-canvas {
  padding-top: 0.9rem;
  padding-bottom: 0.7rem;
}

.source-highlight-section.is-compact .source-tile {
  padding: 0.45rem 0.5rem;
  gap: 0.35rem;
}

.source-highlight-section.is-compact .mini-page {
  width: 1.55rem;
  height: 1.9rem;
  padding: 0.28rem 0.22rem 0.22rem;
  gap: 0.16rem;
}

.source-highlight-section.is-compact .mini-page::after {
  width: 0.35rem;
  height: 0.35rem;
}

.source-highlight-section.is-compact .tile-hit-badge {
  top: 0.25rem;
  right: 0.25rem;
  min-width: 1.05rem;
  height: 1rem;
  font-size: 9px;
}
</style>
