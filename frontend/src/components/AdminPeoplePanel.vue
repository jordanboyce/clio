<template>
  <!-- Who uses this deployment, and what happens to their work when they leave. -->
  <section aria-labelledby="admin-people">
    <div class="flex items-center justify-between mb-3 gap-2 flex-wrap">
      <h2 id="admin-people" class="text-sm font-semibold uppercase tracking-wider text-base-content/60">People</h2>
      <input
        v-if="people.length > 6"
        v-model="filter"
        class="input input-bordered input-xs w-48"
        placeholder="Filter by name"
        aria-label="Filter people by name"
      />
    </div>
    <p class="text-[11px] text-base-content/50 mb-3">
      Everyone who has signed in, owns a collection or holds an agent token. When someone leaves, offboard them: they
      can no longer sign in, their agent tokens stop, and their collections go to whoever you name.
      <template v-if="canTransfer">Nobody but its owner can open a private collection, so one left with a leaver is out of everyone's reach until you give it to someone.</template>
    </p>
    <div v-if="error" class="alert alert-error py-2 text-sm" role="alert">{{ error }}</div>
    <div v-else-if="people.length === 0" class="text-xs text-base-content/45">
      Nobody is listed yet. People appear here once they sign in through your identity provider.
    </div>
    <div v-else class="rounded-lg border border-base-300/60 bg-base-100 overflow-x-auto">
      <table class="table table-xs" aria-label="People">
        <thead>
          <tr>
            <th>Person</th>
            <th>Last seen</th>
            <th>Collections</th>
            <th class="text-right">Agent tokens</th>
            <th>Groups</th>
            <th><span class="sr-only">Actions</span></th>
          </tr>
        </thead>
        <tbody>
          <template v-for="p in shown" :key="p.identity">
            <tr>
              <td class="max-w-[30ch]">
                <span class="truncate inline-block max-w-full align-bottom" :title="p.identity">{{ p.identity }}</span>
                <span v-if="isMe(p)" class="badge badge-xs badge-ghost ml-1">You</span>
                <span v-if="p.admin" class="badge badge-xs badge-ghost ml-1">Admin</span>
                <span v-if="p.suspended" class="badge badge-xs badge-warning ml-1" :title="suspendedTitle(p)">Suspended</span>
              </td>
              <td class="whitespace-nowrap" :title="p.last_seen_at || ''">{{ p.last_seen_at ? formatDay(p.last_seen_at) : 'Never' }}</td>
              <td class="whitespace-nowrap">
                <button
                  v-if="p.collection_count"
                  class="link link-hover"
                  :aria-expanded="open === p.identity"
                  :aria-label="`${p.collection_count} ${plural(p.collection_count, 'collection')} of ${p.identity}`"
                  @click="toggle(p, 'list')"
                >{{ p.collection_count }} · {{ formatBytes(p.storage_bytes) }}</button>
                <span v-else class="text-base-content/45">None</span>
              </td>
              <td class="text-right tabular-nums">{{ p.token_count || '' }}</td>
              <td class="max-w-[24ch] truncate" :title="p.groups.join(', ')">
                <template v-if="p.groups.length">{{ p.groups.length }}<span class="text-base-content/45"> · {{ p.groups.slice(0, 2).join(', ') }}<template v-if="p.groups.length > 2">…</template></span></template>
              </td>
              <td class="text-right whitespace-nowrap">
                <template v-if="p.suspended">
                  <button
                    v-if="p.collection_count && canTransfer"
                    class="btn btn-ghost btn-xs"
                    :aria-label="`Give the collections of ${p.identity} to someone`"
                    @click="toggle(p, 'give')"
                  >Give collections…</button>
                  <button class="btn btn-ghost btn-xs" :aria-label="`Reinstate ${p.identity}`" @click="reinstate(p)">Reinstate</button>
                </template>
                <button v-else-if="!isMe(p)" class="btn btn-ghost btn-xs text-error" :aria-label="`Offboard ${p.identity}`" @click="toggle(p, 'offboard')">
                  Offboard…
                </button>
              </td>
            </tr>
            <tr v-if="open === p.identity">
              <td colspan="6" class="bg-base-200/40">
                <div class="py-2 space-y-3">
                  <ul v-if="p.collections.length" class="space-y-0.5" :aria-label="`Collections of ${p.identity}`">
                    <li v-for="c in p.collections" :key="c.id" class="flex items-center gap-2">
                      <span class="truncate max-w-[40ch]" :title="c.name">{{ c.name }}</span>
                      <span v-if="c.sensitivity && c.sensitivity !== 'internal'" class="badge badge-xs badge-ghost">{{ c.sensitivity }}</span>
                      <span v-if="c.published" class="badge badge-xs badge-ghost">Published</span>
                      <span class="text-base-content/50 tabular-nums">
                        {{ formatNum(c.document_count) }} {{ plural(c.document_count, 'source') }} · {{ formatBytes(c.storage_bytes) }}
                      </span>
                    </li>
                  </ul>

                  <form v-if="mode !== 'list'" class="space-y-2" @submit.prevent="mode === 'offboard' ? offboard(p) : give(p)">
                    <p v-if="mode === 'offboard'" class="text-xs text-base-content/70">
                      {{ p.identity }} will no longer be able to sign in{{ p.token_count ? `, and their ${p.token_count} agent ${plural(p.token_count, 'token')} will stop working` : '' }}.
                      You can reinstate them later; revoked tokens stay revoked.
                    </p>
                    <div v-if="p.collection_count && canTransfer" class="flex flex-wrap items-center gap-2">
                      <label class="text-xs" :for="`give-${p.identity}`">
                        Give their {{ p.collection_count }} {{ plural(p.collection_count, 'collection') }} to
                      </label>
                      <input
                        :id="`give-${p.identity}`"
                        v-model="giveTo"
                        class="input input-bordered input-xs w-64"
                        placeholder="someone who has signed in"
                        :list="`people-for-${p.identity}`"
                        autocomplete="off"
                      />
                      <datalist :id="`people-for-${p.identity}`">
                        <option v-for="o in recipientsFor(p)" :key="o" :value="o"></option>
                      </datalist>
                    </div>
                    <p v-if="mode === 'offboard' && p.collection_count && canTransfer && !giveTo.trim()" class="text-[11px] text-base-content/50">
                      Leave it empty to decide later. Until then nobody can open them.
                    </p>
                    <div v-if="mode === 'offboard'" class="flex flex-wrap items-center gap-2">
                      <label class="text-xs" :for="`reason-${p.identity}`">Reason</label>
                      <input :id="`reason-${p.identity}`" v-model="reason" class="input input-bordered input-xs w-64" placeholder="for the audit trail" maxlength="1000" />
                    </div>
                    <div v-if="formError" class="text-xs text-error" role="alert">{{ formError }}</div>
                    <div class="flex gap-2">
                      <button v-if="mode === 'offboard'" type="submit" class="btn btn-xs btn-error" :disabled="busy">Offboard</button>
                      <button v-else type="submit" class="btn btn-xs btn-primary" :disabled="busy || !giveTo.trim()">Give</button>
                      <button type="button" class="btn btn-xs btn-ghost" @click="close">Cancel</button>
                    </div>
                  </form>
                </div>
              </td>
            </tr>
          </template>
        </tbody>
      </table>
    </div>
  </section>
</template>

<script setup>
import { computed, onMounted, ref } from 'vue'
import http from '../utils/http'
import { formatBytes } from '../utils/format'
import { useUiStore } from '../stores/uiStore'
import { useUserStore } from '../stores/userStore'

const emit = defineEmits(['changed'])
const ui = useUiStore()
const me = useUserStore()
// The server refuses an admin offboarding themselves, so the button is not offered.
const isMe = (p) => !!me.userId && p.identity.toLowerCase() === me.userId.toLowerCase()

const people = ref([])
const canTransfer = ref(false)
const error = ref('')
const filter = ref('')

// One row is open at a time: its collections ('list'), the offboard form or the give form.
const open = ref('')
const mode = ref('list')
const giveTo = ref('')
const reason = ref('')
const formError = ref('')
const busy = ref(false)

const shown = computed(() => {
  const wanted = filter.value.trim().toLowerCase()
  if (!wanted) return people.value
  return people.value.filter((p) => p.identity.toLowerCase().includes(wanted))
})

const formatNum = (n) => Number(n || 0).toLocaleString()
const formatDay = (iso) => {
  try { return new Date(iso).toLocaleDateString() } catch { return iso }
}
const plural = (n, word) => (Number(n) === 1 ? word : `${word}s`)

function suspendedTitle(p) {
  const parts = []
  if (p.suspended_at) parts.push(`Suspended ${formatDay(p.suspended_at)}`)
  if (p.suspended_by) parts.push(`by ${p.suspended_by}`)
  if (p.suspended_reason) parts.push(`: ${p.suspended_reason}`)
  return parts.join(' ')
}

// Who a collection can go to: anyone else who has signed in and still can.
const recipientsFor = (p) => people.value
  .filter((o) => o.identity !== p.identity && !o.suspended && o.last_seen_at)
  .map((o) => o.identity)

function close() {
  open.value = ''
  mode.value = 'list'
  giveTo.value = ''
  reason.value = ''
  formError.value = ''
}

function toggle(p, wanted) {
  if (open.value === p.identity && mode.value === wanted) return close()
  close()
  open.value = p.identity
  mode.value = wanted
}

async function load() {
  error.value = ''
  try {
    const { data } = await http.get('/api/admin/people')
    people.value = (data.people || []).map((p) => ({ ...p, groups: p.groups || [], collections: p.collections || [] }))
    canTransfer.value = !!data.can_transfer
  } catch (err) {
    error.value = err.message || 'Could not load the people on this deployment'
  }
}

const person = (identity) => `/api/admin/people/${encodeURIComponent(identity)}`

async function finish(message) {
  ui.notify(message, 'success')
  close()
  await load()
  emit('changed')
}

async function offboard(p) {
  busy.value = true
  formError.value = ''
  try {
    const to = giveTo.value.trim()
    const { data } = await http.post(`${person(p.identity)}/offboard`, { transfer_to: to || null, reason: reason.value })
    const parts = [`${data.tokens_revoked} ${plural(data.tokens_revoked, 'token')} revoked`]
    if (data.transferred.length) {
      parts.push(`${data.transferred.length} ${plural(data.transferred.length, 'collection')} given to ${data.transferred_to}`)
    } else if (data.collections_left.length) {
      parts.push(`${data.collections_left.length} ${plural(data.collections_left.length, 'collection')} still to give to someone`)
    }
    await finish(`Offboarded ${p.identity}: ${parts.join(', ')}.`)
  } catch (err) {
    formError.value = err.message || 'Could not offboard them'
  } finally {
    busy.value = false
  }
}

async function give(p) {
  busy.value = true
  formError.value = ''
  try {
    const { data } = await http.post(`${person(p.identity)}/transfer`, { to: giveTo.value.trim() })
    const n = data.transferred.length
    await finish(`Gave ${n} ${plural(n, 'collection')} of ${p.identity} to ${data.transferred_to}.`)
  } catch (err) {
    formError.value = err.message || 'Could not give their collections to that person'
  } finally {
    busy.value = false
  }
}

async function reinstate(p) {
  try {
    await http.post(`/api/admin/users/${encodeURIComponent(p.identity)}/reinstate`)
    await finish(`${p.identity} can sign in again.`)
  } catch (err) {
    ui.toastError(err, 'Could not reinstate them')
  }
}

onMounted(load)
defineExpose({ load })
</script>
