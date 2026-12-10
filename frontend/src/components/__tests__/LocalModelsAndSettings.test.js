import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { mount, flushPromises } from '@vue/test-utils'
import { createPinia, setActivePinia } from 'pinia'

const httpGet = vi.fn()
const httpPost = vi.fn()
const httpDelete = vi.fn()

vi.mock('../../utils/http', () => ({
  default: {
    get: (...a) => httpGet(...a),
    post: (...a) => httpPost(...a),
    delete: (...a) => httpDelete(...a),
  },
}))

import LocalModelsSettings from '../LocalModelsSettings.vue'
import SystemHardwareSettings from '../SystemHardwareSettings.vue'
import SettingsTab from '../SettingsTab.vue'

const SAMPLE_STATUS = {
  hardware: {
    os: 'linux',
    arch: 'x86_64',
    in_container: true,
    cpu_cores: 16,
    ram_total_mb: 32768,
    ram_available_mb: 24000,
    disk_free_mb: 102400,
    gpus: [{ name: 'NVIDIA RTX 4080', vendor: 'nvidia', backend: 'cuda', vram_total_mb: 16384, vram_free_mb: 15000, unified_memory: false }],
    vram_total_mb: 16384,
    unified_memory: false,
    recommended_llama_backend: 'cuda',
    summary: 'NVIDIA RTX 4080 (16 GB VRAM) · 32 GB RAM',
    compute: {
      setting: 'auto',
      gpus: ['NVIDIA RTX 4080 (16384 MiB)'],
      onnxruntime: 'onnxruntime-gpu 1.29.0',
      planned: 'cuda',
      embedding: 'cuda',
      reranker: 'cuda',
      transcription: { device: 'cuda', compute_type: 'float16' },
    },
  },
  runtime: {
    installed: true,
    version: 'b5120',
    backend: 'cuda',
    running: false,
    managed_running: false,
    loaded_model: null,
    base_url: 'http://127.0.0.1:8089/v1',
    port: 8089,
    install_progress: { status: 'idle', percent: 0 },
  },
  downloaded: [
    {
      id: 'qwen3-8b',
      filename: 'Qwen3-8B-Q6_K.gguf',
      name: 'Qwen 3 8B',
      quant: 'Q6_K',
      size_gb: 6.7,
      fit: 'gpu',
      fit_label: 'Fits in GPU',
      estimated_tps: 48.2,
      active: false,
    },
  ],
  downloads: [],
  catalog: [
    {
      id: 'qwen3-14b',
      name: 'Qwen 3 14B',
      summary: 'Strong reasoning and synthesis.',
      repo_id: 'Qwen/Qwen3-14B-GGUF',
      params_b: 14.8,
      tools: true,
      vision: false,
      selected_quant: 'Q4_K_M',
      size_gb: 9.0,
      fit: 'gpu',
      fit_label: 'Fits in GPU',
      recommended_ctx: 32768,
      estimated_tps: 31.0,
      recommended_for_hardware: true,
      installed: false,
      quants: [{ quant: 'Q4_K_M', size_gb: 9.0, fit: 'gpu', fit_label: 'Fits in GPU', recommended_ctx: 32768, estimated_tps: 31.0 }],
    },
    {
      id: 'llama-3.3-70b',
      name: 'Llama 3.3 70B Instruct',
      summary: 'Frontier-class open model.',
      repo_id: 'bartowski/Llama-3.3-70B-Instruct-GGUF',
      params_b: 70.6,
      tools: true,
      vision: false,
      selected_quant: 'Q4_K_M',
      size_gb: 42.5,
      fit: 'too_large',
      fit_label: 'Too large for this system',
      recommended_ctx: 16384,
      estimated_tps: null,
      recommended_for_hardware: false,
      installed: false,
      quants: [{ quant: 'Q4_K_M', size_gb: 42.5, fit: 'too_large', fit_label: 'Too large for this system', recommended_ctx: 16384, estimated_tps: null }],
    },
  ],
  settings: { ctx_size: 0, gpu_layers: -1, idle_unload_minutes: 15 },
}

describe('LocalModelsSettings, SystemHardwareSettings & improved SettingsTab', () => {
  beforeEach(() => {
    setActivePinia(createPinia())
    localStorage.clear()
    httpGet.mockReset()
    httpPost.mockReset()
    httpDelete.mockReset()
    httpGet.mockImplementation((url) => {
      if (url === '/api/local-models/status') return Promise.resolve({ data: SAMPLE_STATUS })
      if (url === '/api/system/hardware') return Promise.resolve({ data: SAMPLE_STATUS.hardware })
      if (url === '/api/system/readiness') {
        return Promise.resolve({
          data: {
            ready: true,
            checks: [{ id: 'compute', title: 'GPU', status: 'pass', detail: 'Models use the GPU (NVIDIA RTX 4080).' }],
          },
        })
      }
      if (url === '/api/system/settings-sources') return Promise.resolve({ data: { environment: [], overridden: [] } })
      if (url === '/api/config') return Promise.resolve({ data: { compute_device: 'auto', embedding_provider: 'local', embedding_model: 'all-MiniLM-L6-v2' } })
      if (url === '/api/embedding/providers') return Promise.resolve({ data: { providers: [{ id: 'local', label: 'Built-in', default_model: 'all-MiniLM-L6-v2', models: [] }] } })
      if (url === '/api/user/me') return Promise.resolve({ data: { db_backend: 'sqlite', private_collections: false, user_id: 'default' } })
      if (url === '/health') return Promise.resolve({ data: { offline_mode: false } })
      if (url === '/api/agent/config') return Promise.resolve({ data: { providers: {} } })
      if (url === '/api/ai/deployment') return Promise.resolve({ data: { configured: false } })
      return Promise.resolve({ data: {} })
    })
    httpPost.mockResolvedValue({ data: { success: true, base_url: 'http://127.0.0.1:8089/v1', loaded_model: 'qwen3-8b' } })
  })

  afterEach(() => {
    vi.restoreAllMocks()
  })

  it('renders detected GPU, hardware-matched catalog, and activates a downloaded local model', async () => {
    const wrapper = mount(LocalModelsSettings, { props: { active: true } })
    await flushPromises()

    expect(wrapper.get('[data-testid="local-models-hardware"]').text()).toContain('NVIDIA RTX 4080')
    expect(wrapper.get('[data-testid="catalog-model-qwen3-14b"]').text()).toContain('Recommended for your system')
    // Default filter "Fits this system" hides too_large models
    expect(wrapper.find('[data-testid="catalog-model-llama-3.3-70b"]').exists()).toBe(false)

    // Activate downloaded model
    await wrapper.get('[data-testid="installed-gguf-qwen3-8b"] button').trigger('click')
    await flushPromises()
    expect(httpPost).toHaveBeenCalledWith('/api/local-models/use', { model_id: 'qwen3-8b' }, expect.any(Object))
    expect(wrapper.emitted('activated')).toBeTruthy()
  })

  it('displays GPU status, saves compute_device changes, and runs readiness checks in SystemHardwareSettings', async () => {
    const wrapper = mount(SystemHardwareSettings, {
      props: { systemInfo: { db_backend: 'sqlite', private_collections: false, user_id: 'default', offline_mode: false }, active: true },
    })
    await flushPromises()

    expect(wrapper.text()).toContain('NVIDIA RTX 4080')
    expect(wrapper.text()).toContain('GPU (CUDA)')

    await wrapper.get('[data-testid="compute-device-select"]').setValue('cpu')
    await flushPromises()
    expect(httpPost).toHaveBeenCalledWith('/api/config', { compute_device: 'cpu' })

    await wrapper.get('[data-testid="run-readiness-btn"]').trigger('click')
    await flushPromises()
    expect(wrapper.get('[data-testid="readiness-panel"]').text()).toContain('Models use the GPU')
  })

  it('supports instant settings search across sections and auto-enables Advanced when jumping to an advanced setting', async () => {
    const wrapper = mount(SettingsTab)
    await flushPromises()

    expect(wrapper.get('[data-testid="settings-overview-strip"]').text()).toContain('NVIDIA RTX 4080')
    expect(wrapper.find('[data-testid="settings-nav-local-models"]').exists()).toBe(true)

    const searchInput = wrapper.get('[data-testid="settings-search-input"]')
    await searchInput.setValue('chunk')
    const results = wrapper.get('[data-testid="settings-search-results"]')
    expect(results.text()).toContain('Chunking & passage size')
    expect(results.text()).toContain('Advanced')

    await results.get('button').trigger('click')
    expect(wrapper.get('[data-testid="settings-nav-indexing"]').attributes('aria-current')).toBe('true')
  })
})
