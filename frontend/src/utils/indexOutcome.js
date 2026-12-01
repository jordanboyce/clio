// What an index job says about the files it did not index.
//
// Two different things, kept apart. A failure is a file something went wrong
// with, and it can usually be retried. A file with nothing to index was read
// without trouble and holds nothing to search: an icon, an empty file. In a
// folder of code those are most of what is left out, and a list of two
// hundred of them buries the three files that do need a look.

// kind (from the job's nothing_to_index) -> how to say it, and what would change it.
const NOTHING = {
  picture: {
    one: 'picture with no text',
    many: 'pictures with no text',
    hint: 'To have pictures described so they can be found, choose a vision model in Settings, Features.',
  },
  picture_unreferenced: {
    one: 'picture no document points at',
    many: 'pictures no document points at',
    hint: 'The vision model is asked only about pictures a document in the folder refers to. To have one of these described, add it by hand.',
  },
  picture_unread: {
    one: 'picture this server cannot read',
    many: 'pictures this server cannot read',
    hint: 'To read them, turn on OCR or choose a vision model in Settings, Features, then sync again.',
  },
  empty: { one: 'empty file', many: 'empty files', hint: '' },
  no_text: { one: 'file with no text', many: 'files with no text', hint: '' },
}

// { count, parts: [{ kind, count, label, hint, examples, more }], text }
export function nothingToIndex(summary) {
  const raw = summary?.nothing_to_index
  const count = Number(raw?.count) || 0
  if (!count) return { count: 0, parts: [], text: '' }
  const kinds = raw.kinds || {}
  const parts = Object.keys(kinds)
    .filter((kind) => kinds[kind] > 0)
    .sort((a, b) => kinds[b] - kinds[a] || a.localeCompare(b))
    .map((kind) => {
      const words = NOTHING[kind] || NOTHING.no_text
      const n = kinds[kind]
      const examples = raw.examples?.[kind] || []
      return {
        kind,
        count: n,
        label: `${n.toLocaleString()} ${n === 1 ? words.one : words.many}`,
        hint: words.hint,
        examples,
        more: Math.max(0, n - examples.length),
      }
    })
  return {
    count,
    parts,
    text: `${count.toLocaleString()} had nothing to index: ${parts.map((p) => p.label).join(', ')}`,
  }
}

// Failures that share a reason and a fix, largest group first, so one cause
// reads as one line however many files it took.
export function groupFailures(files) {
  const groups = new Map()
  for (const file of files || []) {
    const reason = file.reason || file.error || 'It could not be indexed.'
    const fix = file.fix || ''
    const key = `${reason}\n${fix}`
    if (!groups.has(key)) groups.set(key, { key, reason, fix, items: [] })
    groups.get(key).items.push(file)
  }
  return [...groups.values()].sort((a, b) => b.items.length - a.items.length)
}
