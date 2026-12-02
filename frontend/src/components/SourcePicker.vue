<template>
  <!-- Citations as checkboxes: the sources a task or skill is governed by.
       The list is the collection's own documents (passed in); the filter
       narrows it client-side, since the picker is for choosing a handful. -->
  <div>
    <input
      v-model="filter"
      class="input input-bordered input-sm w-full"
      placeholder="Filter sources by name"
      aria-label="Filter sources by name"
    />
    <div v-if="loading" class="text-xs text-base-content/50 mt-2">Loading sources…</div>
    <div v-else-if="shown.length === 0" class="text-xs text-base-content/50 mt-2">
      {{ documents.length === 0 ? 'This collection has no sources yet.' : 'No source matches that name.' }}
    </div>
    <div v-else class="mt-2 max-h-52 overflow-y-auto border border-base-300 rounded-lg divide-y divide-base-300/60" data-testid="source-picker">
      <label
        v-for="doc in shown"
        :key="doc.document_id"
        class="flex items-center gap-2 px-3 py-1.5 cursor-pointer hover:bg-base-200/70 text-sm"
      >
        <input
          type="checkbox"
          class="checkbox checkbox-xs"
          :checked="modelValue.includes(doc.document_id)"
          @change="toggle(doc.document_id)"
        />
        <span class="truncate">{{ doc.filename }}</span>
      </label>
    </div>
    <p v-if="modelValue.length" class="text-xs text-base-content/50 mt-1">
      {{ modelValue.length }} cited
      <template v-if="!shown.length"> (below the filter)</template>
    </p>
  </div>
</template>

<script setup>
import { computed, ref } from 'vue'

const props = defineProps({
  documents: { type: Array, default: () => [] },
  loading: Boolean,
  modelValue: { type: Array, default: () => [] },
})
const emit = defineEmits(['update:modelValue'])

const filter = ref('')
const shown = computed(() => {
  const needle = filter.value.trim().toLowerCase()
  const list = needle
    ? props.documents.filter(d => (d.filename || '').toLowerCase().includes(needle))
    : props.documents
  return list.slice(0, 100)
})

function toggle(document_id) {
  const has = props.modelValue.includes(document_id)
  emit('update:modelValue', has
    ? props.modelValue.filter(id => id !== document_id)
    : [...props.modelValue, document_id])
}
</script>
