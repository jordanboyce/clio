import { ref, computed } from 'vue'
import { defineStore } from 'pinia'
import http from '../utils/http'
import { setDeploymentTerminology } from '../utils/terminology'

export const useUserStore = defineStore('user', () => {
  const userId = ref('')
  const displayName = ref('')
  const privateCollections = ref(false)
  const dbBackend = ref('sqlite')
  const isAdmin = ref(false)
  // Whether the Admin tab is available: admins under private collections,
  // everyone on an open (shared-appliance) deployment, off when ADMIN_UI_ENABLED=false.
  const adminConsole = ref(false)
  const clioProfile = ref('standard')
  const readOnlyMode = ref(false)
  const adminUiEnabled = ref(true)
  const requireAiDisclaimer = ref(false)
  const aiDisclaimerText = ref('')
  const loaded = ref(false)

  // Governance state from /api/user/me: whether this person still has to
  // accept the acceptable-use policy, what the scanner does on upload, and
  // the label vocabulary (server-authoritative, mirrored in utils/governance).
  const aup = ref({ enabled: false, required: false, version: '1', accepted: false, accepted_at: null })
  const contentPolicyAction = ref('flag')
  const sensitivityLevels = ref(['public', 'internal', 'confidential', 'restricted'])
  // Classification markings on offer ({id, label, description, local_only}),
  // and whether this server embeds with a provider outside the network.
  const classifications = ref([])
  const embeddingExternal = ref(false)
  // Set by anything that wants the policy shown on demand (sidebar link).
  const aupOpen = ref(false)
  // Per-collection storage cap in bytes (0 = unlimited).
  const collectionStorageLimitBytes = ref(0)

  const isPrivateMode = computed(() => privateCollections.value)
  // The modal takes over until accepted; it can also be opened voluntarily.
  const mustAcceptAup = computed(() => aup.value.required && !aup.value.accepted)

  async function loadCurrentUser() {
    try {
      const response = await http.get('/api/user/me')
      userId.value = response.data.user_id
      displayName.value = response.data.display_name
      privateCollections.value = response.data.private_collections
      dbBackend.value = response.data.db_backend
      isAdmin.value = response.data.is_admin || false
      adminConsole.value = response.data.admin_console ?? isAdmin.value
      clioProfile.value = response.data.clio_profile || 'standard'
      readOnlyMode.value = !!response.data.read_only_mode
      adminUiEnabled.value = response.data.admin_ui_enabled ?? true
      requireAiDisclaimer.value = !!response.data.require_ai_disclaimer
      aiDisclaimerText.value = response.data.ai_disclaimer_text || ''
      if (response.data.aup) aup.value = response.data.aup
      contentPolicyAction.value = response.data.content_policy_action || 'flag'
      if (Array.isArray(response.data.sensitivity_levels)) {
        sensitivityLevels.value = response.data.sensitivity_levels
      }
      classifications.value = Array.isArray(response.data.classifications) ? response.data.classifications : []
      embeddingExternal.value = !!response.data.embedding_external
      collectionStorageLimitBytes.value = response.data.collection_storage_limit_bytes || 0
      // The deployment's display vocabulary (AI_TERMINOLOGY); a person's own
      // choice, when one was made, wins in utils/terminology.
      setDeploymentTerminology(response.data.ai_terminology)
      loaded.value = true
    } catch (err) {
      console.error('Failed to load user info:', err)
      // Fallback for single-user mode
      userId.value = 'default'
      displayName.value = 'Default User'
      privateCollections.value = false
      dbBackend.value = 'sqlite'
      isAdmin.value = false
      adminConsole.value = false
      loaded.value = true
    }
  }

  async function acceptAup() {
    const response = await http.post('/api/aup/accept')
    aup.value = { ...aup.value, ...response.data }
    aupOpen.value = false
    return response.data
  }

  function openAup() {
    aupOpen.value = true
  }

  return {
    userId,
    displayName,
    privateCollections,
    dbBackend,
    isAdmin,
    adminConsole,
    clioProfile,
    readOnlyMode,
    adminUiEnabled,
    requireAiDisclaimer,
    aiDisclaimerText,
    loaded,
    aup,
    aupOpen,
    contentPolicyAction,
    sensitivityLevels,
    classifications,
    embeddingExternal,
    collectionStorageLimitBytes,
    isPrivateMode,
    mustAcceptAup,
    loadCurrentUser,
    acceptAup,
    openAup,
  }
})
