<template>
  <dialog :ref="modal.dialogRef" class="modal" aria-labelledby="export-collection-title" @close="modal.onClosed">
    <div class="modal-box flex flex-col max-h-[88dvh]" :class="mode === 'bundle' ? 'max-w-md' : 'max-w-lg'">
      <h3 id="export-collection-title" class="clio-display text-[21px] leading-snug font-medium shrink-0">Export {{ target?.name }}</h3>
      <div role="tablist" aria-label="What the export is for" class="tabs tabs-border tabs-sm mt-2 shrink-0">
        <button role="tab" class="tab" :class="{ 'tab-active': mode === 'bundle' }" :aria-selected="mode === 'bundle'" @click="setMode('bundle')">For another Clio</button>
        <button role="tab" class="tab" :class="{ 'tab-active': mode === 'site' }" :aria-selected="mode === 'site'" @click="setMode('site')">For a website</button>
        <button role="tab" class="tab" :class="{ 'tab-active': mode === 'portable' }" :aria-selected="mode === 'portable'" data-testid="export-tab-portable" @click="setMode('portable')">Portable &amp; data</button>
      </div>
      <div class="flex-1 min-h-0 overflow-y-auto pr-1">
      <p v-if="mode === 'bundle'" class="text-sm text-base-content/70 mt-3 mb-4">
        One <code>.clio.zip</code> another Clio can import. Everything already read and indexed travels with it,
        so nothing is scanned or OCR'd again.
      </p>
      <p v-else-if="mode === 'site'" class="text-sm text-base-content/70 mt-3 mb-4">
        Files a website can search with no server behind it, to put into the site's own pages or serve as a
        ready-made search page. Each result can link to the page its source is on.
      </p>
      <p v-else class="text-sm text-base-content/70 mt-3 mb-4">
        Open formats for Obsidian, Git, Gephi, notebooks, evaluation pipelines, or standalone agent skills.
      </p>

      <template v-if="mode === 'portable'">
        <div v-if="portableLoading" class="py-6 text-center"><span class="loading loading-spinner loading-sm"></span></div>
        <div role="alert" v-else-if="portableError" class="alert alert-error text-sm">{{ portableError }}</div>
        <div v-else-if="portable" class="space-y-3" data-testid="portable-export-panel">
          <!-- Scope toggle when the user has selected specific sources -->
          <div
            v-if="selectedIdsForTarget.length > 0 && portableFormat !== 'skill'"
            class="flex items-center justify-between gap-2 rounded-box border border-base-300 bg-base-200/45 px-3 py-2 text-xs"
            data-testid="portable-scope"
          >
            <span class="font-medium text-base-content/80">Scope</span>
            <div class="join" role="group" aria-label="Export scope">
              <button
                type="button"
                class="btn btn-xs join-item font-normal"
                :class="!portableScoped ? 'btn-primary' : 'btn-ghost'"
                :aria-pressed="!portableScoped"
                data-testid="portable-scope-all"
                @click="setPortableScoped(false)"
              >All ({{ portable.total_documents }})</button>
              <button
                type="button"
                class="btn btn-xs join-item font-normal"
                :class="portableScoped ? 'btn-primary' : 'btn-ghost'"
                :aria-pressed="portableScoped"
                data-testid="portable-scope-selected"
                @click="setPortableScoped(true)"
              >Current selection ({{ selectedIdsForTarget.length }})</button>
            </div>
          </div>

          <!-- Live summary -->
          <div class="rounded-box bg-base-200/60 px-3 py-2 text-xs text-base-content/70 tabular-nums" data-testid="portable-summary">
            {{ portable.documents }} source{{ portable.documents === 1 ? '' : 's' }} ·
            {{ portable.passages.toLocaleString() }} passages ·
            about {{ formatBytes(portable.text_bytes) }} of text
            <span v-if="portable.graph?.edges"> · {{ portable.graph.edges }} graph link{{ portable.graph.edges === 1 ? '' : 's' }}</span>
            <span v-if="portable.held_excluded"> · {{ portable.held_excluded }} held left out</span>
          </div>

          <!-- Format picker cards -->
          <div class="grid gap-2" role="radiogroup" aria-label="Portable export format">
            <button
              v-for="card in portableCards"
              :key="card.id"
              type="button"
              role="radio"
              :aria-checked="portableFormat === card.id"
              :disabled="card.disabled"
              :data-testid="`portable-card-${card.id}`"
              class="w-full rounded-box border text-left p-3 transition-colors disabled:opacity-55"
              :class="portableFormat === card.id ? 'border-primary bg-primary/5' : 'border-base-300 bg-base-100 hover:border-base-content/30'"
              @click="portableFormat = card.id"
            >
              <div class="flex items-center justify-between gap-2">
                <span class="font-medium text-sm">{{ card.title }}</span>
                <span class="font-mono text-[11px] text-base-content/55">{{ card.ext }}</span>
              </div>
              <p class="text-xs text-base-content/65 mt-0.5 leading-snug">{{ card.desc }}</p>
              <p v-if="card.reason" class="text-xs text-warning mt-1 leading-snug">{{ card.reason }}</p>
            </button>
          </div>

          <!-- Per-format dynamic options -->
          <div v-if="portableFormat === 'vault'" class="rounded-box border border-base-300 px-3 py-2.5 space-y-2 text-xs" data-testid="portable-vault-options">
            <label class="flex items-center gap-2.5 cursor-pointer">
              <input v-model="vaultFrontmatter" type="checkbox" class="checkbox checkbox-xs" />
              <span>Include YAML front matter (metadata, authors, year, markings)</span>
            </label>
            <label class="flex items-center gap-2.5 cursor-pointer">
              <input v-model="vaultGraph" type="checkbox" class="checkbox checkbox-xs" />
              <span>Include knowledge graph (<code>GRAPH.md</code> Mermaid diagram + JSON)</span>
            </label>
          </div>

          <div v-else-if="portableFormat === 'graph'" class="flex items-center justify-between gap-2 rounded-box border border-base-300 px-3 py-2 text-xs" data-testid="portable-graph-options">
            <span class="font-medium text-base-content/80">Graph format</span>
            <div class="join" role="group" aria-label="Knowledge graph file format">
              <button
                type="button"
                class="btn btn-xs join-item font-normal"
                :class="graphKind === 'graph_json' ? 'btn-primary' : 'btn-ghost'"
                :aria-pressed="graphKind === 'graph_json'"
                data-testid="portable-graph-json"
                @click="graphKind = 'graph_json'"
              >JSON</button>
              <button
                type="button"
                class="btn btn-xs join-item font-normal"
                :class="graphKind === 'graph_graphml' ? 'btn-primary' : 'btn-ghost'"
                :aria-pressed="graphKind === 'graph_graphml'"
                data-testid="portable-graph-graphml"
                @click="graphKind = 'graph_graphml'"
              >GraphML (Gephi)</button>
            </div>
          </div>

          <div v-else-if="portableFormat === 'dataset'" class="flex items-center justify-between gap-2 rounded-box border border-base-300 px-3 py-2 text-xs" data-testid="portable-dataset-options">
            <span class="font-medium text-base-content/80">Dataset layout</span>
            <div class="join" role="group" aria-label="Dataset file format">
              <button
                type="button"
                class="btn btn-xs join-item font-normal"
                :class="datasetKind === 'jsonl' ? 'btn-primary' : 'btn-ghost'"
                :aria-pressed="datasetKind === 'jsonl'"
                data-testid="portable-dataset-jsonl"
                @click="datasetKind = 'jsonl'"
              >Passages (JSONL)</button>
              <button
                type="button"
                class="btn btn-xs join-item font-normal"
                :class="datasetKind === 'csv' ? 'btn-primary' : 'btn-ghost'"
                :aria-pressed="datasetKind === 'csv'"
                data-testid="portable-dataset-csv"
                @click="datasetKind = 'csv'"
              >Source catalogue (CSV)</button>
            </div>
          </div>

          <!-- Live output preview before downloading -->
          <details
            v-if="portable.samples || portableFormat === 'graph' || portableFormat === 'skill'"
            class="rounded-box border border-base-300 bg-base-200/35 text-xs"
            data-testid="portable-output-preview"
          >
            <summary class="cursor-pointer px-3 py-2 font-medium text-base-content/80 select-none">
              Preview output structure
            </summary>
            <div class="px-3 pb-3 pt-1 space-y-2 border-t border-base-300/60">
              <template v-if="portableFormat === 'vault'">
                <ul class="font-mono text-[11px] space-y-0.5 text-base-content/75">
                  <li>{{ portable.slug || 'collection' }}/INDEX.md</li>
                  <li v-if="vaultGraph">{{ portable.slug || 'collection' }}/GRAPH.md <span class="text-base-content/50">(Mermaid diagram)</span></li>
                  <li v-if="vaultGraph">{{ portable.slug || 'collection' }}/graph.json</li>
                  <li v-for="file in (portable.samples?.vault_files || [])" :key="file">{{ file }}</li>
                  <li v-if="portable.documents > (portable.samples?.vault_files?.length || 0)" class="text-base-content/50">
                    … +{{ portable.documents - (portable.samples?.vault_files?.length || 0) }} more source files
                  </li>
                </ul>
                <p class="text-[11px] text-base-content/55">
                  {{ vaultFrontmatter ? 'Each source begins with YAML front matter and wiki cross-links.' : 'Plain Markdown with wiki cross-links (YAML front matter omitted).' }}
                </p>
              </template>

              <template v-else-if="portableFormat === 'graph'">
                <p class="text-base-content/70">
                  {{ portable.graph?.nodes || portable.documents }} nodes · {{ portable.graph?.edges || 0 }} edges
                </p>
                <p class="font-mono text-[11px] text-base-content/60">
                  {{ graphKind === 'graph_graphml'
                    ? '<graphml> nodes (label, year, community, pagerank, betweenness) + directed edges'
                    : '{ collection, graph: { nodes, edges }, networks: { citation, authors, entities } }' }}
                </p>
              </template>

              <template v-else-if="portableFormat === 'dataset' && datasetKind === 'csv'">
                <div v-if="portable.samples?.csv_rows?.length" class="overflow-x-auto">
                  <table class="table table-xs text-[11px] font-mono">
                    <thead>
                      <tr>
                        <th v-for="h in portable.samples.csv_headers" :key="h" class="font-semibold">{{ h }}</th>
                      </tr>
                    </thead>
                    <tbody>
                      <tr v-for="(row, rIdx) in portable.samples.csv_rows" :key="rIdx">
                        <td v-for="(cell, cIdx) in row" :key="cIdx" class="max-w-[10rem] truncate">{{ cell }}</td>
                      </tr>
                    </tbody>
                  </table>
                </div>
                <p v-else class="text-base-content/60">No sample rows available.</p>
              </template>

              <template v-else-if="portableFormat === 'dataset' && datasetKind === 'jsonl'">
                <pre
                  v-if="portable.samples?.jsonl_sample"
                  class="overflow-x-auto rounded bg-base-100 border border-base-300/70 p-2 font-mono text-[11px] leading-relaxed text-base-content/80 whitespace-pre-wrap break-words"
                >{{ JSON.stringify(portable.samples.jsonl_sample, null, 2) }}</pre>
                <p v-else class="text-base-content/60">One JSON object per passage.</p>
              </template>

              <template v-else-if="portableFormat === 'skill'">
                <ul class="font-mono text-[11px] space-y-0.5 text-base-content/75">
                  <li>{{ portable.slug || 'collection' }}/SKILL.md</li>
                  <li v-for="file in (portable.samples?.vault_files || []).slice(0, 4)" :key="file">
                    {{ file.replace('/sources/', '/references/') }}
                  </li>
                </ul>
              </template>
            </div>
          </details>

          <div
            v-if="portableMarkingLine"
            role="note"
            class="alert text-xs py-2"
            :class="portable.markings?.local_only ? 'alert-warning' : ''"
            data-testid="portable-markings"
          >
            <span>{{ portableMarkingLine }}</span>
          </div>

          <div v-if="portableDownloadError" role="alert" class="alert alert-error text-xs py-2" data-testid="portable-download-error">
            <span>{{ portableDownloadError }}</span>
          </div>
        </div>
      </template>

      <template v-else-if="mode === 'site'">
        <div v-if="siteLoading" class="py-6 text-center"><span class="loading loading-spinner loading-sm"></span></div>
        <div role="alert" v-else-if="siteError" class="alert alert-error text-sm">{{ siteError }}</div>
        <div v-else-if="site" class="space-y-3">
          <ModelFact :embedding="site.embedding">
            <div class="text-xs text-base-content/60 mt-1.5">
              {{ site.documents }} source{{ site.documents === 1 ? '' : 's' }} ·
              {{ site.passages.toLocaleString() }} passages
              <span v-if="site.held_excluded"> · {{ site.held_excluded }} held source{{ site.held_excluded === 1 ? '' : 's' }} left out</span>
              <span v-if="site.not_public_excluded"> · {{ site.not_public_excluded }} not labelled Public left out</span>
            </div>
          </ModelFact>

          <div v-for="blocker in site.blockers" :key="blocker.code" class="alert alert-warning text-sm items-start" role="alert">
            <span>{{ blocker.message }}</span>
          </div>

          <template v-if="site.ready">
            <p v-if="site.search === 'keywords'" class="text-xs text-base-content/70 rounded-box bg-base-200 p-2.5" data-testid="keyword-search">
              {{ site.keywords_reason }}
              About {{ formatBytes(site.passages_bytes) }} of text<span v-if="site.passage_files > 1"> in {{ site.passage_files }} files</span>.
            </p>
            <p v-else class="text-xs text-base-content/65">
              The site must embed each query in the browser with <code>{{ site.browser_model }}</code>. The manifest
              says so, and carries a check that turns search by meaning off for any other model.
              About {{ formatBytes(site.passages_bytes) }} of text<span v-if="site.passage_files > 1"> in {{ site.passage_files }} files</span>
              and {{ formatBytes(site.vectors_bytes) }} of vectors.
            </p>

            <details class="rounded-box border border-base-300 text-sm" data-testid="result-links" @toggle="loadAddresses">
              <summary class="cursor-pointer px-3 py-2">
                <span class="font-medium">Where results link</span>
                <span class="text-base-content/60"> · {{ linkSummary }}</span>
              </summary>
              <div class="px-3 pb-3 space-y-2.5">
                <p class="text-xs text-base-content/60">
                  A result opens its source on your website: a PDF at the page, a web page at the passage. Sources
                  added by link, and files synced from a public repository, already know where they are.
                </p>
                <label class="block">
                  <span class="text-xs font-medium">Where the site keeps its copies of the files</span>
                  <input
                    v-model="baseUrl"
                    name="files-base-url"
                    type="text"
                    inputmode="url"
                    class="input input-sm w-full mt-1"
                    placeholder="https://www.example.org/files/handbook/"
                    aria-describedby="files-base-url-hint"
                  />
                  <span id="files-base-url-hint" class="block text-xs text-base-content/60 mt-1">
                    Each file's name is added to it. A path on the site, such as /files/handbook/, works too.
                  </span>
                </label>
                <label class="block">
                  <span class="text-xs font-medium">Where the site will be served</span>
                  <input
                    v-model="siteUrl"
                    name="site-url"
                    type="text"
                    inputmode="url"
                    class="input input-sm w-full mt-1"
                    placeholder="https://www.example.org/handbook/"
                    aria-describedby="site-url-hint"
                  />
                  <span id="site-url-hint" class="block text-xs text-base-content/60 mt-1">
                    The whole address of the folder you upload the export to. Pages to read get a sitemap and
                    canonical links with it.
                  </span>
                </label>
                <div v-if="addressesLoading" class="py-2 text-center"><span class="loading loading-spinner loading-xs"></span></div>
                <ul v-else-if="addresses" class="max-h-48 overflow-y-auto space-y-1.5" aria-label="Each source's address">
                  <li v-for="row in addresses.documents" :key="row.id" class="text-xs">
                    <label class="block">
                      <span class="block truncate" :title="row.name">{{ row.name }}</span>
                      <input
                        v-model="ownUrls[row.id]"
                        type="text"
                        inputmode="url"
                        class="input input-xs w-full"
                        :placeholder="row.from && row.from !== 'own' ? row.url : 'No address'"
                        :aria-label="`Address of ${row.name}`"
                      />
                    </label>
                  </li>
                </ul>
                <p v-if="addressError" class="text-xs text-error" role="alert">{{ addressError }}</p>
                <div class="flex items-center gap-2">
                  <button type="button" class="btn btn-sm" :disabled="addressesSaving || !addressesChanged" @click="saveAddresses">
                    Save addresses
                  </button>
                  <span v-if="addressesSaved" class="text-xs text-success" role="status">Saved</span>
                </div>
              </div>
            </details>

            <details class="rounded-box border border-base-300 text-sm" data-testid="published-answers" @toggle="loadAnswers">
              <summary class="cursor-pointer px-3 py-2">
                <span class="font-medium">Answers written in advance</span>
                <span v-if="answerList" class="text-base-content/60"> · {{ answerList.ready }} ready</span>
              </summary>
              <div class="px-3 pb-3 space-y-2">
                <p class="text-xs text-base-content/60">
                  Published with the export, each one only once someone approves it and it passes the same check as
                  Ask's answers. A visitor whose question is close enough in meaning sees it above the results.
                  Answers are written through the API (POST /api/collections/{id}/export/static/answers).
                </p>
                <div v-if="answersLoading" class="py-2 text-center"><span class="loading loading-spinner loading-xs"></span></div>
                <p v-else-if="answerList && !answerList.answers.length" class="text-xs text-base-content/60">None written yet.</p>
                <ul v-else-if="answerList" class="max-h-56 overflow-y-auto space-y-2" aria-label="Answers to publish">
                  <li v-for="row in answerList.answers" :key="row.id" class="text-xs border-b border-base-200 pb-2">
                    <span class="block font-medium">{{ row.question }}</span>
                    <span class="block text-base-content/70">{{ row.status_text }}</span>
                    <span class="flex gap-2 mt-1">
                      <button
                        type="button"
                        class="btn btn-xs"
                        :disabled="answerBusy === row.id"
                        :aria-label="`${row.approved_at ? 'Take back approval of' : 'Approve'} ${row.question}`"
                        @click="approveAnswer(row, !row.approved_at)"
                      >
                        {{ row.approved_at ? 'Take back approval' : 'Approve' }}
                      </button>
                      <button
                        type="button"
                        class="btn btn-xs btn-ghost"
                        :disabled="answerBusy === row.id"
                        :aria-label="`Remove ${row.question}`"
                        @click="removeAnswer(row)"
                      >
                        Remove
                      </button>
                    </span>
                  </li>
                </ul>
                <p v-if="answerError" class="text-xs text-error" role="alert">{{ answerError }}</p>
              </div>
            </details>

            <label v-if="site.site?.available" class="flex items-start gap-3 cursor-pointer">
              <input v-model="includeModel" name="include-model" type="checkbox" class="checkbox checkbox-sm mt-0.5" />
              <span v-if="site.site.model" class="text-sm">
                Include the model, as a site ready to serve<span class="text-base-content/60"> (about {{ formatBytes(site.site.bytes) }} more)</span>
                <span class="block text-xs text-base-content/60">
                  The page, the search box for your own pages, {{ site.site.model }} and the library that runs it,
                  so the site loads nothing from Hugging Face or a CDN. Works on a network that blocks both.
                </span>
              </span>
              <span v-else class="text-sm">
                As a site ready to serve
                <span class="block text-xs text-base-content/60">
                  The page, the search box for your own pages, and settings for common web servers.
                </span>
              </span>
            </label>
            <p v-else-if="site.site?.reason" class="text-xs text-base-content/60">{{ site.site.reason }}</p>
            <fieldset v-if="dialogAdditions.length" class="rounded-box border border-base-300 px-3 pb-2.5 pt-1" data-testid="additions">
              <legend class="text-sm font-medium px-1">Also include</legend>
              <label
                v-for="addition in dialogAdditions"
                :key="addition.id"
                class="flex items-start gap-3 py-1"
                :class="additionOpen(addition) ? 'cursor-pointer' : 'opacity-70'"
              >
                <input
                  v-model="chosen[addition.id]"
                  :name="`include-${addition.id}`"
                  type="checkbox"
                  class="checkbox checkbox-sm mt-0.5"
                  :disabled="!additionOpen(addition)"
                />
                <span class="text-sm">
                  {{ addition.label }}<span v-if="addition.available" class="text-base-content/60"> (about {{ formatBytes(addition.bytes) }})</span>
                  <span v-if="!addition.available" class="block text-xs text-base-content/60">{{ addition.reason }}</span>
                  <span v-else-if="addition.site_only && !wholeSite" class="block text-xs text-base-content/60">Needs the site ready to serve.</span>
                  <span v-else-if="addition.note" class="block text-xs text-base-content/60">{{ addition.note }}</span>
                </span>
              </label>
            </fieldset>
            <label class="flex items-start gap-3 cursor-pointer">
              <input v-model="confirmPublic" name="confirm-public" type="checkbox" class="checkbox checkbox-sm mt-0.5" />
              <span class="text-sm">
                Everything in this collection is cleared for public release
                <span class="block text-xs text-base-content/60">
                  The text of every passage goes to every visitor, and the vectors give away its gist.
                  This export is recorded in the audit trail.
                </span>
              </span>
            </label>
          </template>
        </div>
      </template>

      <div v-else-if="loading" class="py-6 text-center"><span class="loading loading-spinner loading-sm"></span></div>
      <div role="alert" v-else-if="error" class="alert alert-error text-sm">{{ error }}</div>
      <div v-else-if="preview" class="space-y-3">
        <ModelFact :embedding="preview.embedding">
          <div class="text-xs text-base-content/60 mt-1.5">
            {{ preview.documents }} source{{ preview.documents === 1 ? '' : 's' }} ·
            {{ preview.chunks.toLocaleString() }} passages
            <span v-if="preview.quarantined_excluded"> · {{ preview.quarantined_excluded }} held source{{ preview.quarantined_excluded === 1 ? '' : 's' }} left out</span>
          </div>
        </ModelFact>

        <p class="text-xs text-base-content/65">
          <template v-if="preview.vectors_included">
            The vectors are included for older versions of Clio. A current Clio embeds the text again with its
            own model and never redoes extraction or OCR.
          </template>
          <template v-else>
            The vectors can't be vouched for, so they are left out and the importer embeds the text with its own model.
          </template>
        </p>

        <label class="flex items-start gap-3 cursor-pointer">
          <input v-model="includeSources" type="checkbox" class="checkbox checkbox-sm mt-0.5" />
          <span class="text-sm">
            Include the original files<span v-if="preview.sources_bytes" class="text-base-content/60"> (about {{ formatBytes(preview.sources_bytes) }})</span>
            <span class="block text-xs text-base-content/60">
              Needed to open originals or re-index later. Only share files you have the right to redistribute.
            </span>
          </span>
        </label>
        <!-- What the bundle carries besides text: its markings travel with it. -->
        <div
          v-if="markingLine"
          role="note"
          class="alert text-sm"
          :class="preview.markings.local_only ? 'alert-warning' : ''"
          data-testid="export-markings"
        >
          <span>{{ markingLine }}</span>
        </div>
        <p class="text-xs text-base-content/60">
          The extracted text is readable by anyone you give the file to.
        </p>
      </div>
      </div>

      <div class="modal-action shrink-0 mt-3 pt-3 border-t border-base-300/60">
        <button class="btn btn-ghost" @click="modal.close()">Cancel</button>
        <a
          v-if="mode === 'portable'"
          class="btn btn-primary"
          :class="{ 'btn-disabled': !portableHref || portableDownloading }"
          :aria-disabled="!portableHref || portableDownloading"
          :href="portableHref || '#'"
          download
          data-testid="portable-download"
          @click.prevent="portableHref && !portableDownloading ? downloadPortable() : null"
        >
          <span v-if="portableDownloading" class="loading loading-spinner loading-xs" aria-hidden="true" />
          <Download v-else :size="16" />
          {{ portableDownloading ? 'Building export…' : 'Download' }}
        </a>
        <a
          v-else-if="mode === 'site'"
          class="btn btn-primary"
          :class="{ 'btn-disabled': !siteHref }"
          :aria-disabled="!siteHref"
          :href="siteHref || '#'"
          download
          @click="siteHref ? started() : $event.preventDefault()"
        >
          <Download :size="16" />
          Download
        </a>
        <a
          v-else
          class="btn btn-primary"
          :class="{ 'btn-disabled': !preview }"
          :aria-disabled="!preview"
          :href="href"
          download
          @click="preview ? started() : $event.preventDefault()"
        >
          <Download :size="16" />
          Download
        </a>
      </div>
    </div>
    <form method="dialog" class="modal-backdrop"><button aria-label="Close">close</button></form>
  </dialog>
</template>

<script setup>
import { computed, ref } from 'vue'
import { Download } from 'lucide-vue-next'
import http from '../utils/http'
import { useModal } from '../composables/useModal'
import { formatBytes } from '../utils/format'
import { useUiStore } from '../stores/uiStore'
import { useSelectionStore } from '../stores/selectionStore'
import ModelFact from './ModelFact.vue'

const ui = useUiStore()
const selectionStore = useSelectionStore()
const modal = useModal()
const target = ref(null)
const preview = ref(null)
const loading = ref(false)
const error = ref('')
const includeSources = ref(false)

// "For a website": read only when the tab is opened.
const mode = ref('bundle')
const site = ref(null)
const siteLoading = ref(false)
const siteError = ref('')
const confirmPublic = ref(false)
// On whenever the server can include the model: a site that carries it works
// anywhere, and its visitors' browsers contact no one else.
const includeModel = ref(true)
// Additions to the export, by id (the preview's `additions`).
const chosen = ref({})
const wholeSite = computed(() => Boolean(includeModel.value && site.value?.site?.available))
// Some additions (Markdown for a site generator) are for the command line and HTTP only.
const dialogAdditions = computed(() => (site.value?.additions || []).filter((a) => a.in_dialog !== false))
const additionOpen = (addition) => addition.available && (!addition.site_only || wholeSite.value)
const included = computed(() => dialogAdditions.value
  .filter((a) => chosen.value[a.id] && additionOpen(a)).map((a) => a.id))

// "Portable & data": open formats (Markdown vault, knowledge graph, JSONL/CSV, agent skill).
const portable = ref(null)
const portableLoading = ref(false)
const portableError = ref('')
const portableDownloading = ref(false)
const portableDownloadError = ref('')
const portableScoped = ref(false)
const portableFormat = ref('vault')
const vaultFrontmatter = ref(true)
const vaultGraph = ref(true)
const graphKind = ref('graph_json')
const datasetKind = ref('jsonl')

const selectedIdsForTarget = computed(() => {
  if (!target.value?.id) return []
  return selectionStore.idsFor(target.value.id)
})

const portableCards = computed(() => {
  const skill = portable.value?.skill
  const skillAvailable = Boolean(skill?.available)
  return [
    {
      id: 'vault',
      title: 'Markdown / Obsidian vault',
      ext: '.vault.zip',
      desc: 'One Markdown file per source with wiki cross-links, index page, and optional YAML front matter and Mermaid graph.',
      disabled: false,
      reason: '',
    },
    {
      id: 'graph',
      title: 'Knowledge graph',
      ext: graphKind.value === 'graph_graphml' ? '.graphml' : '.graph.json',
      desc: 'Full source, citation, concept, and co-author graph with cluster and centrality metrics for Gephi, Cytoscape, or scripts.',
      disabled: false,
      reason: '',
    },
    {
      id: 'dataset',
      title: 'Structured dataset',
      ext: datasetKind.value === 'csv' ? '.sources.csv' : '.passages.jsonl',
      desc: 'Passages with page numbers and markings in JSONL for notebooks and evaluation, or a formula-safe CSV source catalogue.',
      disabled: false,
      reason: '',
    },
    {
      id: 'skill',
      title: 'Standalone agent skill',
      ext: '.skill.zip',
      desc: 'A SKILL.md and reference folder an external agent can load directly from disk.',
      disabled: !skillAvailable,
      reason: skillAvailable ? '' : (skill?.reason || ''),
    },
  ]
})

async function loadPortablePreview() {
  if (!target.value) return
  const asked = opening
  const id = target.value.id
  const useScope = portableScoped.value && selectedIdsForTarget.value.length > 0
  const query = useScope
    ? `?document_ids=${encodeURIComponent(selectedIdsForTarget.value.join(','))}`
    : ''
  portableError.value = ''
  portableDownloadError.value = ''
  portableLoading.value = true
  try {
    const { data } = await http.get(`/api/collections/${encodeURIComponent(id)}/export/portable/preview${query}`)
    if (asked === opening) {
      portable.value = data
      if (portableFormat.value === 'skill' && !data?.skill?.available) {
        portableFormat.value = 'vault'
      }
    }
  } catch (err) {
    if (asked === opening) portableError.value = err?.message || 'Could not read this collection.'
  } finally {
    if (asked === opening) portableLoading.value = false
  }
}

function setPortableScoped(next) {
  if (portableScoped.value === next) return
  portableScoped.value = next
  loadPortablePreview()
}

const portableHref = computed(() => {
  if (!portable.value || !target.value) return ''
  const base = `/api/collections/${encodeURIComponent(target.value.id)}`
  if (portableFormat.value === 'skill') {
    return portable.value.skill?.available ? `${base}/export/skill` : ''
  }
  const params = new URLSearchParams()
  if (portableFormat.value === 'vault') {
    params.set('format', 'markdown_vault')
    params.set('include_frontmatter', String(vaultFrontmatter.value))
    params.set('include_graph', String(vaultGraph.value))
  } else if (portableFormat.value === 'graph') {
    params.set('format', graphKind.value)
  } else {
    params.set('format', datasetKind.value)
  }
  if (portableScoped.value && selectedIdsForTarget.value.length > 0) {
    params.set('document_ids', selectedIdsForTarget.value.join(','))
  }
  return `${base}/export/portable?${params.toString()}`
})

function filenameFromDisposition(header, fallback) {
  const match = /filename\*?=(?:UTF-8''|")?([^";\n]+)"?/i.exec(header || '')
  if (match?.[1]) {
    try { return decodeURIComponent(match[1].trim()) } catch { return match[1].trim() }
  }
  return fallback
}

async function downloadPortable() {
  const url = portableHref.value
  if (!url || portableDownloading.value) return
  const asked = opening
  portableDownloadError.value = ''
  portableDownloading.value = true
  try {
    const resp = await http.get(url, { responseType: 'blob' })
    if (asked !== opening) return
    const activeCard = portableCards.value.find((c) => c.id === portableFormat.value)
    const fallback = `${portable.value?.slug || 'collection'}${activeCard?.ext || '.zip'}`
    const filename = filenameFromDisposition(resp?.headers?.['content-disposition'], fallback)
    const blob = resp.data instanceof Blob ? resp.data : new Blob([resp.data])
    const objectUrl = URL.createObjectURL(blob)
    const link = document.createElement('a')
    link.href = objectUrl
    link.download = filename
    document.body.appendChild(link)
    link.click()
    link.remove()
    setTimeout(() => URL.revokeObjectURL(objectUrl), 1000)
    ui.notify(`Downloaded ${filename}.`, 'success', { duration: 4000 })
    modal.close()
  } catch (err) {
    if (asked !== opening) return
    let message = err?.message || 'Could not build this export.'
    if (err?.response?.data instanceof Blob) {
      try {
        const text = await err.response.data.text()
        const parsed = JSON.parse(text)
        if (typeof parsed?.detail === 'string') message = parsed.detail
      } catch { /* fall back to err.message */ }
    }
    portableDownloadError.value = message
  } finally {
    if (asked === opening) portableDownloading.value = false
  }
}

// "Where results link": read when opened, saved with one button.
const addresses = ref(null)
const addressesLoading = ref(false)
const addressesSaving = ref(false)
const addressesSaved = ref(false)
const addressError = ref('')
const baseUrl = ref('')
const siteUrl = ref('')
const ownUrls = ref({})

const linkSummary = computed(() => {
  const counts = addresses.value || site.value?.addresses
  if (!counts) return ''
  if (!counts.total) return 'no sources'
  const line = `${counts.with_address} of ${counts.total} source${counts.total === 1 ? '' : 's'} link to a page`
  // The reader is a page in the export, not an address on the web: said apart.
  if (included.value.includes('reader') && counts.with_address < counts.total) {
    return `${line} on the web; the rest to their page in the export`
  }
  return line
})

const addressesChanged = computed(() => {
  if (!addresses.value) return false
  if ((baseUrl.value || '').trim() !== (addresses.value.files_base_url || '')) return true
  if ((siteUrl.value || '').trim() !== (addresses.value.site_url || '')) return true
  return addresses.value.documents.some((row) => (ownUrls.value[row.id] || '').trim() !== (row.own_url || ''))
})

function takeAddresses(data) {
  addresses.value = data
  baseUrl.value = data.files_base_url || ''
  siteUrl.value = data.site_url || ''
  ownUrls.value = Object.fromEntries(data.documents.map((row) => [row.id, row.own_url || '']))
}

async function loadAddresses(event) {
  if (!event?.target?.open || addresses.value || addressesLoading.value || !target.value) return
  const asked = opening
  addressesLoading.value = true
  addressError.value = ''
  try {
    const { data } = await http.get(`/api/collections/${encodeURIComponent(target.value.id)}/export/static/addresses`)
    if (asked === opening) takeAddresses(data)
  } catch (err) {
    if (asked === opening) addressError.value = err?.message || 'Could not read the addresses.'
  } finally {
    if (asked === opening) addressesLoading.value = false
  }
}

async function saveAddresses() {
  const asked = opening
  const id = target.value.id
  addressesSaving.value = true
  addressesSaved.value = false
  addressError.value = ''
  const documents = Object.fromEntries(addresses.value.documents
    .filter((row) => (ownUrls.value[row.id] || '').trim() !== (row.own_url || ''))
    .map((row) => [row.id, (ownUrls.value[row.id] || '').trim() || null]))
  try {
    const { data } = await http.put(`/api/collections/${encodeURIComponent(id)}/export/static/addresses`,
      { files_base_url: (baseUrl.value || '').trim() || null, site_url: (siteUrl.value || '').trim() || null, documents })
    if (asked !== opening) return
    takeAddresses(data)
    await refreshSite()
    if (asked === opening) addressesSaved.value = true
  } catch (err) {
    if (asked === opening) addressError.value = err?.message || 'The addresses were not saved.'
  } finally {
    if (asked === opening) addressesSaving.value = false
  }
}

// "Answers written in advance": read when opened; approve and remove one at a time.
const answerList = ref(null)
const answersLoading = ref(false)
const answerBusy = ref('')
const answerError = ref('')
const answersUrl = () => `/api/collections/${encodeURIComponent(target.value.id)}/export/static/answers`

async function refreshSite() {
  const asked = opening
  const { data } = await http.get(`/api/collections/${encodeURIComponent(target.value.id)}/export/static/preview`)
  if (asked === opening) site.value = data
}

async function loadAnswers(event) {
  if (event && !event?.target?.open) return
  if (answerList.value || answersLoading.value || !target.value) return
  const asked = opening
  answersLoading.value = true
  answerError.value = ''
  try {
    const { data } = await http.get(answersUrl())
    if (asked === opening) answerList.value = data
  } catch (err) {
    if (asked === opening) answerError.value = err?.message || 'Could not read the answers.'
  } finally {
    if (asked === opening) answersLoading.value = false
  }
}

async function changeAnswer(row, request) {
  const asked = opening
  const url = answersUrl()
  answerBusy.value = row.id
  answerError.value = ''
  try {
    await request()
    if (asked !== opening) return
    const { data } = await http.get(url)
    if (asked !== opening) return
    answerList.value = data
    await refreshSite()
  } catch (err) {
    if (asked === opening) answerError.value = err?.message || 'The answer was not changed.'
  } finally {
    if (asked === opening) answerBusy.value = ''
  }
}

const approveAnswer = (row, approved) => changeAnswer(row, () =>
  http.post(`${answersUrl()}/${encodeURIComponent(row.id)}/approval`, { approved }))
const removeAnswer = (row) => changeAnswer(row, () => http.delete(`${answersUrl()}/${encodeURIComponent(row.id)}`))

const siteHref = computed(() => site.value?.ready && confirmPublic.value && target.value
  ? `/api/collections/${encodeURIComponent(target.value.id)}/export/static?confirm_public=true` +
    (wholeSite.value ? '&site=true' : '') +
    (included.value.length ? `&include=${encodeURIComponent(included.value.join(','))}` : '') +
    (included.value.includes('references') ? `&citation_style=${encodeURIComponent(libraryStyle())}` : '')
  : '')

// The Library keeps its citation style in this browser (utils/citations.js).
function libraryStyle() {
  try {
    return localStorage.getItem('clio.research.citationStyle') || 'apa'
  } catch {
    return 'apa'
  }
}

// Each opening of the dialog has a number, and an answer is used only if the
// dialog is still on the opening that asked. Without it a slow preview for
// one collection filled the dialog opened next for another, which then
// offered the first collection's counts, blockers and options.
let opening = 0

async function setMode(next) {
  mode.value = next
  if (next === 'portable') {
    if (!portable.value && !portableLoading.value) await loadPortablePreview()
    return
  }
  if (next !== 'site' || site.value || siteLoading.value) return
  const asked = opening
  siteError.value = ''
  siteLoading.value = true
  try {
    const { data } = await http.get(`/api/collections/${encodeURIComponent(target.value.id)}/export/static/preview`)
    if (asked === opening) site.value = data
  } catch (err) {
    if (asked === opening) siteError.value = err?.message || 'Could not read this collection.'
  } finally {
    if (asked === opening) siteLoading.value = false
  }
}

const href = computed(() => preview.value && target.value
  ? `/api/collections/${encodeURIComponent(target.value.id)}/export?include_sources=${includeSources.value}`
  : '#')

// The markings an export carries, in one sentence (the preview's `markings`).
function formatMarkings(m, { noun = 'bundle', travelsToClio = true } = {}) {
  if (!m) return ''
  const parts = []
  if (m.collection) parts.push(`the collection is marked ${m.collection.label}`)
  for (const d of m.documents || []) {
    parts.push(`${d.count} source${d.count === 1 ? ' is' : 's are'} marked ${d.label}`)
  }
  if (!parts.length) return ''
  const what = parts.join(', and ')
  if (m.local_only) {
    return travelsToClio
      ? `This ${noun} holds local-only data: ${what}. The markings travel with it, and the Clio that imports it keeps them. Keep the file on systems cleared to hold it.`
      : `This ${noun} holds local-only data: ${what}. Keep the exported file on systems cleared to hold it.`
  }
  return `${what[0].toUpperCase()}${what.slice(1)}. The markings travel with the ${noun}.`
}

const markingLine = computed(() => formatMarkings(preview.value?.markings, { noun: 'bundle', travelsToClio: true }))
const portableMarkingLine = computed(() => formatMarkings(portable.value?.markings, { noun: 'export', travelsToClio: false }))

// The server builds the whole zip before it sends the first byte, so for a
// large collection nothing seems to happen after the click. Say so.
function started() {
  ui.notify(`Preparing the export of ${target.value?.name || 'this collection'}. The download starts when it is ready; a large collection takes a while.`, 'info', { duration: 8000 })
  modal.close()
}

async function open(collection, options = {}) {
  const asked = ++opening
  const initialMode = options?.mode && ['bundle', 'site', 'portable'].includes(options.mode) ? options.mode : 'bundle'
  target.value = collection
  includeSources.value = false
  mode.value = initialMode
  site.value = null
  siteLoading.value = false
  siteError.value = ''
  confirmPublic.value = false
  includeModel.value = true
  chosen.value = {}
  portable.value = null
  portableLoading.value = false
  portableError.value = ''
  portableDownloading.value = false
  portableDownloadError.value = ''
  portableScoped.value = Boolean(options?.scoped && selectionStore.idsFor(collection?.id).length > 0)
  portableFormat.value = 'vault'
  vaultFrontmatter.value = true
  vaultGraph.value = true
  graphKind.value = 'graph_json'
  datasetKind.value = 'jsonl'
  answerList.value = null
  answersLoading.value = false
  answerError.value = ''
  addresses.value = null
  addressesLoading.value = false
  addressesSaving.value = false
  answerBusy.value = ''
  addressError.value = ''
  addressesSaved.value = false
  baseUrl.value = ''
  siteUrl.value = ''
  ownUrls.value = {}
  preview.value = null
  error.value = ''
  loading.value = initialMode === 'bundle'
  modal.open()
  if (initialMode === 'portable') {
    await loadPortablePreview()
    return
  }
  if (initialMode === 'site') {
    await setMode('site')
    return
  }
  try {
    const { data } = await http.get(`/api/collections/${encodeURIComponent(collection.id)}/export/preview`)
    if (asked === opening) preview.value = data
  } catch (err) {
    if (asked === opening) error.value = err?.message || 'Could not read this collection.'
  } finally {
    if (asked === opening) loading.value = false
  }
}

defineExpose({ open })
</script>
