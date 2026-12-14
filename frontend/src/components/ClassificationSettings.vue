<template>
  <section aria-labelledby="admin-classification" data-testid="classification-settings">
    <h2 id="admin-classification" class="text-sm font-semibold uppercase tracking-wider text-base-content/60 mb-3">Classification</h2>
    <div class="rounded-lg border border-base-300/60 bg-base-100 p-4 space-y-4">
      <p class="text-xs text-base-content/65 leading-relaxed max-w-[75ch]">
        Markings people can put on a collection or on a single source. One that is
        <span class="font-medium">local only</span> keeps the data on this server: no hosted AI model or
        embedding service, no MCP client or registered app, no catalogue lookup, email or webhook is given
        it. For static website exports, each local-only marking chooses whether to block the whole collection,
        omit marked sources silently, or allow an approved collection-level disclosure notice while withholding
        the controlled sources.
      </p>

      <p v-if="locked" class="alert alert-info py-2 text-xs" role="note" data-testid="classification-locked">
        Classification markings, internal hosts, and blocked export terms are locked by deployment policy
        (<code>DATA_CLASSIFICATIONS_LOCKED</code>) and cannot be changed here.
      </p>

      <ul class="space-y-2">
        <li v-for="(m, i) in markings" :key="i" class="flex flex-wrap items-center gap-2" data-testid="classification-row">
          <input v-model.trim="m.label" class="input input-bordered input-sm w-40" placeholder="Name" :disabled="locked" :aria-label="`Marking ${i + 1} name`" />
          <input v-model.trim="m.description" class="input input-bordered input-sm flex-1 min-w-36" placeholder="What it covers (optional)" :disabled="locked" :aria-label="`Marking ${i + 1} description`" />
          <label class="flex items-center gap-1.5 text-xs cursor-pointer">
            <input v-model="m.local_only" type="checkbox" class="checkbox checkbox-sm" :disabled="locked" />
            Local only
          </label>
          <select
            v-model="m.export_policy"
            class="select select-bordered select-sm w-44"
            :disabled="locked || !m.local_only"
            :aria-label="`Marking ${i + 1} web export policy`"
            data-testid="classification-export-policy"
          >
            <option value="deny_collection">Block whole export</option>
            <option value="collection_notice">Collection notice only</option>
            <option value="omit_silent">Omit silently</option>
          </select>
          <button type="button" class="btn btn-ghost btn-xs" :disabled="locked" :aria-label="`Remove ${m.label || 'marking'}`" @click="markings.splice(i, 1)">
            <Trash2 :size="12" aria-hidden="true" />
          </button>
        </li>
      </ul>
      <button
        type="button"
        class="btn btn-xs btn-outline"
        :disabled="locked"
        data-testid="classification-add"
        @click="markings.push({ label: '', description: '', local_only: true, export_policy: 'collection_notice' })"
      >
        Add a marking
      </button>
      <p class="text-xs text-base-content/55 max-w-[75ch]">
        Removing a marking does not release what carries it: data marked with a name that is no longer here
        stays local only and blocks website export until someone changes its marking.
      </p>

      <div class="form-control max-w-xl">
        <label class="label pb-1" for="controlled-hosts"><span class="label-text font-medium">Servers that count as inside</span></label>
        <input id="controlled-hosts" v-model.trim="hosts" class="input input-bordered input-sm font-mono" :disabled="locked" placeholder="llm.corp.example, *.corp.example" data-testid="classification-hosts" />
        <p class="text-xs text-base-content/55 mt-1">
          A model or embedding server on your own network that is reached by name. Loopback, private
          addresses written as numbers and single-word names already count. A name is never looked up to
          decide.
        </p>
      </div>

      <div class="form-control max-w-xl">
        <label class="label pb-1" for="export-deny-terms"><span class="label-text font-medium">Blocked export terms (spill scanner)</span></label>
        <textarea
          id="export-deny-terms"
          v-model="denyTerms"
          rows="2"
          class="textarea textarea-bordered textarea-sm font-mono text-xs"
          :disabled="locked"
          placeholder="Project codenames, partner names, contract numbers (comma or newline separated)"
          data-testid="classification-deny-terms"
        />
        <p class="text-xs text-base-content/55 mt-1">
          Checked locally before any static web export or disclosure notice approval. If any term (or a
          formal OUO/CUI/ITAR/NOFORN banner) appears in exported text, the export is refused.
        </p>
      </div>

      <label class="flex items-start gap-2.5 text-xs cursor-pointer max-w-xl">
        <input v-model="requireTwoPerson" type="checkbox" class="checkbox checkbox-sm mt-0.5" data-testid="classification-two-person" />
        <span>
          <span class="font-medium block text-base-content">Require two-person review for disclosure notices</span>
          <span class="text-base-content/60">
            When multi-user sign-in is configured, a different reviewer must approve a collection's
            disclosure notice. On a solo PC with no identity provider, single-person self-review still applies.
          </span>
        </span>
      </label>

      <p v-if="embeddingExternal" class="alert alert-warning py-2 text-xs" role="note">
        This server embeds with a provider outside the network. Collections that hold local-only data are
        indexed and searched by keyword only, and text indexed before it was marked has already been sent.
      </p>

      <div class="flex items-center justify-end gap-2">
        <span v-if="error" class="text-xs text-error" role="alert">
          {{ error }}
          <button v-if="!loaded" type="button" class="link" data-testid="classification-retry" @click="load">Try again</button>
        </span>
        <span v-if="saved" class="text-xs text-success" role="status">Saved</span>
        <button class="btn btn-sm btn-primary" :disabled="saving || !loaded" data-testid="classification-save" @click="save">
          <span v-if="saving" class="loading loading-spinner loading-xs"></span>
          Save classification settings
        </button>
      </div>
    </div>
  </section>
</template>

<script setup>
import { onMounted, ref } from 'vue'
import { Trash2 } from 'lucide-vue-next'
import http from '../utils/http'
import { useUserStore } from '../stores/userStore'

const userStore = useUserStore()
const markings = ref([])
const hosts = ref('')
const denyTerms = ref('')
const requireTwoPerson = ref(false)
const locked = ref(false)
const embeddingExternal = ref(false)
const saving = ref(false)
const saved = ref(false)
const error = ref('')
// Set once the server's list has been read. Before that the list here is
// empty, and saving it would delete every marking, and with them the rule
// that keeps local-only data on this network.
const loaded = ref(false)

function apply(data) {
  markings.value = (data.data_classifications || []).map((m) => ({
    ...m,
    export_policy: m.export_policy || 'deny_collection',
  }))
  hosts.value = data.controlled_data_hosts || ''
  denyTerms.value = data.export_deny_terms || ''
  requireTwoPerson.value = Boolean(data.export_require_two_person_review)
  locked.value = Boolean(data.data_classifications_locked)
}

async function load() {
  error.value = ''
  try {
    const { data } = await http.get('/api/config')
    apply(data || {})
    embeddingExternal.value = userStore.embeddingExternal
    loaded.value = true
  } catch {
    error.value = 'Could not read the classification settings, so they cannot be changed yet.'
  }
}

async function save() {
  if (!loaded.value) return
  saving.value = true
  saved.value = false
  error.value = ''
  try {
    const payload = locked.value
      ? { export_require_two_person_review: requireTwoPerson.value }
      : {
          data_classifications: markings.value.filter((m) => m.label),
          controlled_data_hosts: hosts.value,
          export_deny_terms: denyTerms.value,
          export_require_two_person_review: requireTwoPerson.value,
        }
    await http.post('/api/config', payload)
    const { data } = await http.get('/api/config')
    apply(data || {})
    // Every picker and badge reads the list from the user store.
    await userStore.loadCurrentUser()
    embeddingExternal.value = userStore.embeddingExternal
    saved.value = true
    setTimeout(() => { saved.value = false }, 2500)
  } catch (err) {
    error.value = err?.message || 'Could not save.'
  } finally {
    saving.value = false
  }
}

onMounted(load)
</script>
