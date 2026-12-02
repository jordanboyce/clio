import { describe, expect, it } from 'vitest'
import { countOf, formatAgo, formatDate, formatDateTime } from '../format'

describe('counts read as a person would write them', () => {
  it('uses the singular for one and the plural otherwise', () => {
    expect(countOf(1, 'source')).toBe('1 source')
    expect(countOf(0, 'source')).toBe('0 sources')
    expect(countOf(2, 'source')).toBe('2 sources')
  })

  it('takes an irregular plural', () => {
    expect(countOf(1, 'entry', 'entries')).toBe('1 entry')
    expect(countOf(3, 'entry', 'entries')).toBe('3 entries')
  })

  it('treats a missing count as none', () => {
    expect(countOf(undefined, 'passage')).toBe('0 passages')
    expect(countOf(null, 'passage')).toBe('0 passages')
    expect(countOf('4', 'passage')).toBe('4 passages')
  })
})

describe('dates are written one way', () => {
  const noon = new Date(2026, 11, 2, 12, 0, 0)

  it('writes a day with its year', () => {
    expect(formatDate(noon)).toContain('2026')
    expect(formatDate(noon)).toBe(formatDate(noon.toISOString()))
  })

  it('reads server timestamps in seconds and browser ones in milliseconds', () => {
    const ms = noon.getTime()
    expect(formatDate(ms / 1000)).toBe(formatDate(ms))
    expect(formatDateTime(ms / 1000)).toBe(formatDateTime(ms))
  })

  it('writes a moment with the day and the time', () => {
    const text = formatDateTime(noon)
    expect(text).toContain('2026')
    expect(text).toMatch(/12/)
    expect(text.length).toBeGreaterThan(formatDate(noon).length)
  })

  it('prints a dash, or the fallback asked for, when there is no date', () => {
    for (const nothing of [null, undefined, '', 'not a date']) {
      expect(formatDate(nothing)).toBe('—')
      expect(formatDateTime(nothing, '')).toBe('')
      expect(formatAgo(nothing, { fallback: 'never' })).toBe('never')
    }
  })
})

describe('how long ago', () => {
  const now = new Date(2026, 11, 2, 12, 0, 0).getTime()
  const ago = (seconds) => formatAgo(now - seconds * 1000, { now })

  it('counts minutes, hours and days in words', () => {
    expect(ago(5)).toBe('just now')
    expect(ago(60)).toBe('1 minute ago')
    expect(ago(5 * 60)).toBe('5 minutes ago')
    expect(ago(60 * 60)).toBe('1 hour ago')
    expect(ago(3 * 60 * 60)).toBe('3 hours ago')
    expect(ago(24 * 60 * 60)).toBe('1 day ago')
    expect(ago(29 * 24 * 60 * 60)).toBe('29 days ago')
  })

  it('gives the date once it is a month old', () => {
    const then = now - 40 * 24 * 60 * 60 * 1000
    expect(formatAgo(then, { now })).toBe(formatDate(then))
  })

  it('never reports the future as a negative age', () => {
    expect(formatAgo(now + 60000, { now })).toBe('just now')
  })
})
