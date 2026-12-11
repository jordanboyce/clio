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

export function renderEvidenceMarkdown(text, sources = [], checks = []) {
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
      fragment.append(node.textContent.slice(end, match.index))
      // One bracket can carry several citations ("[Source 2, Source 3]") or a
      // restated location ("[Source 2: file.pdf, page 56]"); each valid number
      // becomes its own compact control and the model's wording stays in the label.
      const numbers = [...match[0].matchAll(/Source\s+(\d+)/gi)].map(m => Number(m[1]))
      const valid = numbers.filter(number => number > 0 && number <= sources.length)
      if (valid.length && valid.length === numbers.length) {
        valid.forEach((number, i) => {
          if (i) fragment.append(' ')
          const button = document.createElement('button')
          button.type = 'button'
          button.className = 'cite-ref'
          button.dataset.sourceNumber = String(number)
          button.setAttribute('aria-label', `Review source ${number}: ${sources[number - 1].filename}`)
          if (numbers.length === 1 && match[0] !== `[Source ${number}]`) button.title = match[0]
          button.textContent = `[Source ${number}]`
          fragment.append(button)
        })
      } else {
        fragment.append(match[0])
      }
      const failure = failed.get(group)
      if (failure && failed.get(group + 1)?.sentence !== failure.sentence) fragment.append(' ', unsupportedNote(failure))
      end = match.index + match[0].length
    }
    if (end) {
      fragment.append(node.textContent.slice(end))
      node.replaceWith(fragment)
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
