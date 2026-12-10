<template>
  <!-- Which collection the workspace is looking at. A real picker: switching
       stays where you are; the overview is one click further, not the default. -->
  <div class="dropdown dropdown-start">
    <label
      tabindex="0"
      class="btn btn-xs btn-ghost gap-1.5 normal-case font-normal h-7 min-h-0 border border-base-300 rounded-full px-2.5"
      :class="{ 'bg-base-200': overview }"
      :title="`Collection: ${current?.name || 'Default'}`"
      :aria-label="`Collection: ${current?.name || 'Default'}. Click to switch.`"
      aria-haspopup="menu"
    >
      <span class="w-2 h-2 rounded-full flex-shrink-0" :style="{ backgroundColor: current?.color || '#3b82f6' }" aria-hidden="true"></span>
      <span class="max-w-36 truncate text-xs">{{ current?.name || 'Default' }}</span>
      <ChevronDown :size="10" class="text-base-content/40 flex-shrink-0" aria-hidden="true" />
    </label>

    <div tabindex="0" class="dropdown-content z-[60] mt-1 bg-base-100 border border-base-300 rounded-box shadow-lg w-72 p-2">
      <input
        v-if="collections.length > 7"
        v-model="query"
        type="search"
        class="input input-bordered input-sm w-full mb-2"
        placeholder="Find a collection"
        aria-label="Find a collection"
      />
      <ul class="max-h-72 overflow-y-auto space-y-0.5" role="listbox" aria-label="Collections">
        <li v-for="c in visible" :key="c.id">
          <button
            class="w-full flex items-center gap-2 px-2 py-1.5 rounded-md text-left text-sm hover:bg-base-200"
            :class="c.id === current?.id ? 'bg-base-200 font-medium' : ''"
            role="option"
            :aria-selected="c.id === current?.id"
            @click="pick(c.id)"
          >
            <span class="w-2 h-2 rounded-full flex-shrink-0" :style="{ backgroundColor: c.color }" aria-hidden="true"></span>
            <span class="flex-1 truncate">{{ c.name }}</span>
            <span
              v-if="c.model_missing"
              class="text-warning"
              title="Indexed with a model this server does not have, so it is searched by keyword"
              aria-label="Searched by keyword: its model is not on this server"
              data-testid="collection-model-missing"
            ><AlertTriangle :size="12" aria-hidden="true" /></span>
            <span
              v-if="c.local_only"
              class="text-error"
              :title="aiText('Holds local-only data: no outside AI model, agent or app is given it')"
              aria-label="Holds local-only data"
              data-testid="collection-local-only"
            ><ShieldBan :size="12" aria-hidden="true" /></span>
            <span v-if="c.shared" class="text-[10px] uppercase tracking-wider text-base-content/40">shared</span>
            <span
              v-if="isIndexing(c.id)"
              class="text-warning flex-shrink-0"
              title="Indexing in the background — you can keep using other collections"
              aria-label="Indexing in the background"
              data-testid="collection-indexing"
            ><Loader2 :size="11" class="animate-spin" aria-hidden="true" /></span>
            <span class="text-xs tabular-nums text-base-content/45">{{ c.document_count || 0 }}</span>
            <Check v-if="c.id === current?.id" :size="12" class="text-primary flex-shrink-0" aria-hidden="true" />
          </button>
        </li>
        <li v-if="!visible.length" class="px-2 py-3 text-xs text-base-content/50">No collection matches “{{ query }}”.</li>
      </ul>
      <div class="border-t border-base-300 mt-2 pt-1.5 flex items-center justify-between">
        <button class="btn btn-xs btn-ghost gap-1.5" @click="leave('overview')"><Layers :size="12" aria-hidden="true" />All collections</button>
        <button class="btn btn-xs btn-ghost gap-1.5" @click="leave('create')"><Plus :size="12" aria-hidden="true" />New</button>
      </div>
    </div>
  </div>
</template>

<script setup>
import { computed, ref } from 'vue'
import { aiText } from '../utils/terminology'
import { AlertTriangle, Check, ChevronDown, Layers, Loader2, Plus, ShieldBan } from 'lucide-vue-next'

const props = defineProps({
  collections: { type: Array, default: () => [] },
  current: { type: Object, default: null },
  overview: { type: Boolean, default: false },
  indexingCollectionIds: { type: [Array, Object], default: () => [] },
})
const emit = defineEmits(['select', 'overview', 'create'])

const isIndexing = (id) => {
  const ids = props.indexingCollectionIds
  if (!ids) return false
  return typeof ids.has === 'function' ? ids.has(id) : Array.isArray(ids) && ids.includes(id)
}

const query = ref('')
const visible = computed(() => {
  const q = query.value.trim().toLowerCase()
  return q ? props.collections.filter(c => (c.name || '').toLowerCase().includes(q)) : props.collections
})

// The menu is open while something inside it has focus, so every way out of
// it gives the focus up. Without this the menu stayed open over the page or
// dialog its own button had just opened.
function close() {
  query.value = ''
  if (document.activeElement instanceof HTMLElement) document.activeElement.blur()
}

function pick(id) {
  close()
  emit('select', id)
}

function leave(event) {
  close()
  emit(event)
}
</script>
