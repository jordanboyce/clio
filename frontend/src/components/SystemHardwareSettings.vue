<template>
  <div class="space-y-8" data-testid="system-hardware-settings">
    <!-- ── Hardware & GPU Acceleration ── -->
    <div class="space-y-4">
      <div class="flex items-start justify-between gap-4">
        <div>
          <h3 class="text-sm font-semibold">Hardware &amp; GPU acceleration</h3>
          <p class="text-xs text-base-content/55 mt-1 leading-relaxed max-w-[58ch]">
            Clio detects available GPUs automatically to accelerate search embeddings, reranking, speech transcription,
            and local <code class="font-mono">llama.cpp</code> models.
          </p>
        </div>
        <button
          type="button"
          class="btn btn-xs btn-ghost border border-base-300 flex-shrink-0"
          :disabled="loadingHardware"
          @click="loadHardware(true)"
        >
          <RefreshCw :size="12" :class="{ 'animate-spin': loadingHardware }" aria-hidden="true" />
          Detect
        </button>
      </div>

      <!-- Compute device selector -->
      <div class="flex flex-wrap items-center justify-between gap-4 rounded-box border border-base-300 bg-base-100 px-4 py-3">
        <div class="min-w-0">
          <label for="compute-device-select" class="text-sm font-medium block">Compute device</label>
          <p class="text-xs text-base-content/55 mt-0.5">
            Automatic uses a GPU whenever one is available and falls back cleanly to CPU otherwise.
          </p>
          <p v-if="deviceSaved" class="text-xs text-success mt-1" role="status">Saved — applies to model loads immediately.</p>
          <p v-if="deviceError" class="text-xs text-error mt-1" role="alert">{{ deviceError }}</p>
        </div>
        <select
          id="compute-device-select"
          v-model="computeDevice"
          class="select select-bordered select-sm w-52 flex-shrink-0"
          :disabled="locked || savingDevice"
          data-testid="compute-device-select"
          @change="saveComputeDevice"
        >
          <option value="auto">Automatic (GPU when available)</option>
          <option value="cuda">NVIDIA CUDA</option>
          <option value="directml">Windows DirectML</option>
          <option value="cpu">CPU only</option>
        </select>
      </div>

      <!-- Detected hardware & per-model device table -->
      <div v-if="hardware" class="rounded-box border border-base-300 bg-base-100 divide-y divide-base-300/70 text-sm">
        <div class="px-4 py-2.5 flex items-center justify-between gap-6">
          <span class="text-base-content/55">GPU</span>
          <span class="font-medium text-right">
            <template v-if="hardware.gpus?.length">
              <span v-for="(g, i) in hardware.gpus" :key="i" class="block">
                {{ g.name }}
                <span v-if="g.vram_total_mb" class="text-xs font-normal text-base-content/60">
                  ({{ formatGb(g.vram_total_mb) }} {{ g.unified_memory ? 'unified' : 'VRAM' }})
                </span>
              </span>
            </template>
            <span v-else class="text-base-content/60 font-normal">None detected</span>
          </span>
        </div>
        <div class="px-4 py-2.5 flex items-center justify-between gap-6">
          <span class="text-base-content/55">Processor &amp; memory</span>
          <span class="font-medium text-right tabular-nums">
            {{ hardware.cpu_cores }} cores · {{ formatGb(hardware.ram_total_mb) }} RAM
            <span v-if="hardware.disk_free_mb" class="text-xs font-normal text-base-content/60">
              · {{ formatGb(hardware.disk_free_mb) }} disk free
            </span>
          </span>
        </div>
        <div class="px-4 py-2.5 flex items-center justify-between gap-6">
          <span class="text-base-content/55">Search embeddings &amp; reranker</span>
          <span class="font-medium text-right">
            {{ modelDeviceLabel(hardware.compute?.embedding || hardware.compute?.planned) }}
            <span v-if="hardware.compute?.onnxruntime" class="text-xs font-normal text-base-content/55">
              ({{ hardware.compute.onnxruntime }})
            </span>
          </span>
        </div>
        <div v-if="hardware.compute?.transcription" class="px-4 py-2.5 flex items-center justify-between gap-6">
          <span class="text-base-content/55">Audio transcription (Whisper)</span>
          <span class="font-medium text-right">
            {{ modelDeviceLabel(hardware.compute.transcription.device) }}
            <span class="text-xs font-normal text-base-content/55">({{ hardware.compute.transcription.compute_type }})</span>
          </span>
        </div>
        <div class="px-4 py-2.5 flex items-center justify-between gap-6">
          <span class="text-base-content/55">Local LLMs (llama.cpp)</span>
          <span class="font-medium text-right uppercase text-xs tracking-wide">
            {{ hardware.recommended_llama_backend }}
          </span>
        </div>
      </div>

      <p
        v-if="hardware?.in_container && !hardware?.gpus?.length && computeDevice !== 'cpu'"
        class="text-xs text-base-content/60 leading-relaxed max-w-[60ch]"
      >
        Running in Docker with no GPU passed in. On a host with an NVIDIA GPU, start with
        <code class="font-mono">docker compose -f docker-compose.yml -f docker-compose.gpu.yml up -d</code>
        (or <code class="font-mono">--gpus all</code>) — GPU support is already built into the standard amd64 images.
      </p>
    </div>

    <!-- ── Deployment info ── -->
    <div class="pt-6 border-t border-base-300/60">
      <h3 class="text-sm font-semibold mb-1">Deployment</h3>
      <p class="text-xs text-base-content/55 leading-relaxed mb-4">
        Server configuration — set via <code class="text-xs">.env</code> or the environment, read-only here.
      </p>

      <dl class="divide-y divide-base-300/50 text-sm">
        <div class="flex items-center justify-between gap-8 py-3">
          <dt class="text-base-content/55">Deployment</dt>
          <dd class="font-medium flex items-center gap-1.5">
            <ShieldCheck v-if="systemInfo.offline_mode" :size="14" class="text-success" aria-hidden="true" />
            {{ systemInfo.offline_mode ? 'Air-gapped (offline mode)' : 'Standard' }}
          </dd>
        </div>
        <div class="flex items-center justify-between gap-8 py-3">
          <dt class="text-base-content/55">Database</dt>
          <dd class="font-medium">{{ systemInfo.db_backend === 'postgresql' ? 'PostgreSQL' : 'SQLite' }}</dd>
        </div>
        <div class="flex items-center justify-between gap-8 py-3">
          <dt class="text-base-content/55">Private collections</dt>
          <dd class="font-medium">{{ systemInfo.private_collections ? 'On' : 'Off' }}</dd>
        </div>
        <div class="flex items-center justify-between gap-8 py-3">
          <dt class="text-base-content/55">User</dt>
          <dd class="font-medium">{{ systemInfo.user_id || 'default' }}</dd>
        </div>
      </dl>

      <p v-if="systemInfo.offline_mode" class="text-xs text-base-content/50 mt-4 leading-relaxed max-w-[56ch]">
        {{ aiText('Cloud AI providers are disabled and models load from the local cache only.') }}
        This deployment makes no outbound connections beyond the endpoints configured on your network.
      </p>
    </div>

    <!-- ── Deployment Readiness inspector ── -->
    <div class="pt-6 border-t border-base-300/60 space-y-3" data-testid="readiness-panel">
      <div class="flex items-start justify-between gap-4">
        <div>
          <h3 class="text-sm font-semibold">Deployment readiness</h3>
          <p class="text-xs text-base-content/55 mt-1 leading-relaxed max-w-[56ch]">
            Verifies security posture, GPU acceleration, local models, OCR, audio, and storage health.
          </p>
        </div>
        <button
          type="button"
          class="btn btn-sm btn-outline flex-shrink-0"
          :disabled="loadingReadiness"
          data-testid="run-readiness-btn"
          @click="runReadiness"
        >
          <span v-if="loadingReadiness" class="loading loading-spinner loading-xs" aria-hidden="true"></span>
          {{ readiness ? 'Re-check' : 'Run check' }}
        </button>
      </div>

      <p v-if="readinessError" class="text-xs text-error" role="alert">{{ readinessError }}</p>

      <ul v-if="readiness?.checks?.length" class="rounded-box border border-base-300 bg-base-100 divide-y divide-base-300/70">
        <li v-for="c in readiness.checks" :key="c.id" class="px-4 py-2.5 flex items-start gap-2.5 text-xs">
          <Check v-if="c.status === 'pass'" :size="14" class="text-success flex-shrink-0 mt-0.5" aria-hidden="true" />
          <AlertTriangle v-else-if="c.status === 'warn'" :size="14" class="text-warning flex-shrink-0 mt-0.5" aria-hidden="true" />
          <X v-else :size="14" class="text-error flex-shrink-0 mt-0.5" aria-hidden="true" />
          <div class="min-w-0 flex-1">
            <div class="font-medium text-base-content">{{ c.title }}</div>
            <p class="text-base-content/65 mt-0.5 leading-relaxed">{{ c.detail }}</p>
            <p v-if="c.fix" class="text-base-content/55 mt-1">Fix: {{ c.fix }}</p>
          </div>
        </li>
      </ul>
    </div>

    <EnvironmentSettings />
  </div>
</template>

<script setup>
import { onMounted, ref, watch } from 'vue'
import { AlertTriangle, Check, RefreshCw, ShieldCheck, X } from 'lucide-vue-next'
import http from '../utils/http'
import { aiText } from '../utils/terminology'
import EnvironmentSettings from './EnvironmentSettings.vue'

const props = defineProps({
  systemInfo: { type: Object, required: true },
  locked: { type: Boolean, default: false },
  active: { type: Boolean, default: false },
  initialComputeDevice: { type: String, default: 'auto' },
})

const emit = defineEmits(['hardware-loaded', 'compute-changed'])

const hardware = ref(null)
const loadingHardware = ref(false)
const computeDevice = ref(props.initialComputeDevice || 'auto')
const savingDevice = ref(false)
const deviceSaved = ref(false)
const deviceError = ref('')

const readiness = ref(null)
const loadingReadiness = ref(false)
const readinessError = ref('')

watch(() => props.initialComputeDevice, (val) => {
  if (val) computeDevice.value = val
})

const formatGb = (mb) => {
  const n = Number(mb || 0)
  if (n <= 0) return '0 GB'
  const gb = n / 1024
  return gb >= 10 ? `${Math.round(gb)} GB` : `${gb.toFixed(1)} GB`
}

const modelDeviceLabel = (dev) => {
  if (!dev) return 'CPU'
  return { cuda: 'GPU (CUDA)', directml: 'GPU (DirectML)', metal: 'GPU (Metal)', cpu: 'CPU' }[dev] || dev
}

const loadHardware = async (refresh = false) => {
  loadingHardware.value = true
  try {
    const { data } = await http.get('/api/system/hardware', {
      params: refresh ? { refresh: true } : undefined,
      quiet: true,
    })
    hardware.value = data
    if (data?.compute?.setting) computeDevice.value = data.compute.setting
    emit('hardware-loaded', data)
  } catch {
    // Non-fatal on older servers
  } finally {
    loadingHardware.value = false
  }
}

const saveComputeDevice = async () => {
  savingDevice.value = true
  deviceError.value = ''
  deviceSaved.value = false
  try {
    const { data } = await http.post('/api/config', { compute_device: computeDevice.value })
    if (data?.success === false) {
      deviceError.value = (data.errors || []).join(' ') || 'Could not update compute device.'
      return
    }
    deviceSaved.value = true
    setTimeout(() => { deviceSaved.value = false }, 5000)
    emit('compute-changed', computeDevice.value)
    await loadHardware(true)
  } catch (err) {
    deviceError.value = err?.message || 'Could not save compute device.'
  } finally {
    savingDevice.value = false
  }
}

const runReadiness = async () => {
  loadingReadiness.value = true
  readinessError.value = ''
  try {
    const { data } = await http.get('/api/system/readiness')
    readiness.value = data
  } catch (err) {
    readinessError.value = err?.message || 'Could not run readiness check.'
  } finally {
    loadingReadiness.value = false
  }
}

watch(() => props.active, (isActive) => {
  if (isActive && !hardware.value) loadHardware(false)
})

onMounted(() => {
  loadHardware(false)
})
</script>
