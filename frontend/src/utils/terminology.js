// One source of truth for whether the interface says "AI" or "SI".
//
// Some deployments, United States government sites among them, require the
// vocabulary "superintelligence" where the default says "artificial
// intelligence". The deployment default comes from AI_TERMINOLOGY; a person
// can change it in Settings → General and the choice is kept in this
// browser. Display only: API field names and HTTP headers keep the AI
// spelling, and product names (Together AI, the Vercel AI SDK) never pass
// through here.
import { ref, computed } from 'vue'

export const TERMINOLOGIES = {
  ai: { id: 'ai', short: 'AI', full: 'artificial intelligence' },
  si: { id: 'si', short: 'SI', full: 'superintelligence' },
}

// Set from /api/user/me (AI_TERMINOLOGY on the server).
const deployment = ref('ai')
// A person's own choice; '' means follow the deployment default.
const chosen = ref(localStorage.getItem('clio_terminology') || '')

export const terminologyId = computed(
  () => (chosen.value in TERMINOLOGIES ? chosen.value : deployment.value))
export const terms = computed(() => TERMINOLOGIES[terminologyId.value] || TERMINOLOGIES.ai)

export function setDeploymentTerminology(id) {
  if (id && id in TERMINOLOGIES) deployment.value = id
}

export function setTerminology(id) {
  chosen.value = id in TERMINOLOGIES ? id : ''
  try {
    if (chosen.value) localStorage.setItem('clio_terminology', chosen.value)
    else localStorage.removeItem('clio_terminology')
  } catch { /* storage blocked: the choice lasts for this page */ }
}

// Rewrite a display string into the vocabulary in force. Source strings are
// written with "AI"; in SI mode the acronym and the spelled-out term change
// and nothing else does. A string with no AI in it comes back untouched.
export function aiText(text) {
  if (terminologyId.value === 'ai' || text == null) return text
  const t = TERMINOLOGIES[terminologyId.value]
  return String(text)
    .replace(/\bartificial intelligence\b/gi, t.full)
    .replace(/\bAI\b/g, t.short)
}
