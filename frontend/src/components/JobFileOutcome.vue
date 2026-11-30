<template>
  <div v-if="job.failedFiles.length || nothing.count" class="space-y-1.5">
    <!-- What a finished job left out: the files something went wrong with, one
         line per cause, and apart from them the files that held nothing to
         search. This is the only record a person has of sources missing from a
         job that otherwise looks like it worked. -->
    <details v-if="job.failedFiles.length" class="text-xs" data-testid="job-failures">
      <summary class="cursor-pointer text-warning">
        {{ job.failedFiles.length.toLocaleString() }} file{{ job.failedFiles.length === 1 ? '' : 's' }} could not be {{ job.type === 'delete' ? 'removed from disk' : 'indexed' }}<template v-if="groups.length === 1 && job.failedFiles.length > 1">, all for one reason</template>
      </summary>
      <ul class="mt-1.5 space-y-2 max-h-48 overflow-y-auto">
        <li v-for="g in groups" :key="g.key" class="text-base-content/70" data-testid="job-failure-group">
          <div class="font-medium truncate" :title="g.items.length === 1 ? g.items[0].filename : ''">
            {{ g.items.length === 1 ? g.items[0].filename : `${g.items.length.toLocaleString()} files` }}
          </div>
          <!-- D1: the reason and the next step; the raw error on hover. -->
          <div class="text-base-content/60 line-clamp-2" :title="g.items[0].error">{{ g.reason }}</div>
          <div v-if="g.fix" class="text-base-content/50 line-clamp-2">{{ g.fix }}</div>
          <details v-if="g.items.length > 1" class="mt-0.5">
            <summary class="cursor-pointer text-base-content/50">Which files</summary>
            <ul class="mt-1 max-h-28 overflow-y-auto">
              <li v-for="(f, i) in g.items" :key="i" class="truncate" :title="f.filename">{{ f.filename }}</li>
            </ul>
          </details>
        </li>
      </ul>
    </details>

    <details v-if="nothing.count" class="text-xs" data-testid="job-nothing">
      <summary class="cursor-pointer text-base-content/60">{{ nothing.text }}</summary>
      <ul class="mt-1.5 space-y-1.5">
        <li v-for="p in nothing.parts" :key="p.kind" class="text-base-content/70">
          <div>{{ p.label }}</div>
          <div v-if="p.hint" class="text-base-content/50">{{ p.hint }}</div>
          <div v-if="p.examples.length" class="text-base-content/50 line-clamp-2" :title="p.examples.join(', ')">
            {{ p.examples.slice(0, 6).join(', ') }}<template v-if="p.count > Math.min(6, p.examples.length)">, and {{ (p.count - Math.min(6, p.examples.length)).toLocaleString() }} more</template>
          </div>
        </li>
      </ul>
    </details>
  </div>
</template>

<script setup>
import { computed } from 'vue'
import { groupFailures } from '../utils/indexOutcome'

const props = defineProps({
  job: { type: Object, required: true },
})

const groups = computed(() => groupFailures(props.job.failedFiles))
const nothing = computed(() => props.job.nothingToIndex || { count: 0, parts: [], text: '' })
</script>
