import { describe, it, expect, vi, beforeEach } from 'vitest'
import { createPinia, setActivePinia } from 'pinia'

vi.mock('../../utils/http', () => ({ default: { get: vi.fn(), post: vi.fn() } }))
import http from '../../utils/http'
import { useStatsStore } from '../statsStore'
import { useCollectionStore } from '../collectionStore'

// One request in flight was shared by every caller, whichever collection it
// was for. Opening a collection while the previous one's counts were still
// being fetched gave it those counts: the collection just filled with the
// sample documents read "is empty" until the next poll.
let pending
beforeEach(() => {
  setActivePinia(createPinia())
  pending = []
  http.get.mockImplementation((url) => new Promise((resolve, reject) => { pending.push({ url, resolve, reject }) }))
})

const answer = (collectionId, documents) => {
  for (const request of pending.filter(r => r.url.includes(collectionId))) {
    request.resolve({ data: request.url.startsWith('/health')
      ? { offline_mode: false }
      : { total_documents: documents, total_pages: documents, total_chunks: documents * 3 } })
  }
}

describe('collection counts', () => {
  it('are fetched for the collection now open, not borrowed from the one before', async () => {
    const collections = useCollectionStore()
    const stats = useStatsStore()
    collections.currentCollectionId = 'default'
    const first = stats.fetchStats()

    collections.currentCollectionId = 'samples'
    const second = stats.fetchStats()
    expect(pending.some(r => r.url.includes('samples'))).toBe(true)

    answer('samples', 4)
    await second
    expect([stats.documents, stats.chunks, stats.loaded]).toEqual([4, 12, true])

    // The earlier collection answers late: it is not the one on screen.
    answer('default', 0)
    await first
    expect(stats.documents).toBe(4)
  })

  it('are not the last collection\'s numbers while the new ones are fetched', async () => {
    const collections = useCollectionStore()
    const stats = useStatsStore()
    collections.currentCollectionId = 'big'
    const loaded = stats.fetchStats()
    answer('big', 900)
    await loaded
    expect(stats.documents).toBe(900)

    collections.currentCollectionId = 'new'
    stats.fetchStats()

    expect([stats.documents, stats.loaded]).toEqual([0, false])
  })

  it('say when they could not be read, which is not the same as zero', async () => {
    const collections = useCollectionStore()
    const stats = useStatsStore()
    collections.currentCollectionId = 'lab'
    const attempt = stats.fetchStats()
    for (const request of pending) request.reject({ status: 500, message: 'Server error' })
    await attempt

    expect([stats.loaded, stats.failed]).toEqual([false, true])

    const again = stats.fetchStats()
    answer('lab', 2)
    await again
    expect([stats.loaded, stats.failed, stats.documents]).toEqual([true, false, 2])
  })
})
