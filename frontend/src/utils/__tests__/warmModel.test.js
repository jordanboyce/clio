import { describe, it, expect, vi, beforeEach } from 'vitest'

vi.mock('../http', () => ({ default: { post: vi.fn(() => Promise.resolve({ data: { loading: true } })) } }))
vi.mock('../aiProviders', () => ({
  getAPIProviderName: (id) => id,
  buildProviderHeaders: (id, model) => ({ 'X-Ollama-Model': model || 'llama3.2:3b' }),
}))
import http from '../http'
import { warmAnswerModel, _resetWarmModel } from '../warmModel'

// A local model unloads when idle; the page asks for it while the question
// is typed. Once a minute per model is plenty, and hosted models get nothing.
describe('warmAnswerModel', () => {
  beforeEach(() => {
    _resetWarmModel()
    http.post.mockClear()
  })

  it('asks the server to load a local model, once a minute at most', async () => {
    expect(warmAnswerModel('ollama', null, 0)).toBe(true)
    expect(warmAnswerModel('ollama', null, 30_000)).toBe(false)
    expect(warmAnswerModel('ollama', null, 61_000)).toBe(true)
    await Promise.resolve()
    expect(http.post).toHaveBeenCalledTimes(2)
    expect(http.post).toHaveBeenCalledWith('/api/chat/warm', { provider: 'ollama' },
      { headers: { 'X-Ollama-Model': 'llama3.2:3b' } })
  })

  it('treats another model as its own', () => {
    expect(warmAnswerModel('ollama', 'a', 0)).toBe(true)
    expect(warmAnswerModel('ollama', 'b', 0)).toBe(true)
  })

  it('sends nothing for a hosted model or no model', async () => {
    expect(warmAnswerModel('anthropic', null, 0)).toBe(false)
    expect(warmAnswerModel(null, null, 0)).toBe(false)
    await Promise.resolve()
    expect(http.post).not.toHaveBeenCalled()
  })

  it('never throws when the server refuses', async () => {
    http.post.mockImplementationOnce(() => Promise.reject(new Error('offline')))
    expect(warmAnswerModel('ollama', null, 0)).toBe(true)
    await new Promise(r => setTimeout(r, 0))
  })
})
