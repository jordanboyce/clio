<template>
  <div class="space-y-6" data-testid="local-models-settings">
    <p class="text-sm text-base-content/60 leading-relaxed max-w-[60ch]">
      Run open-weight GGUF models directly on this server through <code class="text-xs">llama.cpp</code>.
      Models are rated against your detected GPU and memory, downloaded once, and served locally — no API key
      or external app required.
    </p>

    <div v-if="locked" class="alert py-2 text-sm" role="note">
      <ShieldAlert :size="16" aria-hidden="true" />
      <span>Local models run on this server and are managed by an administrator.</span>
    </div>

    <div v-if="loadError" class="alert alert-error py-2 text-sm" role="alert">
      <span>{{ loadError }}</span>
      <button type="button" class="btn btn-xs btn-ghost ml-auto" @click="fetchStatus()">Retry</button>
    </div>

    <!-- ── Detected hardware strip ── -->
    <div v-if="hardware" class="rounded-box border border-base-300 bg-base-200/40 px-4 py-3" data-testid="local-models-hardware">
      <div class="flex flex-wrap items-center justify-between gap-2">
        <div class="flex items-center gap-2 min-w-0">
          <Cpu :size="15" class="text-base-content/70 flex-shrink-0" aria-hidden="true" />
          <span class="text-sm font-medium truncate">{{ hardware.summary }}</span>
        </div>
        <div class="flex items-center gap-2 text-xs text-base-content/65">
          <span class="px-2 py-0.5 rounded bg-base-100 border border-base-300 font-medium uppercase tracking-wider text-[10px]">
            {{ backendLabel }}
          </span>
          <span v-if="hardware.disk_free_mb" class="tabular-nums">
            {{ formatGb(hardware.disk_free_mb) }} disk free
          </span>
          <button
            type="button"
            class="btn btn-ghost btn-xs px-1.5"
            :disabled="loading"
            aria-label="Refresh hardware and local models"
            @click="fetchStatus()"
          >
            <RefreshCw :size="12" :class="{ 'animate-spin': loading }" aria-hidden="true" />
          </button>
        </div>
      </div>
    </div>

    <!-- ── llama.cpp runtime row ── -->
    <div v-if="runtime" class="rounded-box border border-base-300 bg-base-100 px-4 py-3.5 space-y-3" data-testid="llamacpp-runtime-card">
      <div class="flex flex-wrap items-start justify-between gap-3">
        <div class="min-w-0 flex-1">
          <div class="flex items-center gap-2 flex-wrap">
            <span class="text-sm font-medium">llama.cpp runtime</span>
            <span v-if="runtime.running" class="inline-flex items-center gap-1 text-xs text-success font-medium">
              <Check :size="12" aria-hidden="true" />
              Running<template v-if="runtime.loaded_model"> · {{ runtime.loaded_model }}</template>
            </span>
            <span v-else-if="runtime.installed" class="inline-flex items-center gap-1 text-xs text-base-content/65">
              <Check :size="12" aria-hidden="true" />
              Installed<template v-if="runtime.version"> ({{ runtime.version }})</template> · {{ runtime.backend || backendLabel }}
            </span>
            <span v-else class="text-xs text-base-content/55">Not installed</span>
          </div>
          <p class="text-xs text-base-content/55 mt-1 leading-relaxed max-w-[56ch]">
            <template v-if="runtime.running">
              Serving on <code class="font-mono">{{ runtime.base_url }}</code><template v-if="runtime.ctx_size"> · {{ Number(runtime.ctx_size).toLocaleString() }}-token context</template>.
              <template v-if="runtime.external_server"> External server detected.</template>
            </template>
            <template v-else-if="runtime.installed">
              Ready to run downloaded models on demand. Starts automatically when you click Use or ask a question.
            </template>
            <template v-else-if="offline">
              Offline mode is enabled. Place a <code class="font-mono">llama-server</code> binary in <code class="font-mono">DATA_DIR/llama-cpp/bin/</code> or install it on PATH.
            </template>
            <template v-else>
              Downloads the official <code class="font-mono">llama.cpp</code> build matched to your {{ backendLabel }} hardware.
            </template>
          </p>
        </div>

        <div class="flex items-center gap-2 flex-shrink-0">
          <button
            v-if="runtime.managed_running"
            type="button"
            class="btn btn-sm btn-ghost border border-base-300"
            :disabled="locked || stopping"
            data-testid="llamacpp-stop-btn"
            @click="stopServer"
          >
            <Square :size="12" aria-hidden="true" />
            {{ stopping ? 'Stopping…' : 'Unload' }}
          </button>
          <button
            v-if="!runtime.installed"
            type="button"
            class="btn btn-sm btn-primary"
            :disabled="locked || offline || runtimeInstalling"
            data-testid="llamacpp-install-btn"
            @click="installRuntime(false)"
          >
            <span v-if="runtimeInstalling" class="loading loading-spinner loading-xs" aria-hidden="true"></span>
            <Download v-else :size="13" aria-hidden="true" />
            {{ runtimeInstalling ? 'Installing…' : 'Install runtime' }}
          </button>
          <button
            v-else-if="advanced && !offline"
            type="button"
            class="btn btn-xs btn-ghost text-base-content/70"
            :disabled="locked || runtimeInstalling"
            @click="installRuntime(true)"
          >
            Update runtime
          </button>
        </div>
      </div>

      <!-- Runtime install progress -->
      <div v-if="runtimeInstalling || runtime.install_progress?.status === 'error'" class="space-y-1.5 pt-1" role="status">
        <progress
          v-if="runtimeInstalling"
          class="progress progress-primary w-full h-1.5 block"
          :value="runtime.install_progress?.percent || undefined"
          max="100"
          aria-label="Installing llama.cpp runtime"
        ></progress>
        <p v-if="runtimeInstalling" class="text-xs text-base-content/65">
          {{ runtime.install_progress?.message || 'Downloading runtime…' }}
          <span v-if="runtime.install_progress?.percent" class="tabular-nums"> ({{ runtime.install_progress.percent }}%)</span>
        </p>
        <p v-if="runtime.install_progress?.status === 'error'" class="text-xs text-error" role="alert">
          {{ runtime.install_progress.error || 'Could not install runtime.' }}
        </p>
      </div>
    </div>

    <!-- ── Active / paused downloads ── -->
    <div v-if="visibleDownloads.length" class="space-y-2" data-testid="local-models-downloads">
      <div class="text-xs uppercase tracking-[0.14em] font-semibold text-base-content/50">Downloads</div>
      <ul class="rounded-box border border-base-300 bg-base-100 divide-y divide-base-300">
        <li v-for="dl in visibleDownloads" :key="dl.id" class="px-4 py-3 space-y-2">
          <div class="flex items-center justify-between gap-3">
            <div class="min-w-0">
              <div class="text-sm font-medium truncate">
                {{ dl.name }}
                <span class="text-xs font-normal text-base-content/55 ml-1">{{ dl.quant }}</span>
              </div>
              <div class="text-xs text-base-content/60 tabular-nums mt-0.5">
                <template v-if="dl.status === 'downloading'">
                  {{ formatBytes(dl.downloaded_bytes) }} / {{ dl.total_bytes ? formatBytes(dl.total_bytes) : '…' }}
                  <template v-if="dl.speed_bps"> · {{ formatBytes(dl.speed_bps) }}/s</template>
                  <template v-if="dl.eta_seconds != null"> · {{ formatEta(dl.eta_seconds) }}</template>
                </template>
                <template v-else-if="dl.status === 'paused'">
                  Paused at {{ dl.percent }}% ({{ formatBytes(dl.downloaded_bytes) }})
                </template>
                <template v-else-if="dl.status === 'error'">
                  <span class="text-error">{{ dl.error || 'Download failed' }}</span>
                </template>
              </div>
            </div>
            <div class="flex items-center gap-1 flex-shrink-0">
              <button
                v-if="dl.status === 'downloading'"
                type="button"
                class="btn btn-xs btn-ghost"
                :disabled="locked"
                @click="pauseDownload(dl.id)"
              >
                <Pause :size="12" aria-hidden="true" /> Pause
              </button>
              <button
                v-if="dl.status === 'paused' || dl.status === 'error'"
                type="button"
                class="btn btn-xs btn-ghost"
                :disabled="locked"
                @click="resumeDownload(dl.id)"
              >
                <Play :size="12" aria-hidden="true" /> Resume
              </button>
              <button
                type="button"
                class="btn btn-xs btn-ghost text-error"
                :disabled="locked"
                @click="cancelDownload(dl.id)"
              >
                <X :size="12" aria-hidden="true" /> Cancel
              </button>
            </div>
          </div>
          <progress
            class="progress w-full h-1.5 block"
            :class="dl.status === 'error' ? 'progress-error' : (dl.status === 'paused' ? '' : 'progress-primary')"
            :value="dl.percent"
            max="100"
            :aria-label="`Downloading ${dl.name}`"
          ></progress>
        </li>
      </ul>
    </div>

    <!-- ── Downloaded / on-disk models ── -->
    <div v-if="downloaded.length" class="space-y-2" data-testid="local-models-installed">
      <div class="text-xs uppercase tracking-[0.14em] font-semibold text-base-content/50">On this machine</div>
      <ul class="rounded-box border border-base-300 bg-base-100 divide-y divide-base-300">
        <li
          v-for="m in downloaded"
          :key="m.filename"
          class="px-4 py-3 flex flex-wrap items-center justify-between gap-3"
          :data-testid="`installed-gguf-${m.id}`"
        >
          <div class="min-w-0 flex-1">
            <div class="flex items-center gap-2 flex-wrap">
              <span class="text-sm font-medium">{{ m.name }}</span>
              <span class="text-xs text-base-content/55">{{ m.quant }} · {{ m.size_gb }} GB</span>
              <span class="text-xs font-medium" :class="fitTextClass(m.fit)">{{ m.fit_label }}</span>
              <span v-if="m.estimated_tps" class="text-xs text-base-content/50 tabular-nums">~{{ m.estimated_tps }} tok/s</span>
            </div>
            <div class="text-xs text-base-content/50 mt-0.5 truncate font-mono">{{ m.filename }}</div>
          </div>
          <div class="flex items-center gap-2 flex-shrink-0">
            <span v-if="m.active" class="inline-flex items-center gap-1 text-xs font-medium text-success">
              <Check :size="13" aria-hidden="true" /> Active
            </span>
            <button
              v-else
              type="button"
              class="btn btn-xs btn-primary"
              :disabled="locked || startingModel === m.id || !runtime?.installed"
              :title="!runtime?.installed ? 'Install the llama.cpp runtime above first' : undefined"
              @click="useModel(m.id)"
            >
              <span v-if="startingModel === m.id" class="loading loading-spinner loading-xs" aria-hidden="true"></span>
              {{ startingModel === m.id ? 'Starting…' : 'Use' }}
            </button>
            <button
              type="button"
              class="btn btn-xs btn-ghost text-error"
              :disabled="locked || startingModel === m.id"
              aria-label="Delete model"
              @click="deleteModel(m)"
            >
              <Trash2 :size="13" aria-hidden="true" />
            </button>
          </div>
        </li>
      </ul>
    </div>

    <!-- ── Hardware-matched model catalog + HF search ── -->
    <div class="space-y-3" data-testid="local-models-catalog">
      <div class="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h3 class="text-sm font-semibold">Model catalog</h3>
          <p class="text-xs text-base-content/55 mt-0.5">
            Automatically sized for your machine — quantization and context window are chosen to fit your memory.
          </p>
        </div>
        <div class="flex flex-wrap items-center gap-1" role="tablist" aria-label="Filter models">
          <button
            v-for="tab in CATALOG_TABS"
            :key="tab.id"
            type="button"
            role="tab"
            class="btn btn-xs font-normal"
            :class="catalogFilter === tab.id ? 'btn-neutral' : 'btn-ghost text-base-content/65'"
            :aria-selected="catalogFilter === tab.id"
            @click="catalogFilter = tab.id"
          >
            {{ tab.label }}
          </button>
        </div>
      </div>

      <!-- Hugging Face GGUF search -->
      <div v-if="catalogFilter === 'hf'" class="space-y-3">
        <div v-if="offline" class="alert py-2 text-xs">
          <span>Hugging Face search is disabled in offline mode. Drop any <code class="font-mono">.gguf</code> file into <code class="font-mono">DATA_DIR/models/gguf/</code> to use it here.</span>
        </div>
        <template v-else>
          <form class="flex gap-2" @submit.prevent="searchHuggingFace">
            <input
              v-model.trim="hfQuery"
              type="search"
              placeholder="Search Hugging Face for GGUF models…"
              class="input input-bordered input-sm flex-1"
              aria-label="Search Hugging Face GGUF models"
              data-testid="hf-search-input"
            />
            <button type="submit" class="btn btn-sm btn-primary" :disabled="hfSearching || !hfQuery">
              <span v-if="hfSearching" class="loading loading-spinner loading-xs" aria-hidden="true"></span>
              Search
            </button>
          </form>
          <p v-if="hfError" class="text-xs text-error" role="alert">{{ hfError }}</p>
          <ul v-if="hfResults.length" class="rounded-box border border-base-300 bg-base-100 divide-y divide-base-300">
            <li v-for="repo in hfResults" :key="repo.repo_id" class="px-4 py-3 space-y-2.5">
              <div class="flex items-center justify-between gap-3">
                <div class="min-w-0">
                  <div class="text-sm font-medium truncate">{{ repo.repo_id }}</div>
                  <div class="text-xs text-base-content/55 tabular-nums">
                    {{ repo.downloads.toLocaleString() }} downloads · {{ repo.likes.toLocaleString() }} likes
                  </div>
                </div>
                <button
                  type="button"
                  class="btn btn-xs btn-ghost border border-base-300 flex-shrink-0"
                  :disabled="hfFilesLoading === repo.repo_id"
                  @click="toggleRepoFiles(repo.repo_id)"
                >
                  <span v-if="hfFilesLoading === repo.repo_id" class="loading loading-spinner loading-xs" aria-hidden="true"></span>
                  {{ expandedHfRepo === repo.repo_id ? 'Hide files' : 'View GGUF files' }}
                </button>
              </div>
              <div v-if="expandedHfRepo === repo.repo_id" class="pt-2 border-t border-base-300/60 space-y-1.5">
                <p v-if="!hfRepoFiles[repo.repo_id]?.length" class="text-xs text-base-content/55">No single-file GGUF builds found in this repository.</p>
                <div
                  v-for="f in hfRepoFiles[repo.repo_id]"
                  :key="f.filename"
                  class="flex flex-wrap items-center justify-between gap-2 py-1 text-xs"
                >
                  <div class="min-w-0 flex-1">
                    <span class="font-mono break-all">{{ f.filename }}</span>
                    <div class="flex items-center gap-2 mt-0.5 text-base-content/60">
                      <span>{{ f.quant }} · {{ f.size_gb }} GB</span>
                      <span class="font-medium" :class="fitTextClass(f.fit)">{{ f.fit_label }}</span>
                      <span v-if="f.estimated_tps" class="tabular-nums">~{{ f.estimated_tps }} tok/s</span>
                    </div>
                  </div>
                  <button
                    type="button"
                    class="btn btn-xs btn-outline flex-shrink-0"
                    :disabled="locked || downloadingKey === `${repo.repo_id}:${f.filename}`"
                    @click="downloadHfFile(repo.repo_id, f.filename)"
                  >
                    <Download :size="11" aria-hidden="true" /> Download
                  </button>
                </div>
              </div>
            </li>
          </ul>
        </template>
      </div>

      <!-- Curated catalog list -->
      <template v-else>
        <p v-if="!filteredCatalog.length" class="text-xs text-base-content/55 py-4">
          No models match this filter on your current hardware. Try <strong>All models</strong> or search Hugging Face.
        </p>
        <ul v-else class="rounded-box border border-base-300 bg-base-100 divide-y divide-base-300">
          <li
            v-for="m in filteredCatalog"
            :key="m.id"
            class="px-4 py-3.5 space-y-2"
            :data-testid="`catalog-model-${m.id}`"
          >
            <div class="flex flex-wrap items-start justify-between gap-3">
              <div class="min-w-0 flex-1">
                <div class="flex items-center gap-2 flex-wrap">
                  <span class="text-sm font-medium">{{ m.name }}</span>
                  <span
                    v-if="m.recommended_for_hardware"
                    class="inline-flex items-center gap-1 text-[11px] font-medium text-primary"
                  >
                    <Star :size="11" class="fill-current" aria-hidden="true" /> Recommended for your system
                  </span>
                  <span v-if="m.tools" class="text-[11px] text-base-content/55 border border-base-300 rounded px-1.5 py-px">Tools</span>
                  <span v-if="m.vision" class="text-[11px] text-base-content/55 border border-base-300 rounded px-1.5 py-px">Vision</span>
                </div>
                <p class="text-xs text-base-content/60 mt-1 leading-relaxed max-w-[56ch]">{{ m.summary }}</p>
                <div class="flex flex-wrap items-center gap-x-2.5 gap-y-1 mt-1.5 text-xs">
                  <span class="inline-flex items-center gap-1 font-medium" :class="fitTextClass(selectedQuantInfo(m).fit)">
                    <span class="w-1.5 h-1.5 rounded-full" :class="fitDotClass(selectedQuantInfo(m).fit)" aria-hidden="true"></span>
                    {{ selectedQuantInfo(m).fit_label }}
                  </span>
                  <span class="text-base-content/55 tabular-nums">
                    {{ selectedQuantName(m) }} · {{ selectedQuantInfo(m).size_gb }} GB · {{ Math.round((selectedQuantInfo(m).recommended_ctx || 16384) / 1024) }}K ctx
                  </span>
                  <span v-if="selectedQuantInfo(m).estimated_tps" class="text-base-content/55 tabular-nums">
                    ~{{ selectedQuantInfo(m).estimated_tps }} tok/s
                  </span>
                </div>
              </div>

              <div class="flex items-center gap-2 flex-shrink-0 pt-0.5">
                <select
                  v-if="advanced && m.quants?.length > 1"
                  :value="selectedQuantName(m)"
                  class="select select-bordered select-xs"
                  :aria-label="`Quantization for ${m.name}`"
                  @change="quantOverrides[m.id] = $event.target.value"
                >
                  <option v-for="q in m.quants" :key="q.quant" :value="q.quant">
                    {{ q.quant }} ({{ q.size_gb }} GB)
                  </option>
                </select>

                <template v-if="m.installed && m.installed_model">
                  <span v-if="m.installed_model.active" class="inline-flex items-center gap-1 text-xs font-medium text-success">
                    <Check :size="13" aria-hidden="true" /> Active
                  </span>
                  <button
                    v-else
                    type="button"
                    class="btn btn-xs btn-primary"
                    :disabled="locked || startingModel === m.installed_model.id || !runtime?.installed"
                    @click="useModel(m.installed_model.id)"
                  >
                    <span v-if="startingModel === m.installed_model.id" class="loading loading-spinner loading-xs" aria-hidden="true"></span>
                    Use
                  </button>
                </template>
                <span
                  v-else-if="m.download && (m.download.status === 'downloading' || m.download.status === 'paused')"
                  class="text-xs text-base-content/65 tabular-nums"
                >
                  {{ m.download.status === 'paused' ? 'Paused' : `${m.download.percent}%` }}
                </span>
                <button
                  v-else
                  type="button"
                  class="btn btn-xs"
                  :class="m.recommended_for_hardware ? 'btn-primary' : 'btn-outline'"
                  :disabled="locked || offline || downloadingKey === m.id || (!advanced && selectedQuantInfo(m).fit === 'too_large')"
                  :title="offline ? 'Downloads are disabled in offline mode' : (selectedQuantInfo(m).fit === 'too_large' && !advanced ? 'Exceeds detected memory (switch to Advanced to override)' : undefined)"
                  @click="downloadCatalogModel(m)"
                >
                  <span v-if="downloadingKey === m.id" class="loading loading-spinner loading-xs" aria-hidden="true"></span>
                  <Download v-else :size="12" aria-hidden="true" />
                  Download
                </button>
              </div>
            </div>
          </li>
        </ul>
      </template>
    </div>

    <!-- ── Advanced llama.cpp tuning ── -->
    <div v-if="advanced" class="pt-6 border-t border-base-300/60 space-y-4" data-testid="llamacpp-advanced">
      <p class="text-xs uppercase tracking-[0.14em] font-semibold text-base-content/50">Advanced engine tuning</p>
      <div class="grid grid-cols-1 sm:grid-cols-3 gap-4 max-w-2xl">
        <div class="form-control">
          <label class="label p-0 pb-1" for="llamacpp-ctx-size">
            <span class="label-text text-xs font-medium">Context window</span>
          </label>
          <select
            id="llamacpp-ctx-size"
            v-model.number="engineForm.ctx_size"
            class="select select-bordered select-sm w-full"
            :disabled="locked"
            @change="saveEngineSettings"
          >
            <option :value="0">Automatic (fit memory)</option>
            <option :value="8192">8,192 tokens</option>
            <option :value="16384">16,384 tokens</option>
            <option :value="32768">32,768 tokens</option>
            <option :value="65536">65,536 tokens</option>
          </select>
        </div>

        <div class="form-control">
          <label class="label p-0 pb-1" for="llamacpp-gpu-layers">
            <span class="label-text text-xs font-medium">GPU layers</span>
          </label>
          <select
            id="llamacpp-gpu-layers"
            v-model.number="engineForm.gpu_layers"
            class="select select-bordered select-sm w-full"
            :disabled="locked"
            @change="saveEngineSettings"
          >
            <option :value="-1">Automatic (recommended)</option>
            <option :value="999">All layers on GPU</option>
            <option :value="0">CPU only (0 layers)</option>
          </select>
        </div>

        <div class="form-control">
          <label class="label p-0 pb-1" for="llamacpp-idle-unload">
            <span class="label-text text-xs font-medium">Unload idle model</span>
          </label>
          <select
            id="llamacpp-idle-unload"
            v-model.number="engineForm.idle_unload_minutes"
            class="select select-bordered select-sm w-full"
            :disabled="locked"
            @change="saveEngineSettings"
          >
            <option :value="5">After 5 minutes</option>
            <option :value="15">After 15 minutes</option>
            <option :value="30">After 30 minutes</option>
            <option :value="60">After 1 hour</option>
            <option :value="0">Never unload</option>
          </select>
        </div>
      </div>
      <p v-if="engineSaved" class="text-xs text-success" role="status">Saved — applies the next time a local model starts.</p>
    </div>
  </div>
</template>

<script setup>
import { computed, onBeforeUnmount, onMounted, reactive, ref, watch } from 'vue'
import {
  Check, Cpu, Download, Pause, Play, RefreshCw, ShieldAlert, Square, Star, Trash2, X,
} from 'lucide-vue-next'
import http from '../utils/http'
import { useUiStore } from '../stores/uiStore'
import {
  invalidateModelCache,
  notifyProviderChange,
  setActiveProviderLS,
  upsertProviderConfig,
} from '../utils/aiProviders'

const props = defineProps({
  locked: { type: Boolean, default: false },
  advanced: { type: Boolean, default: false },
  offline: { type: Boolean, default: false },
  active: { type: Boolean, default: false },
})

const emit = defineEmits(['activated', 'status-updated'])

const ui = useUiStore()

const loading = ref(false)
const loadError = ref('')
const hardware = ref(null)
const runtime = ref(null)
const downloaded = ref([])
const downloads = ref([])
const catalog = ref([])
const quantOverrides = reactive({})

const catalogFilter = ref('fits')
const CATALOG_TABS = computed(() => {
  const tabs = [{ id: 'fits', label: 'Fits this system' }]
  if (hardware.value?.gpus?.length) {
    tabs.push({ id: 'gpu', label: hardware.value.unified_memory ? 'Unified memory' : 'Fits GPU' })
  }
  tabs.push(
    { id: 'vision', label: 'Vision' },
    { id: 'all', label: 'All' },
    { id: 'hf', label: 'Hugging Face' },
  )
  return tabs
})

const startingModel = ref('')
const stopping = ref(false)
const downloadingKey = ref('')
const engineSaved = ref(false)
const engineForm = reactive({
  ctx_size: 0,
  gpu_layers: -1,
  idle_unload_minutes: 15,
})

// Hugging Face search state
const hfQuery = ref('')
const hfSearching = ref(false)
const hfError = ref('')
const hfResults = ref([])
const expandedHfRepo = ref('')
const hfFilesLoading = ref('')
const hfRepoFiles = reactive({})

const runtimeInstalling = computed(() => {
  const st = runtime.value?.install_progress?.status
  return st === 'downloading' || st === 'extracting'
})

const visibleDownloads = computed(() =>
  downloads.value.filter(d => d.status !== 'completed' && d.status !== 'cancelled')
)

const hasActiveTransfer = computed(() =>
  runtimeInstalling.value || downloads.value.some(d => d.status === 'downloading')
)

const backendLabel = computed(() => {
  const b = hardware.value?.recommended_llama_backend || 'cpu'
  return { cuda: 'CUDA', metal: 'Metal', rocm: 'ROCm', vulkan: 'Vulkan', cpu: 'CPU' }[b] || b.toUpperCase()
})

const selectedQuantName = (m) => quantOverrides[m.id] || m.selected_quant

const selectedQuantInfo = (m) => {
  const name = selectedQuantName(m)
  return (m.quants || []).find(q => q.quant === name) || m
}

const filteredCatalog = computed(() => {
  const list = catalog.value
  if (catalogFilter.value === 'fits') return list.filter(m => m.fit !== 'too_large')
  if (catalogFilter.value === 'gpu') return list.filter(m => m.fit === 'gpu')
  if (catalogFilter.value === 'vision') return list.filter(m => m.vision)
  return list
})

const fitTextClass = (fit) => ({
  gpu: 'text-success',
  hybrid: 'text-warning',
  too_large: 'text-error',
}[fit] || 'text-base-content/60')

const fitDotClass = (fit) => ({
  gpu: 'bg-success',
  hybrid: 'bg-warning',
  too_large: 'bg-error',
}[fit] || 'bg-base-content/40')

const formatGb = (mb) => {
  const gb = Number(mb || 0) / 1024
  return gb >= 10 ? `${Math.round(gb)} GB` : `${gb.toFixed(1)} GB`
}

const formatBytes = (bytes) => {
  const b = Number(bytes || 0)
  if (b >= 1024 ** 3) return `${(b / 1024 ** 3).toFixed(2)} GB`
  if (b >= 1024 ** 2) return `${(b / 1024 ** 2).toFixed(1)} MB`
  if (b >= 1024) return `${Math.round(b / 1024)} KB`
  return `${b} B`
}

const formatEta = (sec) => {
  const s = Math.max(0, Math.round(Number(sec || 0)))
  if (s < 60) return `${s}s left`
  const m = Math.floor(s / 60)
  if (m < 60) return `${m}m ${s % 60}s left`
  return `${Math.floor(m / 60)}h ${m % 60}m left`
}

let pollTimer = null
const syncPolling = () => {
  if (hasActiveTransfer.value && !pollTimer) {
    pollTimer = setInterval(() => fetchStatus({ quiet: true }), 1500)
  } else if (!hasActiveTransfer.value && pollTimer) {
    clearInterval(pollTimer)
    pollTimer = null
  }
}

const fetchStatus = async ({ quiet = false } = {}) => {
  if (!quiet) loading.value = true
  try {
    const { data } = await http.get('/api/local-models/status', { quiet })
    hardware.value = data.hardware || null
    runtime.value = data.runtime || null
    downloaded.value = data.downloaded || []
    downloads.value = data.downloads || []
    catalog.value = data.catalog || []
    if (data.settings) {
      engineForm.ctx_size = data.settings.ctx_size ?? 0
      engineForm.gpu_layers = data.settings.gpu_layers ?? -1
      engineForm.idle_unload_minutes = data.settings.idle_unload_minutes ?? 15
    }
    loadError.value = ''
    emit('status-updated', {
      running: !!runtime.value?.running,
      loadedModel: runtime.value?.loaded_model || '',
      activeDownloads: downloads.value.filter(d => d.status === 'downloading').length,
      hardwareSummary: hardware.value?.summary || '',
    })
  } catch (err) {
    if (!quiet) loadError.value = err?.message || 'Could not load local model status.'
  } finally {
    if (!quiet) loading.value = false
    syncPolling()
  }
}

const installRuntime = async (force = false) => {
  try {
    await http.post('/api/local-models/runtime/install', { force })
    await fetchStatus({ quiet: true })
  } catch (err) {
    ui.notify(err?.message || 'Could not start runtime install.', 'error')
  }
}

const downloadCatalogModel = async (model) => {
  downloadingKey.value = model.id
  try {
    await http.post('/api/local-models/download', {
      catalog_id: model.id,
      quant: selectedQuantName(model),
    })
    await fetchStatus({ quiet: true })
  } catch (err) {
    ui.notify(err?.message || 'Could not start download.', 'error')
  } finally {
    downloadingKey.value = ''
  }
}

const downloadHfFile = async (repoId, filename) => {
  downloadingKey.value = `${repoId}:${filename}`
  try {
    await http.post('/api/local-models/download', { repo_id: repoId, filename })
    await fetchStatus({ quiet: true })
  } catch (err) {
    ui.notify(err?.message || 'Could not start download.', 'error')
  } finally {
    downloadingKey.value = ''
  }
}

const pauseDownload = async (id) => {
  await http.post(`/api/local-models/download/${id}/pause`)
  await fetchStatus({ quiet: true })
}

const resumeDownload = async (id) => {
  await http.post(`/api/local-models/download/${id}/resume`)
  await fetchStatus({ quiet: true })
}

const cancelDownload = async (id) => {
  await http.delete(`/api/local-models/download/${id}`)
  await fetchStatus({ quiet: true })
}

const useModel = async (modelId) => {
  startingModel.value = modelId
  try {
    const { data } = await http.post('/api/local-models/use', { model_id: modelId }, { timeout: 120000 })
    upsertProviderConfig('llamacpp', {
      baseUrl: data.base_url || 'http://127.0.0.1:8089/v1',
      model: data.loaded_model || modelId,
      available: true,
    })
    setActiveProviderLS('llamacpp')
    invalidateModelCache('llamacpp')
    notifyProviderChange()
    emit('activated', { provider: 'llamacpp', model: data.loaded_model || modelId })
    ui.notify(`Now using ${data.loaded_model || modelId} locally via llama.cpp`, 'success')
    await fetchStatus({ quiet: true })
  } catch (err) {
    ui.notify(err?.message || 'Could not start local model server.', 'error', { duration: 8000 })
  } finally {
    startingModel.value = ''
  }
}

const stopServer = async () => {
  stopping.value = true
  try {
    await http.post('/api/local-models/stop')
    ui.notify('Local model unloaded from memory.', 'info')
    await fetchStatus({ quiet: true })
  } catch (err) {
    ui.notify(err?.message || 'Could not stop local server.', 'error')
  } finally {
    stopping.value = false
  }
}

const deleteModel = async (model) => {
  const ok = await ui.confirm({
    title: `Delete ${model.name}?`,
    message: `Removes ${model.filename} (${model.size_gb} GB) from disk. You can download it again any time.`,
    confirmLabel: 'Delete',
    danger: true,
  })
  if (!ok) return
  try {
    await http.delete(`/api/local-models/models/${encodeURIComponent(model.filename)}`)
    invalidateModelCache('llamacpp')
    ui.notify(`Deleted ${model.name}.`, 'info')
    await fetchStatus({ quiet: true })
  } catch (err) {
    ui.notify(err?.message || 'Could not delete model.', 'error')
  }
}

const searchHuggingFace = async () => {
  if (!hfQuery.value) return
  hfSearching.value = true
  hfError.value = ''
  expandedHfRepo.value = ''
  try {
    const { data } = await http.get('/api/local-models/search', { params: { q: hfQuery.value } })
    hfResults.value = data.results || []
    if (!hfResults.value.length) hfError.value = 'No GGUF models matched that search.'
  } catch (err) {
    hfError.value = err?.message || 'Hugging Face search failed.'
  } finally {
    hfSearching.value = false
  }
}

const toggleRepoFiles = async (repoId) => {
  if (expandedHfRepo.value === repoId) {
    expandedHfRepo.value = ''
    return
  }
  expandedHfRepo.value = repoId
  if (hfRepoFiles[repoId]) return
  hfFilesLoading.value = repoId
  try {
    const { data } = await http.get('/api/local-models/hf-files', { params: { repo_id: repoId } })
    hfRepoFiles[repoId] = data.files || []
  } catch (err) {
    ui.notify(err?.message || `Could not list files in ${repoId}.`, 'error')
    hfRepoFiles[repoId] = []
  } finally {
    hfFilesLoading.value = ''
  }
}

const saveEngineSettings = async () => {
  try {
    await http.post('/api/config', {
      llamacpp_ctx_size: Number(engineForm.ctx_size) || 0,
      llamacpp_gpu_layers: Number(engineForm.gpu_layers),
      llamacpp_idle_unload_minutes: Number(engineForm.idle_unload_minutes) || 0,
    })
    engineSaved.value = true
    setTimeout(() => { engineSaved.value = false }, 4000)
  } catch (err) {
    ui.notify(err?.message || 'Could not save engine settings.', 'error')
  }
}

watch(() => props.active, (isActive) => {
  if (isActive) fetchStatus({ quiet: !!hardware.value })
})

onMounted(() => {
  fetchStatus()
})

onBeforeUnmount(() => {
  if (pollTimer) clearInterval(pollTimer)
})
</script>
