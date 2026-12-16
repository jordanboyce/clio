/*! Clio static search: <clio-chat> element. MIT License. https://github.com/jordanboyce/clio */
// Simulated conversational Q&A and grounded question explorer for a Clio static
// export. Runs 100% in the browser with zero server or LLM calls: matches
// visitor questions against verified answers written in advance (answers.json
// or insights.json) using semantic similarity or close question matching, and
// falls back honestly to the top matching passages with source citations.
//
//   <script type="module" src="/assets/handbook/clio-chat.js"></script>
//   <clio-chat src="/assets/handbook/search/" label="Ask the handbook"></clio-chat>
//
// Attributes (all optional):
//   src          export folder (default: search/ beside this file)
//   runtime      folder holding vendor/ and models/ (default: beside this file)
//   model        auto | bundled | cdn | off
//   label        heading above the chat
//   placeholder  input placeholder
//   results      passages shown in retrieval fallback turns (default 4)
//   target       link target (_self or _blank)
//
// Events: clio-chat-ready ({ semantic, starters, answers }),
//         clio-chat-turn ({ query, mode, answer, hits, sourceIds }).

import { createSearch, localTransformers, passageLink, transformersEmbedder, words } from './clio-static-search.js'
import { BASE_STYLE, adoptStyles, addition, el, emit, folderOf, loadListed } from './clio-common.js'
import { closestAnswer, loadAnswers } from './clio-answers.js'
import { excerpt, highlight } from './clio-search.js'

const HERE = new URL('./', import.meta.url)
const CDN_TRANSFORMERS = 'https://cdn.jsdelivr.net/npm/@huggingface/transformers@4.3.2'
const CITATION_RE = /\[Source\s+(\d+)\]/gi

const STYLE = `
:host { display: block; margin: 1rem 0; }
.shell {
  border: 1px solid var(--clio-border, rgba(128,128,128,.35));
  border-radius: calc(var(--clio-radius, .45em) + .25em);
  background: var(--clio-background, Canvas); overflow: hidden;
}
.head {
  display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: .5rem;
  padding: .75rem 1rem; border-bottom: 1px solid var(--clio-border, rgba(128,128,128,.22));
}
.head-title { font-weight: 600; margin: 0; font-size: 1em; }
.head-actions { display: flex; align-items: center; gap: .5rem; }
.clear-btn {
  font: inherit; font-size: .78em; padding: .2em .55em; border-radius: var(--clio-radius, .4em);
  border: 1px solid var(--clio-border, rgba(128,128,128,.4)); background: transparent; color: inherit; cursor: pointer;
}
.starters {
  display: flex; flex-wrap: wrap; gap: .4rem; padding: .7rem 1rem;
  background: var(--clio-surface, rgba(128,128,128,.04));
  border-bottom: 1px solid var(--clio-border, rgba(128,128,128,.18));
}
.chip {
  font: inherit; font-size: .8em; text-align: left; padding: .35em .7em;
  border-radius: 999px; border: 1px solid var(--clio-border, rgba(128,128,128,.4));
  background: var(--clio-background, Canvas); color: inherit; cursor: pointer;
  transition: border-color .15s ease, color .15s ease;
}
.chip:hover { border-color: var(--clio-accent, LinkText); color: var(--clio-accent, LinkText); }
.chip.verified::before { content: "★ "; color: var(--clio-accent, LinkText); font-size: .85em; }
.thread {
  padding: 1rem; display: flex; flex-direction: column; gap: .9rem;
  max-height: 28rem; overflow-y: auto;
}
.empty { color: var(--clio-muted, GrayText); font-size: .88em; margin: 0; }
.turn-user {
  align-self: flex-end; max-width: 82%; padding: .55rem .85rem;
  border-radius: 1rem 1rem .25rem 1rem;
  background: var(--clio-accent, LinkText); color: var(--clio-background, #fff);
  font-size: .92em; line-height: 1.45;
}
.turn-assistant {
  align-self: flex-start; max-width: 94%; padding: .75rem .95rem;
  border-radius: .25rem 1rem 1rem 1rem;
  border: 1px solid var(--clio-border, rgba(128,128,128,.28));
  background: var(--clio-surface, rgba(128,128,128,.04));
  line-height: 1.55;
}
.answer-body { margin: 0 0 .5rem; white-space: pre-line; }
.answer-body sup a { text-decoration: none; font-weight: 600; padding: 0 .12em; }
.provenance { font-size: .76em; color: var(--clio-muted, GrayText); margin: .35rem 0 0; }
.cites { margin: .55rem 0 0; padding: .5rem 0 0; border-top: 1px solid var(--clio-border, rgba(128,128,128,.2)); display: grid; gap: .45rem; }
.cite-card { font-size: .84em; }
.cite-head { font-weight: 600; }
.cite-snippet { margin: .18rem 0 0; color: var(--clio-muted, GrayText); line-height: 1.45; }
.followups { display: flex; flex-wrap: wrap; gap: .35rem; margin-top: .6rem; }
.composer {
  display: flex; gap: .5rem; padding: .7rem .85rem;
  border-top: 1px solid var(--clio-border, rgba(128,128,128,.22));
  background: var(--clio-background, Canvas);
}
.composer input {
  flex: 1; min-width: 0; font: inherit; color: inherit; padding: .5em .75em;
  border-radius: var(--clio-radius, .4em);
  border: 1px solid var(--clio-border, rgba(128,128,128,.45));
  background: var(--clio-background, transparent);
}
.composer button {
  font: inherit; font-weight: 600; padding: .5em 1em; border-radius: var(--clio-radius, .4em);
  border: 1px solid var(--clio-accent, LinkText);
  background: var(--clio-accent, LinkText); color: var(--clio-background, #fff); cursor: pointer;
}
.composer button:disabled { opacity: .5; cursor: default; }
.foot-status { padding: 0 1rem .55rem; font-size: .76em; color: var(--clio-muted, GrayText); }
`

function lexicalMatch(query, answersList) {
  const qNorm = query.trim().toLowerCase().replace(/[?!.,]+$/, '')
  if (!qNorm || !answersList?.length) return null
  const qWords = new Set(words(qNorm).filter((w) => w.length > 2))
  let best = null
  for (const ans of answersList) {
    const aNorm = (ans.question || '').trim().toLowerCase().replace(/[?!.,]+$/, '')
    if (!aNorm) continue
    if (aNorm === qNorm) return { answer: ans, score: 1.0 }
    if (!qWords.size) continue
    const aWords = new Set(words(aNorm).filter((w) => w.length > 2))
    if (!aWords.size) continue
    let overlap = 0
    for (const w of qWords) if (aWords.has(w)) overlap += 1
    const jaccard = overlap / (qWords.size + aWords.size - overlap)
    if (jaccard >= 0.62 && (!best || jaccard > best.score)) best = { answer: ans, score: jaccard }
  }
  return best
}

export class ClioChat extends HTMLElement {
  static get observedAttributes() { return ['src', 'label', 'placeholder'] }

  constructor() {
    super()
    const root = this.attachShadow({ mode: 'open' })
    const shell = el('div', { part: 'shell', className: 'shell' })

    const head = el('div', { part: 'header', className: 'head' })
    this.$title = el('h2', { part: 'label', className: 'head-title' }, 'Ask this collection')
    const actions = el('div', { className: 'head-actions' })
    this.$clear = el('button', { type: 'button', className: 'clear-btn', hidden: true }, 'Clear')
    this.$clear.addEventListener('click', () => this.clearThread())
    actions.append(this.$clear)
    head.append(this.$title, actions)

    this.$starters = el('div', { part: 'starters', className: 'starters', hidden: true })
    this.$thread = el('div', { part: 'thread', className: 'thread', role: 'log', 'aria-live': 'polite' })
    this.$empty = el('p', { className: 'empty' }, 'Choose a question above or ask your own. Answers stay grounded in the collection’s passages.')
    this.$thread.append(this.$empty)

    const form = el('form', { part: 'composer', className: 'composer' })
    this.$input = el('input', {
      part: 'input',
      type: 'search',
      autocomplete: 'off',
      disabled: true,
      placeholder: 'Ask a question…',
      'aria-label': 'Ask a question',
    })
    this.$submit = el('button', { part: 'submit', type: 'submit', disabled: true }, 'Ask')
    form.append(this.$input, this.$submit)
    form.addEventListener('submit', (e) => {
      e.preventDefault()
      const q = this.$input.value.trim()
      if (!q) return
      this.$input.value = ''
      this.ask(q)
    })
    this.$input.addEventListener('focus', () => this.upgrade())

    this.$status = el('div', { part: 'status', className: 'foot-status', role: 'status' })
    shell.append(head, this.$starters, this.$thread, form, this.$status)
    root.append(shell)
    adoptStyles(root, BASE_STYLE, STYLE)

    this.search = null
    this.answerSet = null
    this.insights = null
    this.starters = []
    this.upgradeTried = false
  }

  connectedCallback() {
    this.renderLabels()
    if (!this.loading) this.loading = this.load()
  }

  attributeChangedCallback(name) {
    if (name === 'src' && this.loading) this.loading = this.load()
    else this.renderLabels()
  }

  renderLabels() {
    this.$title.textContent = this.getAttribute('label') || 'Ask this collection'
    this.$input.placeholder = this.getAttribute('placeholder') || 'Ask a question about these sources…'
  }

  runtime() {
    return new URL(this.getAttribute('runtime') || './', this.hasAttribute('runtime') ? document.baseURI : HERE).href
  }

  async load() {
    this.$status.textContent = 'Loading collection…'
    this.$input.disabled = true
    this.$submit.disabled = true
    try {
      const folder = folderOf(this, 'src', 'search/', import.meta.url)
      this.search = await createSearch(folder)
      const manifest = this.search.index.manifest
      if (!this.getAttribute('label') && manifest.collection?.name) {
        this.$title.textContent = `Ask ${manifest.collection.name}`
      }
      // Load insights.json and/or answers.json (or live answers-url endpoint) when present.
      const showEntry = addition(manifest, 'showcase')
      if (showEntry?.file) {
        try { this.insights = await loadListed(manifest, showEntry.file) } catch { this.insights = null }
      }
      const liveAnswersUrl = this.getAttribute('answers-url')
      if (liveAnswersUrl) {
        try {
          const resp = await fetch(liveAnswersUrl, { headers: { Accept: 'application/json' } })
          if (resp.ok) {
            const payload = await resp.json()
            if (payload && Array.isArray(payload.answers)) {
              this.answerSet = { ...payload, manifest }
            }
          }
        } catch { /* fall back to static answers.json below */ }
      }
      if (!this.answerSet) {
        if (addition(manifest, 'answers')) {
          try { this.answerSet = await loadAnswers(manifest) } catch { this.answerSet = null }
        } else if (this.insights?.chat?.answers?.length) {
          this.answerSet = { ...this.insights.chat, manifest }
        }
      }

      // Build starter prompt chips.
      const chips = []
      const seen = new Set()
      for (const s of this.insights?.chat?.starters || []) {
        if (seen.has(s.question.toLowerCase())) continue
        seen.add(s.question.toLowerCase())
        chips.push(s)
      }
      for (const a of this.answerSet?.answers || []) {
        if (seen.has(a.question.toLowerCase())) continue
        seen.add(a.question.toLowerCase())
        chips.push({ question: a.question, kind: 'verified_answer', answer_id: a.id })
      }
      this.starters = chips.slice(0, 8)
      this.renderStarters()

      this.$input.disabled = false
      this.$submit.disabled = false
      this.describeStatus()
      emit(this, 'clio-chat-ready', {
        semantic: this.search.semantic,
        starters: this.starters.length,
        answers: (this.answerSet?.answers || []).length,
      })
    } catch (error) {
      this.$status.textContent = `Chat is not available: ${error.message}`
    }
  }

  describeStatus() {
    const count = this.search?.index?.count || 0
    const qa = (this.answerSet?.answers || []).length
    const parts = [`${count.toLocaleString()} passages`]
    if (qa) parts.push(`${qa} verified Q&A${qa === 1 ? '' : 's'}`)
    parts.push(this.search?.semantic ? 'semantic search active' : 'keyword search')
    this.$status.textContent = parts.join(' · ')
  }

  async upgrade() {
    const mode = this.getAttribute('model') || 'auto'
    if (this.upgradeTried || mode === 'off' || !this.search?.canUseMeaning || this.search.semantic) return
    this.upgradeTried = true
    const runtime = this.runtime()
    try {
      await this.search.upgrade(async (manifest) => {
        const bundled = manifest.embedding.browser.bundled
        if (bundled && mode !== 'cdn') {
          const lib = await localTransformers({ base: runtime })
          return transformersEmbedder(manifest, { pipeline: lib.pipeline, model: bundled.model })
        }
        if (mode === 'bundled') throw new Error('No bundled model.')
        const { pipeline } = await import(CDN_TRANSFORMERS)
        return transformersEmbedder(manifest, { pipeline })
      })
      this.describeStatus()
    } catch {
      this.describeStatus()
    }
  }

  renderStarters() {
    this.$starters.replaceChildren()
    if (!this.starters.length) {
      this.$starters.hidden = true
      return
    }
    for (const s of this.starters) {
      const btn = el('button', {
        type: 'button',
        className: `chip${s.kind === 'verified_answer' ? ' verified' : ''}`,
      }, s.question)
      btn.addEventListener('click', () => this.ask(s.question, { answerId: s.answer_id, queryOverride: s.query }))
      this.$starters.append(btn)
    }
    this.$starters.hidden = false
  }

  clearThread() {
    this.$thread.replaceChildren(this.$empty)
    this.$clear.hidden = true
    emit(this, 'clio-chat-turn', { query: '', mode: 'clear', answer: null, hits: [], sourceIds: [] })
  }

  linkAttrs(href) {
    const attrs = { href }
    const target = this.getAttribute('target')
    if (target) {
      attrs.target = target
      if (target === '_blank') attrs.rel = 'noopener'
    }
    return attrs
  }

  async ask(question, { answerId = null, queryOverride = null } = {}) {
    if (!this.search) return
    if (this.$empty.parentNode) this.$empty.remove()
    this.$clear.hidden = false

    this.$thread.append(el('div', { part: 'user-message', className: 'turn-user' }, question))

    const k = Number(this.getAttribute('results')) || 4
    const hits = await this.search(queryOverride || question, { k })
    const manifest = this.search.index.manifest
    const docs = new Map((manifest.documents || []).map((d) => [d.id, d]))

    // 1. Check for a verified published answer (exact clicked starter, semantic match, or close lexical match).
    let matched = null
    if (answerId && this.answerSet?.answers) {
      const exact = this.answerSet.answers.find((a) => a.id === answerId)
      if (exact) matched = { answer: exact, set: this.answerSet, score: 1.0 }
    }
    if (!matched && this.answerSet && this.search.semantic && this.search.lastVector) {
      matched = closestAnswer([this.answerSet], this.search.lastVector, manifest.embedding.model)
    }
    if (!matched && this.answerSet?.answers?.length) {
      const lex = lexicalMatch(question, this.answerSet.answers)
      if (lex) matched = { answer: lex.answer, set: this.answerSet, score: lex.score }
    }

    const card = el('div', { part: 'assistant-message', className: 'turn-assistant' })
    let sourceIds = []

    if (matched) {
      const { answer, set } = matched
      const body = el('p', { className: 'answer-body' })
      let at = 0
      for (const m of answer.answer.matchAll(CITATION_RE)) {
        body.append(document.createTextNode(answer.answer.slice(at, m.index)))
        const cite = (answer.citations || []).find((c) => c.n === Number(m[1]))
        const doc = cite ? docs.get(cite.document_id) || {} : {}
        const href = cite ? passageLink({ document: doc, passage: cite, index: { baseUrl: manifest.baseUrl } }) : null
        const sup = el('sup')
        sup.append(href ? el('a', { ...this.linkAttrs(href), title: doc.title || doc.name || '' }, `[${m[1]}]`) : el('span', {}, `[${m[1]}]`))
        body.append(sup)
        at = m.index + m[0].length
      }
      body.append(document.createTextNode(answer.answer.slice(at)))
      card.append(body)

      if (answer.citations?.length) {
        const citesWrap = el('div', { className: 'cites' })
        for (const c of answer.citations) {
          const doc = docs.get(c.document_id) || {}
          const href = passageLink({ document: doc, passage: c, index: { baseUrl: manifest.baseUrl } })
          const row = el('div', { className: 'cite-card' })
          const head = el('div', { className: 'cite-head' })
          const label = `[${c.n}] ${doc.title || doc.name || c.document_id}${c.page ? ` · p. ${c.page}` : ''}`
          head.append(href ? el('a', this.linkAttrs(href), label) : el('span', {}, label))
          row.append(head)
          if (c.text) row.append(el('p', { className: 'cite-snippet' }, c.text))
          citesWrap.append(row)
        }
        card.append(citesWrap)
      }

      const when = answer.written ? ` · ${answer.written}` : ''
      card.append(el('p', { className: 'provenance' }, `${set.label || 'Written in advance.'}${when}`))

      if (answer.followups?.length) {
        const fwrap = el('div', { className: 'followups' })
        for (const fq of answer.followups) {
          const fb = el('button', { type: 'button', className: 'chip' }, fq)
          fb.addEventListener('click', () => this.ask(fq))
          fwrap.append(fb)
        }
        card.append(fwrap)
      }
      sourceIds = [...new Set((answer.citations || []).map((c) => c.document_id))]
    } else {
      const lead = hits.length
        ? 'No pre-written answer matches this question directly. Here are the closest grounded passages from the sources:'
        : 'No passages matched that question. Try different wording or one of the starter questions above.'
      card.append(el('p', { className: 'answer-body' }, lead))
      if (hits.length) {
        const citesWrap = el('div', { className: 'cites' })
        for (const hit of hits) {
          const doc = hit.document || {}
          const href = passageLink(hit)
          const row = el('div', { className: 'cite-card' })
          const head = el('div', { className: 'cite-head' })
          const page = doc.pages > 1 && hit.passage.page ? ` · p. ${hit.passage.page}` : ''
          const label = `${doc.title || doc.name || hit.passage.document_id}${page}`
          head.append(href ? el('a', this.linkAttrs(href), label) : el('span', {}, label))
          row.append(head)
          const snip = el('p', { className: 'cite-snippet' })
          highlight(snip, excerpt(hit.passage.text, queryOverride || question, 240), queryOverride || question)
          row.append(snip)
          citesWrap.append(row)
        }
        card.append(citesWrap)
      }
      sourceIds = [...new Set(hits.map((h) => h.passage.document_id))]
    }

    this.$thread.append(card)
    this.$thread.scrollTop = this.$thread.scrollHeight
    emit(this, 'clio-chat-turn', {
      query: question,
      mode: matched ? 'answer' : 'passages',
      answer: matched ? matched.answer : null,
      hits,
      sourceIds,
    })
  }
}

if (!customElements.get('clio-chat')) customElements.define('clio-chat', ClioChat)
