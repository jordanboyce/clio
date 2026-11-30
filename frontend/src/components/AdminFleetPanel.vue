<template>
  <div class="space-y-8">
    <!-- Every personal agent token on the deployment, whoever minted it. -->
    <section aria-labelledby="admin-tokens">
      <div class="flex items-center justify-between mb-3 gap-2 flex-wrap">
        <h2 id="admin-tokens" class="text-sm font-semibold uppercase tracking-wider text-base-content/60">Agent tokens</h2>
        <input
          v-if="tokens.length > 6"
          v-model="tokenFilter"
          class="input input-bordered input-xs w-48"
          placeholder="Filter by person or name"
          aria-label="Filter tokens by person or name"
        />
      </div>
      <p class="text-[11px] text-base-content/50 mb-3">
        Every personal token people have made in Connect for their agents. A token is never stored, so only its
        first characters show. Revoking one stops it at once; its owner makes a new one if they still need it.
      </p>
      <div v-if="tokensError" class="alert alert-error py-2 text-sm" role="alert">{{ tokensError }}</div>
      <div v-else-if="tokens.length === 0" class="text-xs text-base-content/45">Nobody has an agent token.</div>
      <div v-else class="rounded-lg border border-base-300/60 bg-base-100 overflow-x-auto">
        <table class="table table-xs" aria-label="Agent tokens">
          <thead>
            <tr>
              <th>Person</th>
              <th>Name</th>
              <th>May</th>
              <th>Reaches</th>
              <th>Last used</th>
              <th>Expires</th>
              <th><span class="sr-only">Actions</span></th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="t in shownTokens" :key="t.id">
              <td class="max-w-[22ch] truncate" :title="t.user_id || ''">{{ t.user_id || 'Shared sign-in' }}</td>
              <td class="max-w-[20ch] truncate" :title="`${t.name} (${t.token_prefix}…)`">{{ t.name }}</td>
              <td class="whitespace-nowrap">
                {{ t.can_write ? 'Read and write' : 'Read' }}<span v-if="t.can_overwrite_uploads">, replace uploads</span>
              </td>
              <td class="whitespace-nowrap">{{ reach(t) }}</td>
              <td class="whitespace-nowrap">
                {{ t.last_used_at ? formatDay(t.last_used_at) : 'Never' }}
                <span v-if="t.use_count" class="text-base-content/45">· {{ formatNum(t.use_count) }} calls</span>
              </td>
              <td class="whitespace-nowrap">
                <span v-if="t.expired" class="badge badge-xs badge-ghost">Expired</span>
                <template v-else>{{ t.expires_at ? formatDay(t.expires_at) : 'Never' }}</template>
                <span
                  v-if="t.exceeds_max_lifetime && !t.expired"
                  class="badge badge-xs badge-warning ml-1"
                  :title="`Made before the ${maxDays}-day limit, with a longer life than it allows`"
                >Over the limit</span>
              </td>
              <td class="text-right">
                <button class="btn btn-ghost btn-xs text-error" :aria-label="`Revoke ${t.name} of ${t.user_id || 'the shared sign-in'}`" @click="revoke(t)">
                  Revoke
                </button>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </section>

    <!-- What each collection holds, largest first. -->
    <section aria-labelledby="admin-storage">
      <h2 id="admin-storage" class="text-sm font-semibold uppercase tracking-wider text-base-content/60 mb-3">Storage</h2>
      <div v-if="storageError" class="alert alert-error py-2 text-sm" role="alert">{{ storageError }}</div>
      <template v-else>
        <p class="text-sm text-base-content/70 mb-3">
          {{ storageSummary }}
          <span v-if="lowDisk" class="text-warning">
            That is below the {{ formatBytes(storage.min_free_bytes) }} that adding sources needs.
          </span>
        </p>
        <div class="rounded-lg border border-base-300/60 bg-base-100 overflow-x-auto max-h-80 overflow-y-auto">
          <table class="table table-xs" aria-label="Storage by collection">
            <thead>
              <tr>
                <th>Collection</th>
                <th>Owner</th>
                <th class="text-right">Sources</th>
                <th class="text-right">Size</th>
                <th v-if="storage.collection_limit_bytes" class="w-40">Of its limit</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="c in storage.collections" :key="c.id">
                <td class="max-w-[28ch] truncate" :title="c.name">{{ c.name }}</td>
                <td class="max-w-[24ch] truncate" :title="c.owner_id || ''">{{ c.team ? 'Team' : c.owner_id }}</td>
                <td class="text-right tabular-nums">{{ formatNum(c.document_count) }}</td>
                <td class="text-right tabular-nums whitespace-nowrap">{{ formatBytes(c.storage_bytes) }}</td>
                <td v-if="storage.collection_limit_bytes">
                  <div class="flex items-center gap-2">
                    <progress
                      class="progress w-24"
                      :class="c.storage_percent >= 90 ? 'progress-warning' : 'progress-primary'"
                      :value="c.storage_percent"
                      max="100"
                      :aria-label="`${c.name}: ${c.storage_percent}% of its limit`"
                    ></progress>
                    <span class="tabular-nums text-base-content/60">{{ c.storage_percent }}%</span>
                  </div>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
      </template>
    </section>
  </div>
</template>

<script setup>
import { computed, onMounted, ref } from 'vue'
import http from '../utils/http'
import { formatBytes } from '../utils/format'
import { useUiStore } from '../stores/uiStore'

const ui = useUiStore()

const tokens = ref([])
const maxDays = ref(0)
const tokensError = ref('')
const tokenFilter = ref('')
const storage = ref({ collections: [] })
const storageError = ref('')

const shownTokens = computed(() => {
  const wanted = tokenFilter.value.trim().toLowerCase()
  if (!wanted) return tokens.value
  return tokens.value.filter((t) => `${t.user_id || ''} ${t.name || ''}`.toLowerCase().includes(wanted))
})

const lowDisk = computed(() => {
  const s = storage.value
  return s.free_disk_bytes != null && s.min_free_bytes > 0 && s.free_disk_bytes < s.min_free_bytes
})

// One string, so the sentences keep the spaces between them.
const storageSummary = computed(() => {
  const s = storage.value
  const count = s.collections.length
  const parts = [`${formatBytes(s.total_bytes || 0)} of sources in ${count} ${count === 1 ? 'collection' : 'collections'}.`]
  parts.push(s.collection_limit_bytes
    ? `Each may hold ${formatBytes(s.collection_limit_bytes)}.`
    : 'No limit per collection is set.')
  if (s.free_disk_bytes != null) parts.push(`${formatBytes(s.free_disk_bytes)} is free on the data volume.`)
  return parts.join(' ')
})

const formatNum = (n) => Number(n || 0).toLocaleString()
const formatDay = (iso) => {
  try { return new Date(iso).toLocaleDateString() } catch { return iso }
}

// What the token can open: everything its owner can, or only the collections it names.
function reach(token) {
  const scope = token.collection_scope || []
  if (!scope.length) return 'All of theirs'
  const n = `${scope.length} ${scope.length === 1 ? 'collection' : 'collections'}`
  return token.allowlist ? `Only ${n}` : `Theirs, and ${n} named`
}

async function loadTokens() {
  tokensError.value = ''
  try {
    const { data } = await http.get('/api/admin/mcp-tokens')
    tokens.value = data.tokens || []
    maxDays.value = data.max_days || 0
  } catch (err) {
    tokensError.value = err.message || 'Could not load the tokens'
  }
}

async function loadStorage() {
  storageError.value = ''
  try {
    const { data } = await http.get('/api/admin/storage')
    storage.value = { ...data, collections: data.collections || [] }
  } catch (err) {
    storageError.value = err.message || 'Could not load storage'
  }
}

async function revoke(token) {
  const whose = token.user_id || 'the shared sign-in'
  const yes = await ui.confirm({
    title: `Revoke "${token.name}"?`,
    message: `The agent using this token of ${whose} stops working at once. This cannot be undone.`,
    confirmLabel: 'Revoke',
    danger: true,
  })
  if (!yes) return
  try {
    await http.delete(`/api/admin/mcp-tokens/${encodeURIComponent(token.id)}`)
    ui.notify(`Revoked "${token.name}" of ${whose}.`, 'success')
    await loadTokens()
  } catch (err) {
    ui.toastError(err, 'Could not revoke that token')
  }
}

const load = () => Promise.all([loadTokens(), loadStorage()])
onMounted(load)
defineExpose({ load })
</script>
