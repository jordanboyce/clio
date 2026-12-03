<template>
  <div class="space-y-5" data-testid="source-links">
    <!-- Front matter: what the document says about itself -->
    <section v-if="propertyRows.length" class="space-y-1.5" data-testid="source-properties">
      <h4 class="text-xs font-semibold uppercase tracking-wide text-base-content/55">Details</h4>
      <dl class="grid grid-cols-[auto_minmax(0,1fr)] gap-x-3 gap-y-1 text-sm">
        <template v-for="row in propertyRows" :key="row.key">
          <dt class="text-base-content/55">{{ row.label }}</dt>
          <dd class="min-w-0">
            <template v-for="(value, i) in row.values" :key="value">
              <span v-if="i" class="text-base-content/40">, </span>
              <button
                v-if="linkedValue(row.key, value)"
                class="link link-hover text-left"
                @click="$emit('open', linkedValue(row.key, value))"
              >{{ shown(value) }}</button>
              <span v-else>{{ shown(value) }}</span>
            </template>
          </dd>
        </template>
      </dl>
    </section>

    <!-- Links this source writes, grouped by what they say -->
    <section v-if="groups.length || missing.length" class="space-y-2" data-testid="source-links-to">
      <h4 class="text-xs font-semibold uppercase tracking-wide text-base-content/55">
        Links to <span class="font-normal tabular-nums">({{ linkedCount }})</span>
      </h4>
      <div v-for="group in groups" :key="group.says" class="text-sm">
        <div class="text-xs text-base-content/55 first-letter:uppercase">{{ group.says }}</div>
        <ul class="mt-0.5 space-y-0.5">
          <li v-for="item in group.items" :key="item.key" class="flex items-baseline gap-2 min-w-0">
            <button v-if="item.document_id" class="link link-hover text-left truncate" :title="item.filename" @click="$emit('open', item.document_id)">{{ item.title }}</button>
            <span v-else class="truncate text-base-content/70" :title="`Not in this collection: ${item.target}`">{{ item.title }}</span>
            <span v-if="!item.document_id" class="text-xs text-base-content/45 shrink-0">not in this collection</span>
          </li>
        </ul>
      </div>
      <div v-if="missing.length" class="notice notice-warning text-xs" data-testid="source-missing-files">
        <p class="font-medium">{{ missing.length === 1 ? 'A link names a file that is not in this collection' : `${missing.length} links name files that are not in this collection` }}</p>
        <ul class="mt-1 space-y-0.5">
          <li v-for="link in missing" :key="link.id">
            <span class="font-mono">{{ link.target }}</span>
            <span v-if="link.label && link.label !== link.target" class="text-base-content/60"> (“{{ link.label }}”)</span>
            <span v-if="link.page" class="text-base-content/50"> · section {{ link.page }}</span>
          </li>
        </ul>
      </div>
    </section>

    <section v-if="backlinks.length" class="space-y-1.5" data-testid="source-linked-from">
      <h4 class="text-xs font-semibold uppercase tracking-wide text-base-content/55">
        Linked from <span class="font-normal tabular-nums">({{ backlinks.length }})</span>
      </h4>
      <ul class="space-y-0.5 text-sm">
        <li v-for="item in backlinks" :key="item.document_id" class="flex items-baseline gap-2 min-w-0">
          <button class="link link-hover text-left truncate" :title="item.filename" @click="$emit('open', item.document_id)">{{ item.title }}</button>
          <span class="text-xs text-base-content/50 shrink-0">{{ item.says.join(', ') }}</span>
        </li>
      </ul>
    </section>

    <p v-if="empty" class="text-xs text-base-content/50" data-testid="source-no-links">
      No links to other sources, and nothing links here.
    </p>
  </div>
</template>

<script setup>
import { computed } from 'vue'
import { propertyLabel, visibleProperties } from '../utils/researchApi.js'

const props = defineProps({
  paper: { type: Object, required: true },
  // Say so when a document links nowhere; papers usually do not, and need no line.
  showEmpty: { type: Boolean, default: false },
})
defineEmits(['open'])

const linksTo = computed(() => props.paper.links_to || [])

const propertyRows = computed(() => visibleProperties(props.paper.properties).map(([key, value]) => ({
  key, label: propertyLabel(key), values: Array.isArray(value) ? value : [value],
})))

// A front-matter value that names a document of the collection opens it.
function linkedValue(key, value) {
  const hit = linksTo.value.find(l => l.kind === 'property' && l.relation === key && l.target === value && l.document_id)
  return hit ? hit.document_id : null
}

// "[[Head of Security]]" in front matter reads as the name it links.
const shown = (value) => String(value).replace(/^\[\[([^\]|#]*)(?:[#|][^\]]*)?\]\]$/, '$1')

const missing = computed(() => linksTo.value.filter(l => l.missing_file))

// One line per target in each group: "reports to: Director of Engineering".
const groups = computed(() => {
  const bySays = new Map()
  for (const link of linksTo.value) {
    if (link.missing_file) continue
    const key = link.document_id || `?${link.target}`
    const says = link.says || 'links to'
    if (!bySays.has(says)) bySays.set(says, new Map())
    const items = bySays.get(says)
    if (!items.has(key)) {
      items.set(key, { key, document_id: link.document_id, filename: link.filename, target: link.target,
        title: link.title || link.label || link.target.replace(/^\[\[|\]\]$/g, '') })
    }
  }
  // Relations from the front matter first, then plain links.
  return [...bySays.entries()]
    .sort(([a], [b]) => (a === 'links to') - (b === 'links to') || a.localeCompare(b))
    .map(([says, items]) => ({ says, items: [...items.values()] }))
})
const linkedCount = computed(() => new Set(linksTo.value.map(l => l.document_id || `?${l.target}`)).size)

const backlinks = computed(() => {
  const byDoc = new Map()
  for (const link of props.paper.linked_from_list || []) {
    const item = byDoc.get(link.document_id) || { document_id: link.document_id, title: link.title || link.filename, filename: link.filename, says: [] }
    if (!item.says.includes(link.says)) item.says.push(link.says)
    byDoc.set(link.document_id, item)
  }
  return [...byDoc.values()].sort((a, b) => String(a.title).localeCompare(String(b.title)))
})

const empty = computed(() => props.showEmpty && !propertyRows.value.length && !linksTo.value.length && !backlinks.value.length)
</script>
