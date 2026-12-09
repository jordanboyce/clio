<template>
  <div class="search-view flex flex-col h-full min-h-0 min-w-0">

    <PageHeader title="Find" :subtitle="collectionStore.currentCollection?.name || 'Current collection'" class="flex-shrink-0">
      <template #actions>
        <button v-if="searchStore.searched" class="btn btn-ghost btn-sm" :disabled="loading" @click="startNewSearch"><Plus :size="16" aria-hidden="true" />Start over</button>
        <button v-if="cacheStats.count > 0" class="btn btn-ghost btn-sm" :disabled="loading" @click="historyModal.open()"><History :size="16" aria-hidden="true" />History</button>
      </template>
    </PageHeader>

    <SearchSettings
      v-model:open="searchSettingsOpen"
      :configured-providers="configuredProviderIds"
      :provider-id="selectedProviders[0] || ''"
      v-model:search-mode="searchMode"
      v-model:semantic-weight="semanticWeight"
      v-model:rerank="localRerank"
      v-model:synthesize="localSynthesize"
      @switch-tab="$emit('switch-tab', $event)"
    />

    <div class="flex-shrink-0">
      <div class="clio-composer relative rounded-xl">
        <SlashCommandPicker ref="slashPickerRef" :show="slashPickerOpen" :model-value="searchStore.query" @select="onSlashSelect" @close="slashPickerOpen = false" />
        <div class="flex items-center gap-2 p-2">
          <label for="search-query" class="sr-only">Find passages in your sources</label>
          <input id="search-query" ref="searchInputRef" v-model="searchStore.query" type="text"
            class="min-w-0 flex-1 bg-transparent border-none outline-none text-base px-2 min-h-11 placeholder:text-base-content/55"
            placeholder="Ask a question or find a passage…" :disabled="loading"
            @input="onInputChange" @focus="warmModel" @keydown="onKeydown" @blur="onInputBlur" />
          <button v-if="!loading" class="btn btn-primary min-h-11 px-4" :disabled="searchButtonDisabled" @click="search"><SearchIcon :size="17" /><span>Search</span></button>
          <button v-else class="btn btn-outline min-h-11" @click="cancelSearch"><X :size="17" />Cancel</button>
        </div>
      </div>
      <div class="search-toolbar flex flex-wrap items-center gap-x-2 gap-y-2 mt-3">
        <label class="option-chip" :class="{ 'is-on': localSynthesize && aiActive, 'is-unavailable': !configuredProviderIds.length }"
          :title="configuredProviderIds.length ? 'Summarize the matching passages with source references' : aiText('Connect an AI provider in Settings to enable answers')">
          <input v-model="localSynthesize" type="checkbox" class="toggle toggle-sm toggle-primary" :disabled="loading || !configuredProviderIds.length" />
          <span>{{ aiText('AI answer') }}</span>
        </label>
        <label class="option-chip">
          <span>Results</span>
          <select v-model.number="searchStore.topK" class="select select-sm min-h-9 h-9 w-auto pr-8 bg-base-100 border-none focus:outline-none" aria-label="Maximum results" :disabled="loading">
            <option v-for="n in resultLimits" :key="n" :value="n">{{ n }}</option>
          </select>
        </label>

        <button type="button" class="btn btn-ghost btn-sm min-h-11 gap-1.5 ml-auto" :disabled="loading" @click="searchSettingsOpen = true" :aria-expanded="searchSettingsOpen">
          <SlidersHorizontal :size="16" aria-hidden="true" />
          <span>{{ providerSummary }}</span>
        </button>
        <button type="button" class="btn btn-ghost btn-sm min-h-11 gap-1.5" :disabled="loading" @click="toggleSlashPicker" :aria-expanded="slashPickerOpen" title="Slash commands, such as /tools and /stats"><span class="font-mono" aria-hidden="true">/</span><span>Commands</span></button>
      </div>
      <p v-if="searchDisabled" class="text-sm text-base-content/75 mt-2">No searchable passages yet. Add sources to this collection to get started.</p>
      <p v-else-if="statsStore.failed && !statsStore.loaded" class="text-sm text-base-content/75 mt-2" role="status" data-testid="counts-failed">
        This collection's size could not be read just now. You can still search.
        <button type="button" class="link" @click="statsStore.fetchStats()">Try again</button>
      </p>
    </div>

    <!-- Loading indicator -->
    <div v-if="loading" role="status" aria-live="polite" class="flex-shrink-0 mt-3 rounded-xl border border-primary/30 bg-primary/5 p-3">
      <div class="flex items-center gap-2">
        <span class="loading loading-spinner loading-sm text-primary" aria-hidden="true"></span>
        <span class="text-sm font-semibold">{{ loadingHeadline }}</span>
      </div>
      <p class="text-xs text-base-content/70 mt-1">{{ loadingPhaseMessage }}</p>
      <div class="mt-2 flex flex-wrap gap-2">
        <span class="badge badge-sm badge-outline">{{ searchModeLabel }}</span>
        <span class="badge badge-sm badge-outline">Top {{ searchStore.topK }}</span>
        <span v-if="aiActive" class="badge badge-sm badge-outline badge-primary">
          {{ aiText('AI answer') }}
        </span>
      </div>
      <progress class="progress progress-primary w-full mt-2" aria-label="Searching"></progress>
    </div>

    <!-- Error Alert -->
    <div v-if="error" role="alert" class="flex-shrink-0 mt-3 alert alert-error">
      <svg xmlns="http://www.w3.org/2000/svg" class="stroke-current shrink-0 h-6 w-6" fill="none" viewBox="0 0 24 24">
        <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2"
          d="M10 14l2-2m0 0l2-2m-2 2l-2-2m2 2l2 2m7-2a9 9 0 11-18 0 9 9 0 0118 0z" />
      </svg>
      <span>{{ error }}</span>
    </div>

    <p v-if="notice" role="status" class="text-sm text-base-content/75 mt-3">{{ notice }}</p>
    <div v-if="providerWarnings" role="status" class="flex flex-wrap items-center gap-2 text-sm text-base-content/85 mt-3 rounded-lg border border-warning/35 bg-warning/8 px-3 py-2" data-testid="find-provider-warning">
      <span class="flex-1 min-w-0">{{ providerWarnings }}</span>
      <button type="button" class="btn btn-xs btn-ghost text-primary" @click="ui.openSettings('providers')">Provider settings</button>
    </div>

    <!-- Results area (scrollable) -->
    <div class="flex-1 overflow-y-auto min-h-0 space-y-5 mt-4 pr-1 scroll-quiet" :aria-busy="loading">

    <!-- Empty state (no search run yet) -->
    <div
      v-if="showEmptyState"
      class="flex flex-col items-center justify-center min-h-full text-center gap-5 py-8 px-4"
    >
      <div class="flex flex-col items-center gap-2.5">
        <div class="clio-medallion" aria-hidden="true">
          <span class="brand-art brand-art-mark h-7 w-7"></span>
        </div>
        <h3 class="clio-display text-[24px] leading-snug font-medium">Find the passage you need</h3>
        <p class="text-sm text-base-content/70 max-w-md leading-relaxed">Search by idea, phrase, or question. Open a matching source to read it in context.</p>
      </div>
      <!-- An empty collection has nothing to find: offer the one step that
           changes that, not example searches that would come back empty. -->
      <button
        v-if="searchDisabled"
        class="btn btn-primary btn-sm gap-1.5"
        data-testid="find-add-sources"
        @click="$emit('add-sources')"
      >
        <Plus :size="14" aria-hidden="true" />
        Add sources
      </button>
      <div v-else class="flex flex-col gap-1.5 w-full max-w-md">
        <button
          v-for="suggestion in searchSuggestions"
          :key="suggestion"
          class="btn btn-ghost min-h-11 h-auto py-3 justify-start text-left font-normal text-base-content border border-base-300"
          @click="useSearchSuggestion(suggestion)"
        >
          <SearchIcon :size="13" class="text-base-content/50 flex-shrink-0" aria-hidden="true" />
          <span class="whitespace-normal">{{ suggestion }}</span>
        </button>
      </div>
    </div>

    <!-- Cached-result notice (served instantly from the local search cache) -->
    <div v-if="servedFromCache && !loading" class="flex items-center gap-1.5 text-sm text-base-content/75">
      <span>Saved result &middot; {{ formatTimeAgo(servedFromCache.timestamp) }}</span>
      <span aria-hidden="true">&middot;</span>
      <button class="link link-primary min-h-11" @click="refreshSearch">Refresh</button>
    </div>

    <!-- Primary focal point: AI answer with inline cited sources -->
    <section v-if="synthesizedAnswers.length" aria-label="Synthesized answers" class="space-y-4" data-testid="find-ai-answer-section">
      <article v-for="(aiResponse, index) in synthesizedAnswers" :key="index" class="clio-answer-card rounded-xl border border-primary/30 bg-base-100 shadow-sm p-4 sm:p-6 min-w-0">
        <header class="flex flex-wrap items-center justify-between gap-3 mb-4 pb-3 border-b border-base-300/70">
          <div class="min-w-0">
            <div class="flex items-center gap-2">
              <Sparkles :size="16" class="text-primary shrink-0" aria-hidden="true" />
              <h3 class="clio-display text-xl font-semibold leading-tight">Answer</h3>
            </div>
            <p class="text-xs text-base-content/70 mt-1">
              {{ getProviderDisplayNameLocal(aiResponse.provider) }} · Based on {{ countOf(sourceCount, 'matching source') }}
            </p>
          </div>
          <div class="flex items-center gap-1.5 shrink-0">
            <button
              v-if="matchedSourceIds.length"
              type="button"
              class="btn btn-ghost btn-sm min-h-10 gap-1.5"
              data-testid="answer-continue-in-ask"
              @click="askAboutMatches(matchedSourceIds)"
            >
              <MessageSquare :size="14" aria-hidden="true" />
              <span>Continue in Ask</span>
            </button>
            <button class="btn btn-ghost btn-sm min-h-10" @click="copyAnswer(aiResponse, index)"><Copy :size="15" />{{ copiedAnswer === index ? 'Copied' : 'Copy answer' }}</button>
          </div>
        </header>
        <AnswerEvidence :content="aiResponse.synthesis" :sources="aiResponse.results || searchStore.results" />
      </article>
    </section>

    <!-- In-place AI answer skeleton while passages are already visible -->
    <section
      v-else-if="loading && passagesFirst && localSynthesize && selectedProviders.length"
      aria-label="Preparing answer"
      class="rounded-xl border border-primary/25 bg-primary/5 p-4 sm:p-5 space-y-2.5"
      data-testid="find-ai-answer-pending"
    >
      <div class="flex items-center gap-2 text-sm font-medium">
        <span class="loading loading-spinner loading-xs text-primary" aria-hidden="true"></span>
        <span>{{ aiText('Writing answer with citations') }}</span>
        <span class="text-xs font-normal text-base-content/60">· {{ countOf(sourceCount, 'matching source') }}</span>
      </div>
      <div class="space-y-1.5" aria-hidden="true">
        <div class="skeleton h-3 w-11/12 rounded"></div>
        <div class="skeleton h-3 w-4/5 rounded"></div>
        <div class="skeleton h-3 w-3/5 rounded"></div>
      </div>
    </section>

    <!-- Quiet inline prompt when results are shown without an AI answer -->
    <div
      v-else-if="searchStore.results.length && !loading && !providerWarnings && !configuredProviderIds.length"
      class="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-base-300 bg-base-200/45 px-3.5 py-2 text-xs text-base-content/75"
      data-testid="find-connect-ai-hint"
    >
      <span>{{ aiText('Connect an AI model to synthesize a cited answer above these passages.') }}</span>
      <button type="button" class="btn btn-xs btn-primary btn-soft gap-1" @click="ui.openSettings('providers')">
        <Sparkles :size="12" aria-hidden="true" />
        <span>Connect a model</span>
      </button>
    </div>
    <div
      v-else-if="searchStore.results.length && !loading && !providerWarnings && !localSynthesize && selectedProviders.length"
      class="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-base-300 bg-base-200/45 px-3.5 py-2 text-xs text-base-content/75"
      data-testid="find-generate-answer-hint"
    >
      <span>{{ aiText('AI answer is turned off for this search.') }}</span>
      <button type="button" class="btn btn-xs btn-primary btn-soft gap-1" @click="enableAndGenerateAnswer">
        <Sparkles :size="12" aria-hidden="true" />
        <span>{{ aiText('Generate AI answer') }}</span>
      </button>
    </div>

    <!-- Supporting visual source-highlight map (compact beneath the AI answer) -->
    <SourceHighlightGrid
      v-if="searchStore.results.length"
      :collection-sources="collectionSources"
      :total-sources="collectionSourceTotal"
      :results="searchStore.results"
      :active-source-id="searchStore.activeSourceFilter"
      :selected-ids="selectionStore.currentIds"
      :compact="synthesizedAnswers.length > 0 || (loading && passagesFirst && localSynthesize)"
      @filter-source="onFilterSource"
      @toggle-select="(id) => selectionStore.toggle(id)"
      @select-matched="(ids) => selectionStore.set(ids)"
      @ask-matches="askAboutMatches"
      @compare-matches="compareMatches"
      @open-graph="openMatchesOnGraph"
      @export-matches="exportMatches"
    />

    <!-- Slash command output (takes the place of results when a / command was run) -->
    <div
      v-if="slashOutput"
      class="mt-4 rounded-xl border border-base-300 bg-base-200 shadow-sm"
    >
      <div class="flex items-center justify-between px-4 py-2 border-b border-base-300 bg-base-200/60">
        <div class="flex items-center gap-2">
          <code class="font-mono text-xs px-1.5 py-0.5 rounded bg-base-100 border border-base-300">{{ slashOutput.cmd }}</code>
          <span v-if="slashOutput.error" class="badge badge-xs badge-error">error</span>
        </div>
        <button
          class="btn btn-ghost btn-xs btn-circle"
          title="Dismiss"
          aria-label="Dismiss slash command output"
          @click="dismissSlashOutput"
        >
          <X :size="14" />
        </button>
      </div>
      <pre class="p-4 font-mono text-xs leading-snug whitespace-pre-wrap overflow-x-auto">{{ slashOutput.content }}</pre>
    </div>

    <section v-if="searchStore.results.length" aria-label="Matching passages">
      <div class="flex flex-wrap items-baseline justify-between gap-2 border-b border-base-300 pb-3">
        <h3 class="text-base font-semibold">
          <template v-if="activeFilterSource">
            {{ displayedResults.length }} of {{ searchStore.results.length }} matching passage{{ searchStore.results.length === 1 ? '' : 's' }}
          </template>
          <template v-else>
            {{ searchStore.results.length }} matching passage{{ searchStore.results.length === 1 ? '' : 's' }}
          </template>
        </h3>
        <span class="text-sm text-base-content/75">{{ sourceCount }} source{{ sourceCount === 1 ? '' : 's' }}<span v-if="resultsRankedByAI"> · Ordered by {{ getProviderDisplayNameLocal(resultsRankedByAI) }}</span></span>
        <p class="w-full text-sm text-base-content/75 break-words">
          Results for “{{ searchStore.lastQuery }}”<template v-if="searchedSelection"> · only in the {{ searchedSelection }} selected source{{ searchedSelection === 1 ? '' : 's' }}</template>
          <template v-if="activeFilterSource">
            · filtered to <strong class="font-medium text-base-content">{{ activeFilterSource.filename }}</strong>
            <button type="button" class="link link-primary ml-1.5" @click="onFilterSource('')">Show all</button>
          </template>
        </p>
      </div>
      <div class="divide-y divide-base-300">
        <SearchResult v-for="(result, index) in displayedResults" :key="result.chunk_id ?? index" :result="result" :index="index" :query="searchStore.lastQuery" />
      </div>
    </section>

    <div v-else-if="searchStore.searched && !loading" class="py-10 text-center">
      <h3 class="font-semibold text-lg">No matching passages</h3>
      <p class="text-sm text-base-content/75 mt-2 max-w-md mx-auto leading-relaxed">Try fewer words or switch to meaning-based search to find related ideas. Check that the sources you need are in this collection.</p>
      <button class="btn btn-outline mt-4 min-h-11" @click="searchSettingsOpen = true">Adjust search settings</button>
    </div>

    </div><!-- end scrollable results area -->

    <!-- Search History Modal -->
    <dialog :ref="historyModal.dialogRef" class="modal" @close="historyModal.onClosed" aria-labelledby="search-history-title">
      <div class="modal-box max-w-3xl">
        <h3 id="search-history-title" class="font-bold text-lg mb-4">Search history</h3>

        <div class="space-y-2 max-h-96 overflow-y-auto">
          <div v-for="entry in historyEntries" :key="`${entry.query}|${entry.topK}`"
            class="rounded-lg bg-base-200">
            <div class="card-body p-4">
              <div class="flex items-start justify-between gap-4">
                <div class="flex-1">
                  <button class="text-left font-semibold text-sm link link-hover min-h-11" @click="loadHistoryEntry(entry)">{{ entry.query }}</button>
                  <div class="text-xs text-base-content/60 mt-1">
                    {{ formatTimeAgo(entry.timestamp) }}
                    &middot; {{ countOf(entry.results?.length || 0, 'result') }}
                    &middot; Top {{ entry.topK }}
                    <span v-if="entry.aiResponses && entry.aiResponses.length > 0">
                      &middot; {{ countOf(entry.aiResponses.length, aiText('AI answer')) }}
                    </span>
                  </div>
                </div>
                <button
                  class="btn btn-ghost btn-sm min-h-11 min-w-11 text-error"
                  @click.stop="deleteHistoryEntry(entry)"
                  title="Delete from history"
                  :aria-label="`Delete history entry: ${entry.query}`"
                >
                  <svg xmlns="http://www.w3.org/2000/svg" class="w-4 h-4" fill="none" viewBox="0 0 24 24"
                    stroke="currentColor" aria-hidden="true">
                    <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2"
                      d="M19 7l-.867 12.142A2 2 0 0116.138 21H7.862a2 2 0 01-1.995-1.858L5 7m5 4v6m4-6v6m1-10V4a1 1 0 00-1-1h-4a1 1 0 00-1 1v3M4 7h16" />
                  </svg>
                </button>
              </div>
            </div>
          </div>

          <div v-if="historyEntries.length === 0" class="text-center text-base-content/60 py-8">
            No search history yet
          </div>
        </div>

        <div class="modal-action">
          <button class="btn btn-sm btn-error" @click="clearAllHistory" :disabled="historyEntries.length === 0">
            Clear all
          </button>
          <button class="btn btn-sm" @click="historyModal.close()">Close</button>
        </div>
      </div>
      <form method="dialog" class="modal-backdrop">
        <button>close</button>
      </form>
    </dialog>
  </div>
</template>

<script setup>
import { ref, computed, watch, nextTick, onMounted, onBeforeUnmount } from 'vue'
import { aiText } from '../utils/terminology'
import http from '../utils/http'
import { Plus, History, SlidersHorizontal, Copy, X, Search as SearchIcon, MessageSquare, Sparkles } from 'lucide-vue-next'
import { countOf, formatAgo } from '../utils/format'
import PageHeader from './PageHeader.vue'
import { answerWithReferences } from '../utils/answerEvidence'
import { copyOrShow } from '../utils/clipboard'
import AnswerEvidence from './AnswerEvidence.vue'
import SearchResult from './SearchResult.vue'
import SourceHighlightGrid from './SourceHighlightGrid.vue'
import { storeToRefs } from 'pinia'
import { useSearchStore } from '../stores/searchStore'
import { useCollectionStore } from '../stores/collectionStore'
import { useSelectionStore } from '../stores/selectionStore'
import { useChatStore } from '../stores/chatStore'
import { useUiStore } from '../stores/uiStore'
import { SAMPLE_QUESTIONS, isSampleSet } from '../utils/sampleSources'
import { suggestionsFromSources } from '../utils/searchPresentation'
import SlashCommandPicker from './SlashCommandPicker.vue'
import SearchSettings from './SearchSettings.vue'
import { runSlashCommand, isSlashCommand } from '../utils/slashCommands'
import { useModal } from '../composables/useModal'
import { useProviderStore } from '../stores/providerStore'
import { useStatsStore } from '../stores/statsStore'
import {
  getConfiguredProviderIds,
  buildProviderHeaders,
  getAPIProviderName,
  getProviderDisplayName,
  getAISettings,
  migrateLegacySettings,
  getProviderConfig,
} from '../utils/aiProviders.js'
import { warmAnswerModel } from '../utils/warmModel'

const emit = defineEmits(['stats-updated', 'switch-tab', 'add-sources'])

const providerStore = useProviderStore()
const statsStore = useStatsStore()

// Computed to check if search is available (chunk count previously
// prop-drilled from App; now read from statsStore)
// Known to be empty, not merely not counted yet (or not countable just now).
const searchDisabled = computed(() => statsStore.loaded && statsStore.chunks === 0)

const searchButtonDisabled = computed(() => {
  if (loading.value || !searchStore.query.trim()) return true
  // Slash commands bypass the vector index and don't need indexed content.
  if (isSlashCommand(searchStore.query)) return false
  return searchDisabled.value
})

// Use the search store for persistent state
const searchStore = useSearchStore()
const collectionStore = useCollectionStore()
const chatStore = useChatStore()
const ui = useUiStore()

// Local state for loading and error (not persisted)
const loading = ref(false)
const error = ref('')
const notice = ref('')
const providerWarnings = ref('')
const copiedAnswer = ref(null)
const synthesizedAnswers = computed(() => searchStore.aiResponses.filter(response => response.synthesis))
const matchedSourceIds = computed(() => {
  const seen = new Set()
  const ids = []
  for (const result of searchStore.results) {
    const id = result.document_id || result.filename
    if (id && !seen.has(id)) {
      seen.add(id)
      ids.push(id)
    }
  }
  return ids
})
const sourceCount = computed(() => matchedSourceIds.value.length)

// Active single-source filter selected from SourceHighlightGrid.
const activeFilterSource = computed(() => {
  const id = searchStore.activeSourceFilter
  if (!id) return null
  return searchStore.matchedSourcesById.get(id) || null
})
const displayedResults = computed(() => {
  const id = searchStore.activeSourceFilter
  if (!id) return searchStore.results
  const filtered = searchStore.results.filter(r => (r.document_id || r.filename) === id)
  return filtered.length ? filtered : searchStore.results
})
function onFilterSource(sourceId) {
  searchStore.setActiveSourceFilter(sourceId)
}

function askAboutMatches(ids) {
  const cid = collectionStore.currentCollectionId
  if (!cid || !ids?.length) return
  selectionStore.set(ids, cid)
  const q = (searchStore.lastQuery || searchStore.query || '').trim()
  if (q) {
    chatStore.setDraft(cid, `Using the selected matching sources, synthesize what they say about: ${q} — cite exact sections and page numbers.`)
  }
  ui.openView('chat')
}

function compareMatches(ids) {
  const cid = collectionStore.currentCollectionId
  if (!cid || !ids?.length) return
  selectionStore.set(ids, cid)
  const q = (searchStore.lastQuery || searchStore.query || '').trim()
  const focus = q ? ` regarding "${q}"` : ''
  chatStore.setDraft(cid, `Compare these ${ids.length} matching sources side by side${focus}. Highlight agreements, conflicting requirements or values, and note any superseded versions with inline citations.`)
  ui.openView('chat')
}

function openMatchesOnGraph() {
  ui.openGraph({ highlightFind: true })
}

function exportMatches(ids) {
  const cid = collectionStore.currentCollectionId
  if (!cid || !ids?.length) return
  selectionStore.set(ids, cid)
  const col = collectionStore.currentCollection || { id: cid, name: 'Current collection' }
  ui.openExport(col, { mode: 'portable', scoped: true })
}
let copyTimer
async function copyAnswer(response, index) {
  try {
    const text = answerWithReferences({ content: response.synthesis, sources: response.results || searchStore.results })
    if (!(await copyOrShow(text, 'Answer with its references'))) return
    copiedAnswer.value = index
    clearTimeout(copyTimer)
    copyTimer = setTimeout(() => { copiedAnswer.value = null }, 2000)
  } catch { notice.value = 'Could not copy the answer. Select the text to copy it manually.' }
}

// Slash command picker + inline output (rendered above results)
const slashPickerOpen = ref(false)
const slashPickerRef = ref(null)
const searchInputRef = ref(null)
const slashOutput = ref(null) // { cmd, content, error }

const toggleSlashPicker = () => {
  slashPickerOpen.value = !slashPickerOpen.value
  if (slashPickerOpen.value) {
    nextTick(() => searchInputRef.value?.focus())
  }
}

// With the AI answer on, a local model that went idle starts loading while
// the query is typed, not after it is sent (utils/warmModel.js).
const warmModel = () => {
  if (aiActive.value) warmAnswerModel(selectedProviders.value[0])
}

const onInputChange = () => {
  slashPickerOpen.value = (searchStore.query || '').trimStart().startsWith('/')
  warmModel()
}

const onInputBlur = () => {
  setTimeout(() => {
    slashPickerOpen.value = false
  }, 150)
}

const onKeydown = (e) => {
  if (slashPickerOpen.value && slashPickerRef.value?.handleKeydown(e)) return
  if (e.key === 'Enter' && !e.isComposing) {
    e.preventDefault()
    search()
  }
}

const onSlashSelect = (cmd) => {
  searchStore.query = cmd
  slashPickerOpen.value = false
  search()
}

const runInlineSlashCommand = async (input) => {
  const result = await runSlashCommand(input, {
    collectionId: collectionStore.currentCollectionId,
    collection: collectionStore.currentCollection,
  })
  slashOutput.value = result
  // Clear any stale search results so the slash output is the primary view.
  searchStore.clearResults()
  servedFromCache.value = null
}

const dismissSlashOutput = () => {
  slashOutput.value = null
}

// Empty state (no search run yet, nothing else on screen). C5: the
// suggestions come from this collection: the sample set's own questions, or
// the titles of its sources (searching a title finds that source's
// passages). An empty collection gets none rather than generic ones that
// fit nothing. The same request also supplies the source tiles for the
// visual source-highlight map.
const searchSuggestions = ref([])
const collectionSources = ref([])
const collectionSourceTotal = ref(0)
let suggestionSeq = 0
async function loadSearchSuggestions() {
  const cid = collectionStore.currentCollectionId
  const mine = ++suggestionSeq
  try {
    const [sample, docsResp] = await Promise.all([
      isSampleSet(cid),
      http.get('/documents', { params: { collection_id: cid, limit: 48 }, quiet: true }).catch(() => ({ data: { documents: [] } })),
    ])
    if (mine !== suggestionSeq) return
    const docs = docsResp?.data?.documents || []
    collectionSources.value = docs
    collectionSourceTotal.value = docsResp?.data?.total_documents || docs.length
    searchSuggestions.value = sample ? SAMPLE_QUESTIONS.slice(0, 3) : suggestionsFromSources(docs)
  } catch {
    if (mine === suggestionSeq) {
      searchSuggestions.value = []
      collectionSources.value = []
      collectionSourceTotal.value = 0
    }
  }
}
watch(() => [collectionStore.currentCollectionId, ui.sourcesVersion], loadSearchSuggestions, { immediate: true })

const showEmptyState = computed(() =>
  !searchStore.searched && !loading.value && !slashOutput.value && !error.value
)

const useSearchSuggestion = (suggestion) => {
  searchStore.query = suggestion
  nextTick(() => searchInputRef.value?.focus())
}

// Match settings live in the store (persisted) so they survive tab switches.
const { searchMode, semanticWeight } = storeToRefs(searchStore)

// The picker lives in the Search settings drawer; this is just the label for
// the progress badge while a search runs.
const searchModeLabels = {
  auto: 'Automatic matching',
  hybrid: 'Meaning + keywords',
  semantic: 'Meaning',
  keyword: 'Keywords',
}
const searchModeLabel = computed(() => searchModeLabels[searchMode.value] || 'Automatic matching')

// Result-count presets; an unusual saved value stays selectable rather than being silently changed.
const resultLimits = computed(() => {
  const presets = [5, 10, 20, 50]
  const current = Number(searchStore.topK)
  return presets.includes(current) ? presets : [...presets, current].sort((a, b) => a - b)
})

// Which passages list is on screen: the first successful provider's order when
// AI ranking ran, otherwise the plain retrieval order.
// Only when the model did reorder them: with the local reranker on, the
// server skips the model's ranking, and the passages shown before the
// answer arrives were never ranked by it.
const resultsRankedByAI = computed(() => {
  const first = searchStore.aiResponses[0]
  return first?.aiUsage?.features_used?.includes('reranking') ? first.provider : null
})

// AbortController for cancelling ongoing searches
let abortController = null

// When the current results were served from the local search cache:
// { timestamp } of the cached entry (null after a fresh search).
const servedFromCache = ref(null)

// History modal state
// Native <dialog> (focus trap, Escape, focus restore)
const historyModal = useModal()

// Settings drawer state
const searchSettingsOpen = ref(false)

// Check which providers are configured
const configuredProviderIds = ref([])

// Find has no provider or model of its own: it follows the one choice made in
// the top bar (see aiProviders.js). Kept as a list because the request and the
// cache identity are per provider.
const selectedProviders = computed(() => {
  const id = providerStore.activeProviderId
  return id && configuredProviderIds.value.includes(id) ? [id] : []
})

const initializeProviders = () => {
  migrateLegacySettings()
  configuredProviderIds.value = getConfiguredProviderIds()
}

// Re-read when the provider config changes. providerStore.version bumps on
// every config write.
watch(() => providerStore.version, initializeProviders)

onMounted(async () => {
  initializeProviders()

  // Server-stored team keys (hosted deployments) count as configured —
  // re-run provider init once we know which providers the server covers.
  await providerStore.loadServerProviders()
  initializeProviders()

  // A question handed over from Ask (no model connected) runs straight away.
  if (searchStore.runOnOpen) {
    searchStore.runOnOpen = false
    search()
  }
})

onBeforeUnmount(() => {
  abortController?.abort()
  clearTimeout(copyTimer)
})

// Get configured AI settings from Settings tab (features only - rerank/synthesize)
// Inline AI feature toggles (read initial value from shared ai_settings, write back on change)
const _initialAISettings = getAISettings()
const localRerank = ref(_initialAISettings.rerank ?? true)
const localSynthesize = ref(_initialAISettings.synthesize ?? true)

watch([localRerank, localSynthesize], () => {
  try {
    const current = getAISettings()
    localStorage.setItem('ai_settings', JSON.stringify({ ...current, rerank: localRerank.value, synthesize: localSynthesize.value }))
  } catch (e) { /* ignore */ }
})

const aiFeaturesEnabled = computed(() => localRerank.value || localSynthesize.value)

// Check if AI will be used for this search (features enabled + providers selected)
const aiActive = computed(() => {
  return aiFeaturesEnabled.value && selectedProviders.value.length > 0
})

// Label for the settings button: which AI will answer, or why none will.
const providerSummary = computed(() => {
  if (!configuredProviderIds.value.length) return aiText('No AI connected')
  const count = selectedProviders.value.length
  if (!count) return aiText('No AI available')
  const model = providerStore.activeModel || providerStore.deploymentDefault.model || ''
  return getProviderDisplayName(selectedProviders.value[0]) + (model ? ` · ${model}` : '')
})

// True while an AI search has put the plain passages on screen and the
// model is still writing its answer.
const passagesFirst = ref(false)

const loadingHeadline = computed(() => {
  if (passagesFirst.value) return aiText('Writing the AI answer')
  return aiActive.value ? aiText('Searching and preparing AI results') : 'Searching your sources'
})
const loadingPhaseMessage = computed(() => {
  if (passagesFirst.value) return 'The matching passages are below. The answer appears above them when it is ready. You can cancel at any time.'
  return aiActive.value
    ? aiText('AI answers and ranking can take a little longer. You can cancel at any time.')
    : 'Finding passages that match your query.'
})

const cacheStats = computed(() => searchStore.getCacheStats())

const historyEntries = computed(() => {
  // Get cache for current collection (cache is collection-aware: { collectionId: { "query|topK": entry } })
  const collectionId = collectionStore.currentCollectionId || 'default'
  const collectionCache = searchStore.cache[collectionId] || {}
  return Object.values(collectionCache)
    .filter(entry => entry && entry.query && entry.timestamp) // Filter out corrupted entries
    .sort((a, b) => b.timestamp - a.timestamp)
})

const getProviderDisplayNameLocal = getProviderDisplayName

const formatTimeAgo = (timestamp) => formatAgo(timestamp)

// Serve a cached entry immediately (no re-cache: the original timestamp
// drives both the "cached · N ago" label and history ordering).
const serveCachedResult = (entry) => {
  searchStore.setSearchResults({
    query: entry.query,
    results: entry.results,
    aiResponses: entry.aiResponses,
    options: entry.options
  }, { cache: false })
  servedFromCache.value = { timestamp: entry.timestamp }
  providerWarnings.value = entry.warnings || ''
  error.value = ''
  notice.value = ''
  slashOutput.value = null
  statsStore.fetchStatsDebounced()
}

// Re-run the current query, bypassing the cache.
const refreshSearch = async () => {
  if (loading.value) return
  searchStore.setQuery(searchStore.lastQuery)
  await executeSearch()
}

const loadHistoryEntry = (entry) => {
  serveCachedResult(entry)

  // Update the query and topK values
  searchStore.setQuery(entry.query)
  searchStore.setTopK(entry.topK)
  if (entry.options) {
    searchMode.value = entry.options.mode
    semanticWeight.value = entry.options.semanticWeight
    localRerank.value = entry.options.rerank
    localSynthesize.value = entry.options.synthesize
  }

  historyModal.close()
}

const deleteHistoryEntry = (entry) => {
  searchStore.deleteCacheEntry(entry.query, entry.topK, entry.options)
}

const clearAllHistory = async () => {
  if (await ui.confirm({ title: 'Clear all search history?', message: 'It cannot be brought back.', confirmLabel: 'Clear', danger: true })) {
    searchStore.clearSearchCache()
    historyModal.close()
  }
}

const startNewSearch = () => {
  // Clear the current search state
  searchStore.clearResults()
  searchStore.setQuery('')
  error.value = ''
  servedFromCache.value = null
  notice.value = ''
  providerWarnings.value = ''
  slashOutput.value = null
  nextTick(() => searchInputRef.value?.focus())
}

const search = async () => {
  if (!searchStore.query.trim()) return

  error.value = ''
  notice.value = ''
  providerWarnings.value = ''
  slashPickerOpen.value = false

  // Intercept slash commands before any search machinery — they read collection
  // metadata directly and don't go through the vector index.
  if (isSlashCommand(searchStore.query)) {
    await runInlineSlashCommand(searchStore.query)
    return
  }

  // Clear any prior slash output when running a real search.
  slashOutput.value = null

  // Exact cache hit — serve instantly; the "cached · N ago · Refresh" line
  // above the results lets the user re-run it fresh.
  const cached = searchStore.getCachedResult(searchStore.query, searchStore.topK, currentOptions())
  if (cached) {
    serveCachedResult(cached)
    return
  }

  await executeSearch()
}

// Find stays inside the sources ticked in the Sources panel, as Ask does (C7).
const selectionStore = useSelectionStore()
const selectedIds = () => (selectionStore.active ? [...selectionStore.currentIds].sort() : null)
// How many selected sources the results on screen were limited to.
const searchedSelection = computed(() => searchStore.lastOptions?.documentIds?.length || 0)

// Include every result-affecting setting in the cache identity, never API keys.
const currentOptions = () => ({
  documentIds: selectedIds(),
  mode: searchMode.value,
  semanticWeight: semanticWeight.value,
  rerank: localRerank.value,
  synthesize: localSynthesize.value,
  providers: selectedProviders.value.map(id => ({
    id, model: getProviderConfig(id)?.model || '',
    baseUrl: getProviderConfig(id)?.baseUrl || '',
  })),
})

const cancelSearch = () => {
  abortController?.abort()
  abortController = null
  loading.value = false
  passagesFirst.value = false
  notice.value = 'Search cancelled. You can edit your query and try again.'
}

watch(() => collectionStore.currentCollectionId, () => {
  cancelSearch()
  searchStore.clearResults()
  servedFromCache.value = null
  slashOutput.value = null
  notice.value = ''
  error.value = ''
  providerWarnings.value = ''
})

const executeSearch = async () => {
  if (loading.value || !searchStore.query.trim()) return
  const controller = new AbortController()
  abortController = controller
  const { signal } = controller
  const query = searchStore.query.trim()
  const topK = Math.max(1, Math.min(50, Math.round(Number(searchStore.topK)) || 10))
  searchStore.topK = topK
  const collectionId = collectionStore.currentCollectionId
  const options = currentOptions()
  const isCurrent = () => !signal.aborted && abortController === controller && collectionStore.currentCollectionId === collectionId
  const body = { query, top_k: topK, mode: options.mode, semantic_weight: options.semanticWeight,
    ...(options.documentIds ? { filters: { document_ids: options.documentIds } } : {}) }
  const endpoint = `/search?collection_id=${encodeURIComponent(collectionId)}`

  loading.value = true
  error.value = ''
  notice.value = ''
  providerWarnings.value = ''
  servedFromCache.value = null
  searchStore.clearResults()

  try {
    if ((options.rerank || options.synthesize) && options.providers.length) {
      // The passages come back in under a second; the model's answer can
      // take ten seconds or more on a local model. Ask for both at once and
      // show the passages the moment they arrive.
      passagesFirst.value = false
      http.post(endpoint, body, { signal, timeout: 0 }).then((response) => {
        if (!isCurrent() || !loading.value) return
        searchStore.setSearchResults({ query, topK, collectionId, options, results: response.data.results }, { cache: false })
        passagesFirst.value = true
      }).catch(() => { /* the AI request below still brings the passages */ })
      const providerResults = await Promise.all(options.providers.map(async ({ id: provider, model }) => {
        try {
          const headers = buildProviderHeaders(provider, model || null)
          const response = await http.post(endpoint, {
            ...body,
            ai: { provider: getAPIProviderName(provider), rerank: options.rerank, synthesize: options.synthesize },
          }, { headers, signal, timeout: 0 })
          return {
            provider,
            results: response.data.results,
            synthesis: response.data.synthesis,
            aiUsage: response.data.ai_usage,
            aiError: response.data.ai_error || null,
          }
        } catch (err) {
          if (signal.aborted) throw err
          return { provider, error: err?.message || 'Request failed' }
        }
      }))
      if (!isCurrent()) return
      const successful = providerResults.filter(result => !result.error)
      if (!successful.length && passagesFirst.value) {
        // The passages are on screen already: say the answer failed, keep them.
        providerWarnings.value = aiText(`No AI answer: ${providerResults[0]?.error || 'the request failed'}.`)
        return
      }
      if (!successful.length) throw new Error(providerResults[0]?.error || aiText('All AI searches failed'))
      const failed = providerResults.filter(result => result.error)
      const missingAnswers = options.synthesize ? successful.filter(result => !result.synthesis) : []
      providerWarnings.value = [
        ...failed.map(result => `${getProviderDisplayName(result.provider)} could not complete this search.`),
        ...missingAnswers.map(result => (
          result.aiError
            ? aiText(`No AI answer from ${getProviderDisplayName(result.provider)}: ${result.aiError}`)
            : aiText(`${getProviderDisplayName(result.provider)} returned passages without an AI answer.`)
        )),
      ].join(' ')
      searchStore.setSearchResults({
        query, topK, collectionId, options,
        results: successful[0].results,
        // Each provider can rerank differently; its citations must use its own order.
        aiResponses: successful,
        warnings: providerWarnings.value,
      }, { cache: !failed.length && !missingAnswers.length })
    } else {
      const response = await http.post(endpoint, body, { signal, timeout: 0 })
      if (!isCurrent()) return
      searchStore.setSearchResults({ query, topK, collectionId, options, results: response.data.results })
    }
    statsStore.fetchStatsDebounced()
  } catch (err) {
    if (!isCurrent()) return
    error.value = err?.message || 'Search failed. Please try again.'
  } finally {
    if (abortController === controller) {
      loading.value = false
      passagesFirst.value = false
      abortController = null
    }
  }
}

const enableAndGenerateAnswer = async () => {
  if (loading.value || !selectedProviders.value.length) return
  localSynthesize.value = true
  if (searchStore.lastQuery) searchStore.setQuery(searchStore.lastQuery)
  await executeSearch()
}
</script>

<style scoped>
/* Toolbar chips: visible on/off state, 44px touch target, same rhythm as .btn-sm. */
.option-chip {
  display: inline-flex;
  align-items: center;
  gap: 0.5rem;
  min-height: 2.75rem;
  padding-inline: 0.75rem;
  border: 1px solid color-mix(in oklab, var(--color-base-content) 25%, transparent);
  border-radius: var(--radius-field, 0.5rem);
  font-size: 0.875rem;
  font-weight: 500;
  cursor: pointer;
  transition: border-color 120ms ease, background-color 120ms ease;
}
.option-chip:hover { background-color: var(--color-base-200); }
.option-chip.is-on {
  border-color: color-mix(in oklab, var(--color-primary) 60%, transparent);
  background-color: color-mix(in oklab, var(--color-primary) 8%, transparent);
}
.option-chip.is-unavailable { color: color-mix(in oklab, var(--color-base-content) 55%, transparent); cursor: not-allowed; }
.option-chip:has(:focus-visible) { outline: 2px solid var(--color-primary); outline-offset: 2px; }
</style>
