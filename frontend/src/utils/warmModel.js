import http from './http'
import { buildProviderHeaders, getAPIProviderName } from './aiProviders'

// A local model (Ollama) is unloaded after a few idle minutes, and loading it
// again costs seconds to most of a minute before the answer's first word.
// Asking the server to load it when the person starts typing moves that wait
// into the typing. Only the model's name is sent; hosted models have nothing
// to load, so nothing is sent for them.

const WARM_AGAIN_MS = 60_000
const lastWarm = new Map()

/** Load the answer model ahead of the question. Fire and forget, at most
 *  once a minute per model; never throws. */
export function warmAnswerModel(providerId, model = null, now = Date.now()) {
  if (!providerId || getAPIProviderName(providerId) !== 'ollama') return false
  const headers = buildProviderHeaders(providerId, model)
  const key = `${headers['X-AI-Base-URL'] || ''}|${headers['X-Ollama-Model'] || ''}`
  if (now - (lastWarm.get(key) ?? -Infinity) < WARM_AGAIN_MS) return false
  lastWarm.set(key, now)
  Promise.resolve()
    .then(() => http.post('/api/chat/warm', { provider: 'ollama' }, { headers }))
    .catch(() => { /* the question itself reports a model that is not there */ })
  return true
}

/** For tests. */
export function _resetWarmModel() {
  lastWarm.clear()
}
