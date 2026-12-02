<template>
  <dialog :ref="modal.dialogRef" class="modal" aria-labelledby="export-collection-title" @close="modal.onClosed">
    <div class="modal-box" :class="mode === 'site' ? 'max-w-lg' : 'max-w-md'">
      <h3 id="export-collection-title" class="font-bold text-lg">Export {{ target?.name }}</h3>
      <div role="tablist" aria-label="What the export is for" class="tabs tabs-border tabs-sm mt-2">
        <button role="tab" class="tab" :class="{ 'tab-active': mode === 'bundle' }" :aria-selected="mode === 'bundle'" @click="setMode('bundle')">For another Clio</button>
        <button role="tab" class="tab" :class="{ 'tab-active': mode === 'site' }" :aria-selected="mode === 'site'" @click="setMode('site')">For a website</button>
      </div>
      <p v-if="mode === 'bundle'" class="text-sm text-base-content/70 mt-3 mb-4">
        One <code>.clio.zip</code> another Clio can import. Everything already read and indexed travels with it,
        so nothing is scanned or OCR'd again.
      </p>
      <p v-else class="text-sm text-base-content/70 mt-3 mb-4">
        Files a website can search with no server behind it, to put into the site's own pages or serve as a
        ready-made search page. Each result can link to the page its source is on.
      </p>

      <template v-if="mode === 'site'">
        <div v-if="siteLoading" class="py-6 text-center"><span class="loading loading-spinner loading-sm"></span></div>
        <div role="alert" v-else-if="siteError" class="alert alert-error text-sm">{{ siteError }}</div>
        <div v-else-if="site" class="space-y-3">
          <ModelFact :embedding="site.embedding">
            <div class="text-xs text-base-content/60 mt-1.5">
              {{ site.documents }} source{{ site.documents === 1 ? '' : 's' }} ·
              {{ site.passages.toLocaleString() }} passages
              <span v-if="site.held_excluded"> · {{ site.held_excluded }} held source{{ site.held_excluded === 1 ? '' : 's' }} left out</span>
              <span v-if="site.not_public_excluded"> · {{ site.not_public_excluded }} not labelled Public left out</span>
            </div>
          </ModelFact>

          <div v-for="blocker in site.blockers" :key="blocker.code" class="alert alert-warning text-sm items-start" role="alert">
            <span>{{ blocker.message }}</span>
          </div>

          <template v-if="site.ready">
            <p v-if="site.search === 'keywords'" class="text-xs text-base-content/70 rounded-box bg-base-200 p-2.5" data-testid="keyword-search">
              {{ site.keywords_reason }}
              About {{ formatBytes(site.passages_bytes) }} of text<span v-if="site.passage_files > 1"> in {{ site.passage_files }} files</span>.
            </p>
            <p v-else class="text-xs text-base-content/65">
              The site must embed each query in the browser with <code>{{ site.browser_model }}</code>. The manifest
              says so, and carries a check that turns search by meaning off for any other model.
              About {{ formatBytes(site.passages_bytes) }} of text<span v-if="site.passage_files > 1"> in {{ site.passage_files }} files</span>
              and {{ formatBytes(site.vectors_bytes) }} of vectors.
            </p>

            <details class="rounded-box border border-base-300 text-sm" data-testid="result-links" @toggle="loadAddresses">
              <summary class="cursor-pointer px-3 py-2">
                <span class="font-medium">Where results link</span>
                <span class="text-base-content/60"> · {{ linkSummary }}</span>
              </summary>
              <div class="px-3 pb-3 space-y-2.5">
                <p class="text-xs text-base-content/60">
                  A result opens its source on your website: a PDF at the page, a web page at the passage. Sources
                  added by link, and files synced from a public repository, already know where they are.
                </p>
                <label class="block">
                  <span class="text-xs font-medium">Where the site keeps its copies of the files</span>
                  <input
                    v-model="baseUrl"
                    name="files-base-url"
                    type="text"
                    inputmode="url"
                    class="input input-sm w-full mt-1"
                    placeholder="https://www.example.org/files/handbook/"
                    aria-describedby="files-base-url-hint"
                  />
                  <span id="files-base-url-hint" class="block text-xs text-base-content/60 mt-1">
                    Each file's name is added to it. A path on the site, such as /files/handbook/, works too.
                  </span>
                </label>
                <label class="block">
                  <span class="text-xs font-medium">Where the site will be served</span>
                  <input
                    v-model="siteUrl"
                    name="site-url"
                    type="text"
                    inputmode="url"
                    class="input input-sm w-full mt-1"
                    placeholder="https://www.example.org/handbook/"
                    aria-describedby="site-url-hint"
                  />
                  <span id="site-url-hint" class="block text-xs text-base-content/60 mt-1">
                    The whole address of the folder you upload the export to. Pages to read get a sitemap and
                    canonical links with it.
                  </span>
                </label>
                <div v-if="addressesLoading" class="py-2 text-center"><span class="loading loading-spinner loading-xs"></span></div>
                <ul v-else-if="addresses" class="max-h-48 overflow-y-auto space-y-1.5" aria-label="Each source's address">
                  <li v-for="row in addresses.documents" :key="row.id" class="text-xs">
                    <label class="block">
                      <span class="block truncate" :title="row.name">{{ row.name }}</span>
                      <input
                        v-model="ownUrls[row.id]"
                        type="text"
                        inputmode="url"
                        class="input input-xs w-full"
                        :placeholder="row.from && row.from !== 'own' ? row.url : 'No address'"
                        :aria-label="`Address of ${row.name}`"
                      />
                    </label>
                  </li>
                </ul>
                <p v-if="addressError" class="text-xs text-error" role="alert">{{ addressError }}</p>
                <div class="flex items-center gap-2">
                  <button type="button" class="btn btn-sm" :disabled="addressesSaving || !addressesChanged" @click="saveAddresses">
                    Save addresses
                  </button>
                  <span v-if="addressesSaved" class="text-xs text-success" role="status">Saved</span>
                </div>
              </div>
            </details>

            <details class="rounded-box border border-base-300 text-sm" data-testid="published-answers" @toggle="loadAnswers">
              <summary class="cursor-pointer px-3 py-2">
                <span class="font-medium">Answers written in advance</span>
                <span v-if="answerList" class="text-base-content/60"> · {{ answerList.ready }} ready</span>
              </summary>
              <div class="px-3 pb-3 space-y-2">
                <p class="text-xs text-base-content/60">
                  Published with the export, each one only once someone approves it and it passes the same check as
                  Ask's answers. A visitor whose question is close enough in meaning sees it above the results.
                  Answers are written through the API (POST /api/collections/{id}/export/static/answers).
                </p>
                <div v-if="answersLoading" class="py-2 text-center"><span class="loading loading-spinner loading-xs"></span></div>
                <p v-else-if="answerList && !answerList.answers.length" class="text-xs text-base-content/60">None written yet.</p>
                <ul v-else-if="answerList" class="max-h-56 overflow-y-auto space-y-2" aria-label="Answers to publish">
                  <li v-for="row in answerList.answers" :key="row.id" class="text-xs border-b border-base-200 pb-2">
                    <span class="block font-medium">{{ row.question }}</span>
                    <span class="block text-base-content/70">{{ row.status_text }}</span>
                    <span class="flex gap-2 mt-1">
                      <button
                        type="button"
                        class="btn btn-xs"
                        :disabled="answerBusy === row.id"
                        :aria-label="`${row.approved_at ? 'Take back approval of' : 'Approve'} ${row.question}`"
                        @click="approveAnswer(row, !row.approved_at)"
                      >
                        {{ row.approved_at ? 'Take back approval' : 'Approve' }}
                      </button>
                      <button
                        type="button"
                        class="btn btn-xs btn-ghost"
                        :disabled="answerBusy === row.id"
                        :aria-label="`Remove ${row.question}`"
                        @click="removeAnswer(row)"
                      >
                        Remove
                      </button>
                    </span>
                  </li>
                </ul>
                <p v-if="answerError" class="text-xs text-error" role="alert">{{ answerError }}</p>
              </div>
            </details>

            <label v-if="site.site?.available" class="flex items-start gap-3 cursor-pointer">
              <input v-model="includeModel" name="include-model" type="checkbox" class="checkbox checkbox-sm mt-0.5" />
              <span v-if="site.site.model" class="text-sm">
                Include the model, as a site ready to serve<span class="text-base-content/60"> (about {{ formatBytes(site.site.bytes) }} more)</span>
                <span class="block text-xs text-base-content/60">
                  The page, the search box for your own pages, {{ site.site.model }} and the library that runs it,
                  so the site loads nothing from Hugging Face or a CDN. Works on a network that blocks both.
                </span>
              </span>
              <span v-else class="text-sm">
                As a site ready to serve
                <span class="block text-xs text-base-content/60">
                  The page, the search box for your own pages, and settings for common web servers.
                </span>
              </span>
            </label>
            <p v-else-if="site.site?.reason" class="text-xs text-base-content/60">{{ site.site.reason }}</p>
            <fieldset v-if="dialogAdditions.length" class="rounded-box border border-base-300 px-3 pb-2.5 pt-1" data-testid="additions">
              <legend class="text-sm font-medium px-1">Also include</legend>
              <label
                v-for="addition in dialogAdditions"
                :key="addition.id"
                class="flex items-start gap-3 py-1"
                :class="additionOpen(addition) ? 'cursor-pointer' : 'opacity-70'"
              >
                <input
                  v-model="chosen[addition.id]"
                  :name="`include-${addition.id}`"
                  type="checkbox"
                  class="checkbox checkbox-sm mt-0.5"
                  :disabled="!additionOpen(addition)"
                />
                <span class="text-sm">
                  {{ addition.label }}<span v-if="addition.available" class="text-base-content/60"> (about {{ formatBytes(addition.bytes) }})</span>
                  <span v-if="!addition.available" class="block text-xs text-base-content/60">{{ addition.reason }}</span>
                  <span v-else-if="addition.site_only && !wholeSite" class="block text-xs text-base-content/60">Needs the site ready to serve.</span>
                  <span v-else-if="addition.note" class="block text-xs text-base-content/60">{{ addition.note }}</span>
                </span>
              </label>
            </fieldset>
            <label class="flex items-start gap-3 cursor-pointer">
              <input v-model="confirmPublic" name="confirm-public" type="checkbox" class="checkbox checkbox-sm mt-0.5" />
              <span class="text-sm">
                Everything in this collection is cleared for public release
                <span class="block text-xs text-base-content/60">
                  The text of every passage goes to every visitor, and the vectors give away its gist.
                  This export is recorded in the audit trail.
                </span>
              </span>
            </label>
          </template>
        </div>
      </template>

      <div v-else-if="loading" class="py-6 text-center"><span class="loading loading-spinner loading-sm"></span></div>
      <div role="alert" v-else-if="error" class="alert alert-error text-sm">{{ error }}</div>
      <div v-else-if="preview" class="space-y-3">
        <ModelFact :embedding="preview.embedding">
          <div class="text-xs text-base-content/60 mt-1.5">
            {{ preview.documents }} source{{ preview.documents === 1 ? '' : 's' }} ·
            {{ preview.chunks.toLocaleString() }} passages
            <span v-if="preview.quarantined_excluded"> · {{ preview.quarantined_excluded }} held source{{ preview.quarantined_excluded === 1 ? '' : 's' }} left out</span>
          </div>
        </ModelFact>

        <p class="text-xs text-base-content/65">
          <template v-if="preview.vectors_included">
            The vectors are included for older versions of Clio. A current Clio embeds the text again with its
            own model and never redoes extraction or OCR.
          </template>
          <template v-else>
            The vectors can't be vouched for, so they are left out and the importer embeds the text with its own model.
          </template>
        </p>

        <label class="flex items-start gap-3 cursor-pointer">
          <input v-model="includeSources" type="checkbox" class="checkbox checkbox-sm mt-0.5" />
          <span class="text-sm">
            Include the original files<span v-if="preview.sources_bytes" class="text-base-content/60"> (about {{ formatBytes(preview.sources_bytes) }})</span>
            <span class="block text-xs text-base-content/60">
              Needed to open originals or re-index later. Only share files you have the right to redistribute.
            </span>
          </span>
        </label>
        <!-- What the bundle carries besides text: its markings travel with it. -->
        <div
          v-if="markingLine"
          role="note"
          class="alert text-sm"
          :class="preview.markings.local_only ? 'alert-warning' : ''"
          data-testid="export-markings"
        >
          <span>{{ markingLine }}</span>
        </div>
        <p class="text-xs text-base-content/60">
          The extracted text is readable by anyone you give the file to.
        </p>
      </div>

      <div class="modal-action">
        <button class="btn btn-ghost" @click="modal.close()">Cancel</button>
        <a
          v-if="mode === 'site'"
          class="btn btn-primary"
          :class="{ 'btn-disabled': !siteHref }"
          :aria-disabled="!siteHref"
          :href="siteHref || '#'"
          download
          @click="siteHref ? started() : $event.preventDefault()"
        >
          <Download :size="16" />
          Download
        </a>
        <a
          v-else
          class="btn btn-primary"
          :class="{ 'btn-disabled': !preview }"
          :aria-disabled="!preview"
          :href="href"
          download
          @click="preview ? started() : $event.preventDefault()"
        >
          <Download :size="16" />
          Download
        </a>
      </div>
    </div>
    <form method="dialog" class="modal-backdrop"><button aria-label="Close">close</button></form>
  </dialog>
</template>

<script setup>
import { computed, ref } from 'vue'
import { Download } from 'lucide-vue-next'
import http from '../utils/http'
import { useModal } from '../composables/useModal'
import { formatBytes } from '../utils/format'
import { useUiStore } from '../stores/uiStore'
import ModelFact from './ModelFact.vue'

const ui = useUiStore()
const modal = useModal()
const target = ref(null)
const preview = ref(null)
const loading = ref(false)
const error = ref('')
const includeSources = ref(false)

// "For a website": read only when the tab is opened.
const mode = ref('bundle')
const site = ref(null)
const siteLoading = ref(false)
const siteError = ref('')
const confirmPublic = ref(false)
// On whenever the server can include the model: a site that carries it works
// anywhere, and its visitors' browsers contact no one else.
const includeModel = ref(true)
// Additions to the export, by id (the preview's `additions`).
const chosen = ref({})
const wholeSite = computed(() => Boolean(includeModel.value && site.value?.site?.available))
// Some additions (Markdown for a site generator) are for the command line and HTTP only.
const dialogAdditions = computed(() => (site.value?.additions || []).filter((a) => a.in_dialog !== false))
const additionOpen = (addition) => addition.available && (!addition.site_only || wholeSite.value)
const included = computed(() => dialogAdditions.value
  .filter((a) => chosen.value[a.id] && additionOpen(a)).map((a) => a.id))

// "Where results link": read when opened, saved with one button.
const addresses = ref(null)
const addressesLoading = ref(false)
const addressesSaving = ref(false)
const addressesSaved = ref(false)
const addressError = ref('')
const baseUrl = ref('')
const siteUrl = ref('')
const ownUrls = ref({})

const linkSummary = computed(() => {
  const counts = addresses.value || site.value?.addresses
  if (!counts) return ''
  if (!counts.total) return 'no sources'
  const line = `${counts.with_address} of ${counts.total} source${counts.total === 1 ? '' : 's'} link to a page`
  // The reader is a page in the export, not an address on the web: said apart.
  if (included.value.includes('reader') && counts.with_address < counts.total) {
    return `${line} on the web; the rest to their page in the export`
  }
  return line
})

const addressesChanged = computed(() => {
  if (!addresses.value) return false
  if ((baseUrl.value || '').trim() !== (addresses.value.files_base_url || '')) return true
  if ((siteUrl.value || '').trim() !== (addresses.value.site_url || '')) return true
  return addresses.value.documents.some((row) => (ownUrls.value[row.id] || '').trim() !== (row.own_url || ''))
})

function takeAddresses(data) {
  addresses.value = data
  baseUrl.value = data.files_base_url || ''
  siteUrl.value = data.site_url || ''
  ownUrls.value = Object.fromEntries(data.documents.map((row) => [row.id, row.own_url || '']))
}

async function loadAddresses(event) {
  if (!event?.target?.open || addresses.value || addressesLoading.value || !target.value) return
  const asked = opening
  addressesLoading.value = true
  addressError.value = ''
  try {
    const { data } = await http.get(`/api/collections/${encodeURIComponent(target.value.id)}/export/static/addresses`)
    if (asked === opening) takeAddresses(data)
  } catch (err) {
    if (asked === opening) addressError.value = err?.message || 'Could not read the addresses.'
  } finally {
    if (asked === opening) addressesLoading.value = false
  }
}

async function saveAddresses() {
  const asked = opening
  const id = target.value.id
  addressesSaving.value = true
  addressesSaved.value = false
  addressError.value = ''
  const documents = Object.fromEntries(addresses.value.documents
    .filter((row) => (ownUrls.value[row.id] || '').trim() !== (row.own_url || ''))
    .map((row) => [row.id, (ownUrls.value[row.id] || '').trim() || null]))
  try {
    const { data } = await http.put(`/api/collections/${encodeURIComponent(id)}/export/static/addresses`,
      { files_base_url: (baseUrl.value || '').trim() || null, site_url: (siteUrl.value || '').trim() || null, documents })
    if (asked !== opening) return
    takeAddresses(data)
    await refreshSite()
    if (asked === opening) addressesSaved.value = true
  } catch (err) {
    if (asked === opening) addressError.value = err?.message || 'The addresses were not saved.'
  } finally {
    if (asked === opening) addressesSaving.value = false
  }
}

// "Answers written in advance": read when opened; approve and remove one at a time.
const answerList = ref(null)
const answersLoading = ref(false)
const answerBusy = ref('')
const answerError = ref('')
const answersUrl = () => `/api/collections/${encodeURIComponent(target.value.id)}/export/static/answers`

async function refreshSite() {
  const asked = opening
  const { data } = await http.get(`/api/collections/${encodeURIComponent(target.value.id)}/export/static/preview`)
  if (asked === opening) site.value = data
}

async function loadAnswers(event) {
  if (event && !event?.target?.open) return
  if (answerList.value || answersLoading.value || !target.value) return
  const asked = opening
  answersLoading.value = true
  answerError.value = ''
  try {
    const { data } = await http.get(answersUrl())
    if (asked === opening) answerList.value = data
  } catch (err) {
    if (asked === opening) answerError.value = err?.message || 'Could not read the answers.'
  } finally {
    if (asked === opening) answersLoading.value = false
  }
}

async function changeAnswer(row, request) {
  const asked = opening
  const url = answersUrl()
  answerBusy.value = row.id
  answerError.value = ''
  try {
    await request()
    if (asked !== opening) return
    const { data } = await http.get(url)
    if (asked !== opening) return
    answerList.value = data
    await refreshSite()
  } catch (err) {
    if (asked === opening) answerError.value = err?.message || 'The answer was not changed.'
  } finally {
    if (asked === opening) answerBusy.value = ''
  }
}

const approveAnswer = (row, approved) => changeAnswer(row, () =>
  http.post(`${answersUrl()}/${encodeURIComponent(row.id)}/approval`, { approved }))
const removeAnswer = (row) => changeAnswer(row, () => http.delete(`${answersUrl()}/${encodeURIComponent(row.id)}`))

const siteHref = computed(() => site.value?.ready && confirmPublic.value && target.value
  ? `/api/collections/${encodeURIComponent(target.value.id)}/export/static?confirm_public=true` +
    (wholeSite.value ? '&site=true' : '') +
    (included.value.length ? `&include=${encodeURIComponent(included.value.join(','))}` : '') +
    (included.value.includes('references') ? `&citation_style=${encodeURIComponent(libraryStyle())}` : '')
  : '')

// The Library keeps its citation style in this browser (utils/citations.js).
function libraryStyle() {
  try {
    return localStorage.getItem('clio.research.citationStyle') || 'apa'
  } catch {
    return 'apa'
  }
}

// Each opening of the dialog has a number, and an answer is used only if the
// dialog is still on the opening that asked. Without it a slow preview for
// one collection filled the dialog opened next for another, which then
// offered the first collection's counts, blockers and options.
let opening = 0

async function setMode(next) {
  mode.value = next
  if (next !== 'site' || site.value || siteLoading.value) return
  const asked = opening
  siteError.value = ''
  siteLoading.value = true
  try {
    const { data } = await http.get(`/api/collections/${encodeURIComponent(target.value.id)}/export/static/preview`)
    if (asked === opening) site.value = data
  } catch (err) {
    if (asked === opening) siteError.value = err?.message || 'Could not read this collection.'
  } finally {
    if (asked === opening) siteLoading.value = false
  }
}

const href = computed(() => preview.value && target.value
  ? `/api/collections/${encodeURIComponent(target.value.id)}/export?include_sources=${includeSources.value}`
  : '#')

// The markings a bundle carries, in one sentence (the preview's `markings`).
const markingLine = computed(() => {
  const m = preview.value?.markings
  if (!m) return ''
  const parts = []
  if (m.collection) parts.push(`the collection is marked ${m.collection.label}`)
  for (const d of m.documents || []) {
    parts.push(`${d.count} source${d.count === 1 ? ' is' : 's are'} marked ${d.label}`)
  }
  if (!parts.length) return ''
  const what = parts.join(', and ')
  return m.local_only
    ? `This bundle holds local-only data: ${what}. The markings travel with it, and the Clio that imports it keeps them. Keep the file on systems cleared to hold it.`
    : `${what[0].toUpperCase()}${what.slice(1)}. The markings travel with the bundle.`
})

// The server builds the whole zip before it sends the first byte, so for a
// large collection nothing seems to happen after the click. Say so.
function started() {
  ui.notify(`Preparing the export of ${target.value?.name || 'this collection'}. The download starts when it is ready; a large collection takes a while.`, 'info', { duration: 8000 })
  modal.close()
}

async function open(collection) {
  const asked = ++opening
  target.value = collection
  includeSources.value = false
  mode.value = 'bundle'
  site.value = null
  siteLoading.value = false
  siteError.value = ''
  confirmPublic.value = false
  includeModel.value = true
  chosen.value = {}
  answerList.value = null
  answersLoading.value = false
  answerError.value = ''
  addresses.value = null
  addressesLoading.value = false
  addressesSaving.value = false
  answerBusy.value = ''
  addressError.value = ''
  addressesSaved.value = false
  baseUrl.value = ''
  siteUrl.value = ''
  ownUrls.value = {}
  preview.value = null
  error.value = ''
  loading.value = true
  modal.open()
  try {
    const { data } = await http.get(`/api/collections/${encodeURIComponent(collection.id)}/export/preview`)
    if (asked === opening) preview.value = data
  } catch (err) {
    if (asked === opening) error.value = err?.message || 'Could not read this collection.'
  } finally {
    if (asked === opening) loading.value = false
  }
}

defineExpose({ open })
</script>
