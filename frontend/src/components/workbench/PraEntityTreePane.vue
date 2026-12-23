<template>
  <!-- Left pane: calm, scannable PRA entity list with quiet status filters. -->
  <aside class="h-full min-h-0 flex flex-col border-r border-base-300/60 bg-base-100" data-testid="workbench-entity-tree">
    <div class="shrink-0 p-3 space-y-2 border-b border-base-300/60">
      <div v-if="projects.length > 1">
        <select
          class="select select-bordered select-sm w-full font-mono text-xs"
          aria-label="PRA model"
          :value="projectId"
          data-testid="workbench-project-select"
          @change="$emit('select-project', $event.target.value)"
        >
          <option v-for="p in projects" :key="p.project_id" :value="p.project_id">
            {{ p.project_id }}
          </option>
        </select>
      </div>

      <label class="input input-sm input-bordered flex items-center gap-2 w-full">
        <Search :size="13" class="text-base-content/45 shrink-0" aria-hidden="true" />
        <input
          :value="query"
          type="search"
          class="grow min-w-0 text-xs"
          placeholder="Filter events…"
          aria-label="Filter PRA entities"
          data-testid="workbench-entity-search"
          @input="$emit('update:query', $event.target.value)"
        />
      </label>

      <!-- Quiet segmented filter bar -->
      <div class="segmented w-full text-xs" role="group" aria-label="Filter by status">
        <button
          v-for="f in STATUS_FILTERS"
          :key="f.id"
          type="button"
          class="segment flex-1 justify-center text-[11px] py-1"
          :class="statusFilter === f.id ? 'is-on text-base-content' : 'text-base-content/60 hover:text-base-content'"
          :data-testid="`workbench-filter-${f.id}`"
          @click="$emit('update:statusFilter', f.id)"
        >
          {{ f.label }}
        </button>
      </div>
    </div>

    <div v-if="loading" class="p-6 text-center text-xs text-base-content/55">
      <span class="loading loading-spinner loading-xs mr-1.5" aria-hidden="true" />Loading…
    </div>
    <ul v-else class="flex-1 min-h-0 overflow-y-auto divide-y divide-base-300/50" data-testid="workbench-entity-list">
      <li v-for="item in entities" :key="item.entity_id">
        <button
          type="button"
          class="w-full text-left px-3 py-2 block transition-colors"
          :class="selectedNativeId === item.native_id ? 'bg-base-200/80' : 'hover:bg-base-200/40'"
          :aria-current="selectedNativeId === item.native_id ? 'true' : undefined"
          :data-testid="`workbench-entity-${item.native_id}`"
          @click="$emit('select-entity', item)"
        >
          <div class="flex items-center justify-between gap-2">
            <span class="font-mono text-xs font-medium truncate">{{ item.native_id }}</span>
            <span
              class="text-[10px] font-medium shrink-0"
              :class="statusTextClass(item.basis_status)"
              :title="statusLabel(item.basis_status)"
            >
              {{ shortStatus(item.basis_status) }}
            </span>
          </div>
          <p v-if="item.description" class="text-xs text-base-content/65 truncate mt-0.5">
            {{ item.description }}
          </p>
        </button>
      </li>
      <li v-if="!entities.length" class="p-6 text-center text-xs text-base-content/55">
        No matching events.
      </li>
    </ul>
  </aside>
</template>

<script setup>
import { Search } from 'lucide-vue-next'

defineProps({
  projects: { type: Array, default: () => [] },
  projectId: { type: String, default: '' },
  entities: { type: Array, default: () => [] },
  selectedNativeId: { type: String, default: '' },
  statusFilter: { type: String, default: 'all' },
  query: { type: String, default: '' },
  loading: { type: Boolean, default: false },
})

defineEmits(['select-project', 'select-entity', 'update:statusFilter', 'update:query'])

const STATUS_FILTERS = [
  { id: 'all', label: 'All' },
  { id: 'stale', label: 'Stale' },
  { id: 'missing', label: 'Unlinked' },
  { id: 'verified', label: 'Verified' },
]

function statusTextClass(status) {
  if (status === 'STALE_BASIS_WARNING') return 'text-warning'
  if (status === 'VERIFIED') return 'text-success'
  if (status === 'UNDER_REVIEW') return 'text-info'
  return 'text-base-content/45'
}

function shortStatus(status) {
  if (status === 'STALE_BASIS_WARNING') return 'Stale'
  if (status === 'VERIFIED') return 'Verified'
  if (status === 'UNDER_REVIEW') return 'Review'
  if (status === 'CANDIDATE_ONLY') return 'Draft'
  return 'Unlinked'
}

function statusLabel(status) {
  return String(status || '').replace(/_/g, ' ')
}
</script>
