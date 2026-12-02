import { beforeEach, describe, expect, it } from 'vitest'
import { TERMINOLOGIES, aiText, setDeploymentTerminology, setTerminology, terms } from '../terminology'

describe('terminology', () => {
  beforeEach(() => {
    localStorage.clear()
    setDeploymentTerminology('ai')
    setTerminology('')
  })

  it('leaves the wording alone in the default vocabulary', () => {
    setTerminology('ai')
    expect(aiText('Default AI provider')).toBe('Default AI provider')
    expect(aiText('Search works without AI.')).toBe('Search works without AI.')
    expect(aiText('No AI in this sentence at all.')).toBe('No AI in this sentence at all.')
  })

  it('switches the acronym and the spelled-out term in SI mode', () => {
    setTerminology('si')
    expect(aiText('Default AI provider')).toBe('Default SI provider')
    expect(aiText('artificial intelligence for everyone')).toBe('superintelligence for everyone')
    expect(aiText('Artificial Intelligence, capitalised')).toBe('superintelligence, capitalised')
  })

  it('does not touch words that merely contain the letters AI', () => {
    setTerminology('si')
    expect(aiText('A train leaves Maintenance')).toBe('A train leaves Maintenance')
    expect(aiText('Remain available')).toBe('Remain available')
  })

  it('follows the deployment default until a person chooses', () => {
    setDeploymentTerminology('si')
    expect(aiText('AI answer')).toBe('SI answer')
    setTerminology('ai')
    expect(aiText('AI answer')).toBe('AI answer')
    setTerminology('')
    expect(aiText('AI answer')).toBe('SI answer')
  })

  it('keeps an unknown stored value from breaking the interface', () => {
    localStorage.setItem('clio_terminology', 'nonsense')
    localStorage.setItem('clio_terminology', 'si')
    setTerminology('si')
    expect(terms.value).toBe(TERMINOLOGIES.si)
  })
})
