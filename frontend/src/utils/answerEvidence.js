import { marked } from 'marked'
import DOMPurify from 'dompurify'

// Source links stay on this deployment, even when history contains an old host.
export function sourceHref(source) {
  try {
    const url = new URL(source.page_url || source.pdf_url, window.location.origin)
    const expected = `/documents/${encodeURIComponent(source.document_id)}/pdf`
    if (url.pathname !== expected || !['http:', 'https:'].includes(url.protocol)) return ''
    return `${url.pathname}${url.search}${url.hash}`
  } catch { return '' }
}

// The thumbnail of the cited page, on this deployment. Empty when the server
// sent none (formats with no page rendering) or the URL is not the preview
// endpoint for this document.
export function previewHref(source) {
  if (!source?.preview_url) return ''
  try {
    const url = new URL(source.preview_url, window.location.origin)
    const expected = `/documents/${encodeURIComponent(source.document_id)}/preview`
    if (url.pathname !== expected || !['http:', 'https:'].includes(url.protocol)) return ''
    return `${url.pathname}${url.search}`
  } catch { return '' }
}

// A figure extracted from the cited page, on this deployment. Empty when the
// URL is not the figures endpoint for this document.
export function figureHref(source, figure) {
  if (!figure?.url || !source?.document_id) return ''
  try {
    const url = new URL(figure.url, window.location.origin)
    const prefix = `/documents/${encodeURIComponent(source.document_id)}/figures/`
    const number = url.pathname.startsWith(prefix) ? url.pathname.slice(prefix.length) : ''
    if (!/^\d+$/.test(number) || !['http:', 'https:'].includes(url.protocol)) return ''
    return `${url.pathname}${url.search}`
  } catch { return '' }
}

// Alt text for a figure: its caption when the document gave one, else where
// it sits, so a reader who cannot see it still knows what the link opens.
export function figureAlt(source, figure) {
  if (figure?.caption) return figure.caption
  const page = figure?.page_number || source?.page_number
  const where = page ? ` on page ${page}` : ''
  return `Figure ${figure?.figure_number || ''}${where} of ${source?.filename || 'the source'}`.replace('Figure  ', 'Figure ')
}

// Alt text for a page thumbnail: what the picture is of, for a reader who
// cannot see it. The passage itself is read out next to it.
export function previewAlt(source) {
  const page = source?.page_number
  return page && source?.source_format === 'pdf'
    ? `Page ${page} of ${source.filename}`
    : `Preview of ${source?.filename || 'the source'}`
}

// A bracket that starts with "Source N" and may continue with more sources or
// a restated location. Bare numbers in brackets ("[2]") are left alone: they
// are too ambiguous to turn into evidence links.
const CITATION_GROUP = /\[Source\s+\d+(?:\s*[,;:](?:\s*Source)?[^\]]*)?\]/gi

// Whether an answer ties anything to a source at all.
export function citesASource(text) {
  return new RegExp(CITATION_GROUP.source, 'i').test(String(text || ''))
}

// The first few distinct files among the passages, in the order retrieval ranked them.
export function closestFiles(sources = [], limit = 3) {
  return [...new Set((sources || []).map(s => s?.filename).filter(Boolean))].slice(0, limit)
}

// C4: what the server's check found (services/answer_check.py), by the n-th
// citation in the answer. The mark goes after the last citation of the
// sentence and opens the first passage it cites.
function unsupportedNote(failure) {
  const note = document.createElement('button')
  note.type = 'button'
  note.className = 'answer-unsupported text-warning text-xs underline decoration-dotted px-1'
  note.dataset.sourceNumber = String(failure.reason === 'no_such_source' ? '' : failure.sources[0] || '')
  const what = (failure.missing || []).join(', ')
  if (failure.reason === 'no_such_source') {
    note.title = `This sentence cites a source that is not in the answer: ${what}`
    note.textContent = 'source not found'
  } else if (failure.reason === 'polarity_mismatch') {
    note.title = `Polarity or restriction differs from the cited passage: ${what}`
    note.textContent = 'polarity differs from cited passage'
  } else {
    note.title = `Not found in the cited passage: ${what}`
    note.textContent = 'not found in the cited passage'
  }
  return note
}

function unverifiedSynthesisNote(claim) {
  const badge = document.createElement('span')
  badge.className = 'inline-unverified-synthesis text-warning/90 text-[11px] font-mono ms-1 whitespace-nowrap'
  badge.dataset.testid = 'inline-unverified-synthesis'
  const what = (claim.missing || []).join(', ')
  badge.title = what
    ? `Uncited specifics not found in retrieved passages: ${what}`
    : 'Uncited claim not directly bound to a retrieved passage'
  badge.textContent = '[Unverified Synthesis]'
  return badge
}

export function renderEvidenceMarkdown(text, sources = [], checks = [], uncited = []) {
  const failed = new Map((checks || []).map(f => [f.group, f]))
  let group = -1
  const root = document.createElement('div')
  root.innerHTML = DOMPurify.sanitize(marked.parse(String(text || ''), { gfm: true, breaks: true }), {
    FORBID_TAGS: ['button', 'input', 'form', 'textarea', 'select'],
    ALLOW_DATA_ATTR: false,
  })
  // Generate controls only from prose text nodes; never rewrite HTML attributes,
  // code samples, or links supplied by the model.
  const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT)
  const nodes = []
  while (walker.nextNode()) nodes.push(walker.currentNode)
  for (const node of nodes) {
    if (node.parentElement.closest('a, code, pre, button')) continue
    const fragment = document.createDocumentFragment()
    let end = 0
    for (const match of node.textContent.matchAll(CITATION_GROUP)) {
      group += 1
      let before = node.textContent.slice(end, match.index)
      // One bracket can carry several citations ("[Source 2, Source 3]") or a
      // restated location ("[Source 2: file.pdf, page 56]"); each valid number
      // becomes its own compact control and the model's wording stays in the label.
      const numbers = [...match[0].matchAll(/Source\s+(\d+)/gi)].map(m => Number(m[1]))
      const valid = numbers.filter(number => number > 0 && number <= sources.length)
      let afterIdx = match.index + match[0].length
      if (valid.length && valid.length === numbers.length) {
        // Consume one ordinary space immediately before the citation so CSS
        // controls the exact optical gap instead of stacking space + margin.
        if (before.endsWith(' ')) before = before.slice(0, -1)
        fragment.append(before)
        // Glue immediate trailing punctuation (e.g. "." or ",") onto the last
        // citation chip inside a nowrap span so the period never wraps onto a
        // new line on its own, and drop any stray space before that punctuation.
        const rest = node.textContent.slice(afterIdx)
        const punctMatch = rest.match(/^\s*([.,;:!?])/)
        const trailingPunct = punctMatch ? punctMatch[1] : ''
        if (punctMatch) afterIdx += punctMatch[0].length

        const makeBtn = (number) => {
          const button = document.createElement('button')
          button.type = 'button'
          button.className = 'cite-ref'
          button.dataset.sourceNumber = String(number)
          const src = sources[number - 1]
          if (src?.citation_id) button.dataset.citationId = String(src.citation_id)
          button.setAttribute('aria-label', `Review source ${number}: ${src.filename}`)
          if (numbers.length === 1 && match[0] !== `[Source ${number}]`) button.title = match[0]
          button.textContent = `[Source ${number}]`
          return button
        }

        valid.forEach((number, i) => {
          if (i) fragment.append(' ')
          const button = makeBtn(number)
          if (i === valid.length - 1 && trailingPunct) {
            const anchor = document.createElement('span')
            anchor.className = 'cite-anchor'
            anchor.append(button, trailingPunct)
            fragment.append(anchor)
          } else {
            fragment.append(button)
          }
        })
      } else {
        fragment.append(before, match[0])
      }
      const failure = failed.get(group)
      if (failure && failed.get(group + 1)?.sentence !== failure.sentence) fragment.append(' ', unsupportedNote(failure))
      end = afterIdx
    }
    if (end) {
      fragment.append(node.textContent.slice(end))
      node.replaceWith(fragment)
    }
  }

  // Pillar 4: quietly tag uncited sentences that state specifics absent from
  // evidence with a subtle inline [Unverified Synthesis] marker.
  const uncitedList = (uncited || []).filter(u => u && typeof u.sentence === 'string' && u.sentence.trim())
  if (uncitedList.length) {
    const remaining = [...uncitedList]
    const proseWalker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT)
    const proseNodes = []
    while (proseWalker.nextNode()) proseNodes.push(proseWalker.currentNode)
    for (const node of proseNodes) {
      if (!remaining.length) break
      if (node.parentElement?.closest('a, code, pre, button, .inline-unverified-synthesis')) continue
      const content = node.textContent || ''
      if (!content.trim()) continue
      // Find earliest matching uncited sentence in this text node.
      const hits = []
      for (let i = remaining.length - 1; i >= 0; i -= 1) {
        const claim = remaining[i]
        const needle = claim.sentence.replace(/…$/, '').trim()
        if (!needle) continue
        const idx = content.indexOf(needle)
        if (idx !== -1) {
          hits.push({ idx, end: idx + needle.length, claim })
          remaining.splice(i, 1)
        }
      }
      if (!hits.length) continue
      hits.sort((a, b) => a.idx - b.idx)
      const frag = document.createDocumentFragment()
      let cursor = 0
      for (const hit of hits) {
        if (hit.end < cursor) continue
        frag.append(content.slice(cursor, hit.end))
        frag.append(unverifiedSynthesisNote(hit.claim))
        cursor = hit.end
      }
      frag.append(content.slice(cursor))
      node.replaceWith(frag)
    }
  }

  for (const link of root.querySelectorAll('a')) {
    link.target = '_blank'
    link.rel = 'noopener noreferrer'
  }
  return root.innerHTML
}

export function answerWithReferences(message) {
  const references = (message.sources || []).map((source, index) => {
    const href = sourceHref(source)
    const location = source.page_number ? `, page / section ${source.page_number}` : ''
    const url = href ? `\n${new URL(href, window.location.origin).href}` : ''
    return `[Source ${index + 1}] ${source.filename}${location}${url}\n${source.text_snippet || ''}`
  })
  return references.length
    ? `${message.content}\n\nRetrieved evidence (review before relying on the answer):\n\n${references.join('\n\n')}`
    : message.content
}

async function sha256Hex(text) {
  try {
    if (typeof crypto !== 'undefined' && crypto.subtle && typeof TextEncoder !== 'undefined') {
      const bytes = new TextEncoder().encode(String(text || ''))
      const hash = await crypto.subtle.digest('SHA-256', bytes)
      return Array.from(new Uint8Array(hash), b => b.toString(16).padStart(2, '0')).join('')
    }
  } catch { /* plain-HTTP contexts may not expose crypto.subtle */ }
  return ''
}

// Build a self-contained, audit-ready Markdown Evidence Packet for quality,
// engineering, or compliance reviews (matches services/evidence_packet.py).
export async function buildEvidencePacket({ question = '', message = {}, collection = '' } = {}) {
  const exportedAt = new Date().toISOString().replace(/\.\d{3}Z$/, 'Z')
  const sources = message.sources || []
  const checks = message.answer_checks || []
  const uncited = message.uncited_claims || []
  const superseded = sources
    .map((s, i) => (s?.superseded_by ? { n: i + 1, filename: s.filename, superseded_by: s.superseded_by } : null))
    .filter(Boolean)
  const markings = [...new Set(
    sources.flatMap(s => [s?.classification, s?.sensitivity]).filter(Boolean)
  )].sort()

  const verdict = (checks.length || uncited.length || superseded.length)
    ? 'REVIEW REQUIRED (see deterministic verification findings below)'
    : 'PASS (all checked specifics matched cited passages; no superseded sources)'

  const canonical = JSON.stringify({
    exported_at: exportedAt,
    collection: String(collection || ''),
    question: String(question || ''),
    answer: String(message.content || ''),
    answer_checks: checks,
    uncited_claims: uncited,
    sources: sources.map((s, i) => ({
      n: i + 1,
      filename: s?.filename || '',
      document_id: s?.document_id || '',
      page_number: s?.page_number ?? null,
      superseded_by: s?.superseded_by || null,
      text_snippet: s?.text_snippet || '',
    })),
  })
  const digest = await sha256Hex(canonical)

  const lines = [
    '# Clio Audit Evidence Packet',
    '',
    '> Self-contained record for peer, quality, or compliance review. Keep a human reviewer responsible for decisions and verify wording, dates, and exceptions in the originals.',
    '',
    '## Record Metadata',
    '',
    '| Field | Value |',
    '|---|---|',
    '| Schema | `clio.evidence-packet.v1` |',
    `| Exported (UTC) | \`${exportedAt}\` |`,
  ]
  if (digest) lines.push(`| Integrity (SHA-256) | \`${digest}\` |`)
  if (collection) lines.push(`| Collection | ${collection} |`)
  if (message.provider || message.model) {
    lines.push(`| Model | \`${[message.provider, message.model].filter(Boolean).join(' / ')}\` |`)
  }
  if (markings.length) lines.push(`| Markings | ${markings.join(', ')} |`)
  lines.push(`| Deterministic check | **${verdict}** |`)

  lines.push('', '## Question', '', question || '_(no question recorded)_')
  lines.push('', '## Answer', '', message.content || '_(empty answer)_')
  lines.push('', '## Deterministic Verification Findings', '', '- Method: `deterministic_code (services/answer_check.py, no LLM)`')

  if (!checks.length && !uncited.length && !superseded.length) {
    lines.push('- Findings: None — all checked figures, dates, identifiers, quotes, bounds, and polarity checks matched cited passages.')
  } else {
    for (const c of checks) {
      lines.push(`- **Cited sentence check (${c.reason || 'mismatch'}):** ${(c.missing || []).join(', ')}`)
    }
    for (const u of uncited) {
      lines.push(`- **Uncited sentence specific not in evidence:** ${(u.missing || []).join(', ')}`)
    }
    for (const sup of superseded) {
      lines.push(`- **Superseded source cited:** \`[Source ${sup.n}]\` ${sup.filename} (replaced by \`${sup.superseded_by}\`)`)
    }
  }

  lines.push('', '## Cited & Retrieved Evidence', '')
  if (!sources.length) {
    lines.push('_No source passages were attached._')
  } else {
    sources.forEach((source, index) => {
      const location = source.page_number ? `, page / section ${source.page_number}` : ''
      const bits = []
      if (source.document_id) bits.push(`doc \`${source.document_id}\``)
      if (source.classification) bits.push(`classification \`${source.classification}\``)
      if (source.sensitivity) bits.push(`sensitivity \`${source.sensitivity}\``)
      if (source.superseded_by) bits.push(`**OLDER VERSION — replaced by \`${source.superseded_by}\`**`)
      lines.push(`### [Source ${index + 1}] ${source.filename || 'Source'}${location}`)
      if (bits.length) lines.push(`(${bits.join('; ')})`)
      lines.push('')
      for (const sline of String(source.text_snippet || '').split('\n')) {
        lines.push(`> ${sline}`)
      }
      lines.push('')
    })
  }
  return lines.join('\n').trimEnd() + '\n'
}
