<template>
  <dialog :ref="modal.dialogRef" class="modal modal-end" aria-labelledby="search-settings-title" @close="modal.onClosed">
    <div class="modal-box h-full max-h-full w-full max-w-md rounded-none p-0 flex flex-col">
      <header class="flex items-center justify-between gap-4 border-b border-base-300 p-5">
        <div>
          <h2 id="search-settings-title" class="text-lg font-semibold">Search settings</h2>
          <p class="text-sm text-base-content/75 mt-1">Applies to your next search.</p>
        </div>
        <button class="btn btn-ghost btn-circle min-h-11 min-w-11" aria-label="Close search settings" @click="modal.close()"><X :size="20" /></button>
      </header>
      <div class="flex-1 overflow-y-auto p-5 space-y-7">
        <fieldset class="space-y-4">
          <legend class="font-semibold px-0">{{ aiText('AI assistance') }}</legend>
          <p v-if="!configuredProviders.length" class="text-sm text-base-content/75 leading-relaxed">{{ aiText('Search works without AI.') }} <button class="link link-primary" @click="openProviderSettings">Connect a provider</button> {{ aiText('to add answers and AI ranking.') }}</p>
          <label class="flex items-start justify-between gap-4 cursor-pointer">
            <span><span class="block text-sm font-medium">Write an answer</span><span class="block text-sm text-base-content/75 mt-1">Summarize the matching passages with source references.</span></span>
            <input v-model="synthesize" type="checkbox" class="toggle toggle-primary shrink-0" :disabled="!configuredProviders.length" />
          </label>
          <label class="flex items-start justify-between gap-4 cursor-pointer">
            <span><span class="block text-sm font-medium">Improve result order</span><span class="block text-sm text-base-content/75 mt-1">{{ aiText('Ask AI to put the most relevant passages first. Adds processing time.') }}</span></span>
            <input v-model="rerank" type="checkbox" class="toggle toggle-primary shrink-0" :disabled="!configuredProviders.length" />
          </label>

          <div v-if="configuredProviders.length" class="rounded-lg border border-base-300 bg-base-200/50 p-3 text-sm">
            <div class="flex items-center gap-2">
              <Feather :size="14" class="text-primary shrink-0" aria-hidden="true" />
              <span class="flex-1 min-w-0 truncate font-medium">{{ getProviderDisplayName(providerId) }}<span v-if="modelName" class="font-normal text-base-content/60"> · {{ modelName }}</span></span>
              <span class="text-xs text-base-content/75">{{ isLocalProvider(providerId) ? 'On your network' : 'Hosted' }}</span>
            </div>
            <p class="text-base-content/75 mt-1.5">{{ aiText('Find uses the AI model chosen in the top bar. Change it there and Ask and Reports follow.') }}</p>
            <p v-if="(synthesize || rerank) && !isLocalProvider(providerId)" class="text-base-content/75 mt-1.5">This hosted provider receives your query and the matching passages.</p>
          </div>
        </fieldset>

        <section class="border-t border-base-300 pt-5" aria-labelledby="search-tune-title">
          <h3 id="search-tune-title" class="font-semibold">How passages are matched</h3>
          <p class="text-sm text-base-content/75 mt-1 leading-relaxed">Automatic is right for almost every search. Change it only if a search keeps missing what you expect.</p>
          <div class="mt-3 space-y-1" role="radiogroup" aria-labelledby="search-tune-title">
            <label v-for="option in matchModes" :key="option.value"
              class="flex items-start gap-3 rounded-lg px-3 py-2 cursor-pointer hover:bg-base-200/60"
              :class="{ 'bg-base-200/60': searchMode === option.value }">
              <input v-model="searchMode" type="radio" name="match-mode" :value="option.value" class="radio radio-primary radio-sm mt-1" />
              <span><span class="block text-sm font-medium">{{ option.label }}</span><span class="block text-sm text-base-content/75">{{ option.description }}</span></span>
            </label>
          </div>
          <template v-if="searchMode === 'hybrid'">
            <p class="text-sm text-base-content/75 mt-4 leading-relaxed">How much the fixed blend leans on related ideas versus exact words.</p>
            <label class="block mt-4">
              <span class="block text-sm font-medium mb-3">{{ Math.round(semanticWeight * 100) }}% meaning · {{ Math.round((1 - semanticWeight) * 100) }}% keywords</span>
              <input v-model.number="semanticWeight" type="range" min="0" max="1" step="0.1" aria-label="Meaning weight" class="range range-primary range-sm w-full" />
              <span class="flex justify-between text-sm text-base-content/75 mt-2"><span>More keywords</span><span>More meaning</span></span>
            </label>
          </template>
        </section>
      </div>
      <footer class="border-t border-base-300 p-4 flex justify-end"><button class="btn btn-primary min-h-11" @click="modal.close()">Done</button></footer>
    </div>
    <form method="dialog" class="modal-backdrop"><button>Close search settings</button></form>
  </dialog>
</template>

<script setup>
import { computed, watch } from 'vue'
import { aiText } from '../utils/terminology'
import { Feather, X } from 'lucide-vue-next'
import { useModal } from '../composables/useModal'
import { useProviderStore } from '../stores/providerStore'
import { useUiStore } from '../stores/uiStore'
import { getProviderDisplayName, isLocalProvider } from '../utils/aiProviders'

// Result count is set in the Find toolbar; this drawer holds the settings that
// need explanation: AI assistance and how passages are matched. Which model
// answers is not one of them: it is chosen once, in the top bar.
defineProps({
  configuredProviders: { type: Array, default: () => [] },
  providerId: { type: String, default: '' },
})
const emit = defineEmits(['switch-tab'])
const open = defineModel('open', { type: Boolean, default: false })
const searchMode = defineModel('searchMode', { type: String, default: 'auto' })
const matchModes = [
  { value: 'auto', label: 'Automatic (recommended)', description: 'Blends meaning and exact words, leaning on exact words for codes, names and quoted phrases.' },
  { value: 'hybrid', label: 'Meaning + keywords', description: 'A fixed blend of related ideas and matching words.' },
  { value: 'semantic', label: 'Meaning only', description: 'Find related ideas, even when the wording differs.' },
  { value: 'keyword', label: 'Keywords only', description: 'Match the exact words, names and terms you typed.' },
]
const semanticWeight = defineModel('semanticWeight', { type: Number, default: 0.7 })
const rerank = defineModel('rerank', { type: Boolean, default: true })
const synthesize = defineModel('synthesize', { type: Boolean, default: true })
const providerStore = useProviderStore()
const modelName = computed(() => providerStore.activeModel || providerStore.deploymentDefault.model || '')
const modal = useModal({ onClose: () => { open.value = false } })
watch(open, value => value ? modal.open() : modal.close(), { flush: 'post' })
// C3: land on the providers, not on whatever Settings section was open last.
function openProviderSettings() {
  modal.close()
  useUiStore().connectModel()
}
</script>
