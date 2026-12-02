import { describe, expect, it } from 'vitest'
import { pageTitle, titleParts, viewLabel } from '../pageTitle'

describe('the browser tab says which view and which collection', () => {
  it('names the view in the words on the ribbon', () => {
    expect(viewLabel('chat')).toBe('Ask')
    expect(viewLabel('search')).toBe('Find')
    expect(viewLabel('mcp')).toBe('Connect')
    expect(viewLabel('generate')).toBe('Reports')
    expect(viewLabel('settings')).toBe('Settings')
  })

  it('names the Library view that is open', () => {
    expect(viewLabel('research')).toBe('Library')
    expect(viewLabel('research', 'map')).toBe('Citation map')
    expect(viewLabel('research', 'write')).toBe('Cite & check')
    expect(viewLabel('research', 'no-such-view')).toBe('Library')
  })

  it('adds the collection to the views that work on it', () => {
    expect(pageTitle({ tab: 'search', collectionName: 'Agency records' })).toBe('Find · Agency records · Clio')
    expect(pageTitle({ tab: 'research', researchView: 'reviews', collectionName: 'Agency records' }))
      .toBe('Reviews · Agency records · Clio')
  })

  it('leaves the collection out of views about the deployment', () => {
    expect(pageTitle({ tab: 'settings', collectionName: 'Agency records' })).toBe('Settings · Clio')
    expect(pageTitle({ tab: 'admin', collectionName: 'Agency records' })).toBe('Administration · Clio')
    expect(pageTitle({ tab: 'collections', collectionName: 'Agency records' })).toBe('Collections · Clio')
  })

  it('is still a title before anything has loaded', () => {
    expect(pageTitle({ tab: 'chat' })).toBe('Ask · Clio')
    expect(pageTitle({ tab: 'no-such-tab' })).toBe('Clio')
    expect(pageTitle()).toBe('Clio')
    expect(titleParts({ tab: 'chat', collectionName: '  Agency records ' })).toEqual(['Ask', 'Agency records'])
  })
})
