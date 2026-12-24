<template>
  <div class="max-w-6xl mx-auto space-y-4" data-testid="research-tab">
    <div class="flex flex-wrap items-end justify-between gap-x-6 gap-y-3">
      <div class="min-w-0">
        <h1 class="clio-display text-[26px] leading-[1.15] font-medium" tabindex="-1" data-main-focus>Library</h1>
        <p class="hidden sm:block mt-1 text-[13px] leading-snug text-base-content/60">
          Catalog of sources, classifications, and how they connect<span v-if="paperToolsVisible"> — plus paper screening, reviews, and citations</span>.
        </p>
      </div>
      <div class="flex flex-wrap items-center gap-2 max-w-full">
        <div class="segmented max-w-full overflow-x-auto" role="tablist" aria-label="Library view">
          <button
            v-for="v in views"
            :key="v.id"
            class="segment"
            role="tab"
            :aria-selected="view === v.id"
            :class="view === v.id ? 'is-on text-base-content' : 'text-base-content/60 hover:text-base-content'"
            @click="view = v.id"
          >
            <component :is="v.icon" :size="14" aria-hidden="true" /><span class="sm:hidden">{{ v.short }}</span><span class="hidden sm:inline">{{ v.label }}</span>
            <span v-if="v.id === 'reviews' && stats.unread_reviews" class="badge badge-primary badge-sm tabular-nums" :aria-label="`${stats.unread_reviews} unread`">{{ stats.unread_reviews }}</span>
          </button>
        </div>
        <button
          v-if="!hasPapers"
          type="button"
          class="btn btn-xs"
          :class="paperToolsOpen ? 'btn-active' : 'btn-ghost text-base-content/65'"
          :aria-pressed="paperToolsOpen"
          data-testid="toggle-paper-tools"
          @click="paperToolsOpen = !paperToolsOpen"
        >
          {{ paperToolsOpen ? 'Hide paper tools' : 'Paper tools' }}
        </button>
      </div>
    </div>

    <!-- One strip for the tab's background work (R8b): Analyze, Screen and
         Reviews, with n of m, failures and Stop. Rebuilt from the server's
         job list when the tab opens, so a reload finds it again. -->
    <ul v-if="activeJobs.length" class="space-y-1" aria-label="Library work in progress" data-testid="library-job-strip">
      <li
        v-for="job in activeJobs"
        :key="job.job_id"
        class="flex flex-wrap items-center gap-x-3 gap-y-1 rounded-box bg-base-200/70 px-3 py-1.5 text-sm"
        data-testid="library-job"
      >
        <span v-if="job.status === 'running'" class="loading loading-spinner loading-xs" aria-hidden="true" />
        <span class="font-medium">{{ jobLabel(job) }}</span>
        <span class="tabular-nums text-base-content/70" data-testid="library-job-count">{{ (job.done || 0) + (job.failed || 0) }} of {{ job.total || 0 }}</span>
        <span v-if="job.failed" class="text-warning tabular-nums">{{ job.failed }} failed</span>
        <span v-if="job.current" class="min-w-0 flex-1 truncate text-xs text-base-content/60">Now: {{ job.current }}</span>
        <span v-else class="flex-1" />
        <progress class="progress w-24" :value="(job.done || 0) + (job.failed || 0)" :max="job.total || 1" :aria-label="`${(job.done || 0) + (job.failed || 0)} of ${job.total || 0} done`" />
        <button v-if="canWrite" class="btn btn-xs btn-ghost" :disabled="stopping.has(job.job_id)" @click="stopJob(job)">
          {{ stopping.has(job.job_id) ? 'Stopping…' : 'Stop' }}
        </button>
      </li>
    </ul>

    <!-- Recent failed or partial analysis jobs: actionable even after the toast fades -->
    <div
      v-if="problemAnalyzeJobs.length"
      class="notice notice-warning space-y-1.5 text-sm"
      role="status"
      data-testid="analysis-errors-banner"
    >
      <div class="flex flex-wrap items-center gap-x-3 gap-y-1">
        <span class="flex-1 min-w-0">
          {{ problemSummary }}
        </span>
        <button
          v-if="canWrite && failedAnalyzeDocIds.length"
          type="button"
          class="btn btn-xs btn-outline"
          :disabled="analyzing"
          data-testid="retry-failed-analysis"
          @click="retryFailedAnalysis"
        >Retry failed ({{ failedAnalyzeDocIds.length }})</button>
        <button
          type="button"
          class="btn btn-xs btn-ghost"
          data-testid="dismiss-analysis-errors"
          @click="dismissProblemJobs"
        >Dismiss</button>
      </div>
      <details v-if="problemErrorEntries.length" class="text-xs text-base-content/75">
        <summary class="cursor-pointer">Details ({{ problemErrorEntries.length }})</summary>
        <ul class="mt-1 space-y-0.5 max-h-36 overflow-y-auto pl-2">
          <li v-for="(err, idx) in problemErrorEntries.slice(0, 30)" :key="idx">
            <span class="font-medium">{{ err.filename || 'Analysis job' }}</span>: {{ err.error }}
          </li>
        </ul>
      </details>
    </div>

    <!-- A6: said once, here, rather than only in each source's provenance. -->
    <div
      v-if="stats.catalogue_unreachable && capabilities.registry_lookups"
      class="notice notice-warning flex flex-wrap items-center gap-x-3 gap-y-1 text-sm"
      role="status"
      data-testid="catalogues-unreachable"
    >
      <span class="flex-1 min-w-0">Catalogues could not be reached, so details come from each source's own text.</span>
      <button v-if="canWrite" class="btn btn-xs" :disabled="retrying || analyzing" @click="retryCatalogues">
        <span v-if="retrying" class="loading loading-spinner loading-xs" />Try again
      </button>
    </div>

    <!-- The app-wide source selection (the Sources panel's checkboxes) scopes everything here. -->
    <div v-if="selectionCount" class="flex flex-wrap items-center gap-x-3 gap-y-1.5 rounded-box bg-base-200/70 px-3 py-2 text-sm" data-testid="research-scope">
      <ListChecks :size="15" class="shrink-0 text-base-content/60" aria-hidden="true" />
      <span class="flex-1 min-w-0">
        Working on the <strong class="tabular-nums">{{ selectionCount }}</strong> selected source{{ selectionCount === 1 ? '' : 's' }}
        <span class="text-base-content/55">— the same selection Ask and Find use.</span>
      </span>
      <div class="flex flex-wrap items-center gap-1">
        <button type="button" class="btn btn-xs btn-primary btn-soft gap-1 font-normal" data-testid="research-ask-selected" @click="ui.openView('chat')">
          <MessageSquare :size="12" aria-hidden="true" />Ask selected
        </button>
        <button
          v-if="collectionStore.currentCollection"
          type="button"
          class="btn btn-xs btn-ghost border border-base-300 bg-base-100/80 gap-1 font-normal"
          data-testid="research-export-selected"
          @click="ui.openExport(collectionStore.currentCollection, { mode: 'portable', scoped: true })"
        >
          <Download :size="12" aria-hidden="true" />Export selected
        </button>
        <button class="btn btn-xs btn-ghost" @click="selection.clear()">Clear selection</button>
      </div>
    </div>

    <div class="flex gap-4 min-h-0">
      <div class="library-main flex-1 min-w-0">
        <!-- Library -->
        <div v-if="view === 'library'" class="space-y-3">
          <div v-if="loaded && !papers.length" class="text-sm text-base-content/60 py-10 text-center">
            Nothing here yet. Add papers, notes or pages from the Sources panel, then come back here.
          </div>

          <template v-else>
            <!-- Single compact summary strip: counts, unread analysis action, and quick links. -->
            <div class="flex flex-wrap items-center gap-x-4 gap-y-1.5 text-sm" data-testid="library-summary">
              <span><strong class="tabular-nums">{{ papers.length }}</strong> source{{ papers.length === 1 ? '' : 's' }}</span>
              <span v-if="stats.links"><strong class="tabular-nums">{{ stats.links }}</strong> link{{ stats.links === 1 ? '' : 's' }}</span>
              <button v-if="stats.links" class="link link-hover text-sm" @click="view = 'map'">Open map</button>
              <button
                v-if="stats.missing_files"
                class="badge badge-warning badge-outline badge-sm"
                data-testid="library-missing-files"
                title="Links that name files not in this collection"
                @click="missingOnly = !missingOnly"
              >{{ stats.missing_files }} link{{ stats.missing_files === 1 ? '' : 's' }} to missing files</button>
              <span v-if="unanalyzed.length" class="flex items-center gap-2" data-testid="research-analyze-banner">
                <span class="text-xs text-base-content/60">{{ unanalyzed.length }} not read yet</span>
                <button v-if="canWrite" class="btn btn-xs btn-primary" :disabled="analyzing" @click="analyzeNew()">
                  <span v-if="analyzing" class="loading loading-spinner loading-xs" />Analyze {{ unanalyzed.length }}
                </button>
              </span>
              <span class="flex-1" />
              <button
                v-if="paperToolsVisible"
                type="button"
                class="btn btn-xs"
                :class="screenOpen || question.trim() ? 'btn-active' : 'btn-ghost'"
                data-testid="toggle-screen-panel"
                @click="screenOpen = !screenOpen"
              >
                Screen by question
              </button>
            </div>

            <!-- Collapsible screening bar: tucked out of the way until asked for. -->
            <div v-if="paperToolsVisible && (screenOpen || question.trim() || hasVerdicts)" class="rounded-box border border-base-300/80 bg-base-100/70 p-3 space-y-2" data-testid="screen-panel">
              <form class="flex flex-wrap gap-2" @submit.prevent="screen">
                <input
                  v-model="question"
                  class="input input-bordered input-sm flex-1 min-w-[16rem]"
                  placeholder="What are you looking for? e.g. effect of root depth on drought survival"
                  aria-label="Question to screen sources against"
                  list="research-questions"
                />
                <datalist id="research-questions">
                  <option v-for="q in pastQuestions" :key="q" :value="q" />
                </datalist>
                <button class="btn btn-sm" :disabled="!canScreen || screening" :title="screenHint">
                  <span v-if="screening" class="loading loading-spinner loading-xs" />
                  {{ screenLabel }}
                </button>
              </form>
              <p v-if="screenHint && question.trim()" class="text-xs text-base-content/65 flex flex-wrap items-center gap-2">
                {{ screenHint }}
                <button v-if="!providerId" class="btn btn-xs btn-outline" data-testid="connect-model" @click="ui.connectModel()">Connect a model</button>
              </p>
            </div>

            <div class="flex flex-wrap items-center gap-2 text-xs">
              <input v-model="filter" class="input input-bordered input-xs w-52" :placeholder="paperToolsVisible ? 'Filter by title, author, report #, year' : 'Filter by title, report # or detail'" aria-label="Filter sources" />
              <select v-if="classificationOptions.length" v-model="classificationFilter" class="select select-bordered select-xs max-w-[12rem]" aria-label="Filter by classification" data-testid="classification-filter">
                <option value="">All classifications</option>
                <option value="__unclassified">Unmarked</option>
                <option v-for="opt in classificationOptions" :key="opt.id" :value="opt.id">{{ opt.label }} ({{ opt.count }})</option>
              </select>
              <select v-if="kindOptions.length > 1" v-model="kindFilter" class="select select-bordered select-xs" aria-label="Filter by source type" data-testid="kind-filter">
                <option value="">All types</option>
                <option v-for="opt in kindOptions" :key="opt.id" :value="opt.id">{{ opt.label }} ({{ opt.count }})</option>
              </select>
              <select v-if="propertyOptions.length" v-model="propertyFilter" class="select select-bordered select-xs max-w-[14rem]" aria-label="Show only sources with this detail" data-testid="property-filter">
                <option value="">Any detail</option>
                <optgroup v-for="group in propertyOptions" :key="group.key" :label="group.label">
                  <option v-for="opt in group.values" :key="opt.id" :value="opt.id">{{ opt.value }} ({{ opt.count }})</option>
                </optgroup>
              </select>
              <select v-model="sort" class="select select-bordered select-xs" aria-label="Sort sources">
                <option v-if="paperToolsVisible" value="verdict" :disabled="!hasVerdicts">Most relevant first</option>
                <option value="recent">Recently added</option>
                <option v-if="paperToolsVisible" value="year">Newest publication</option>
                <option value="cited">{{ paperToolsVisible ? 'Most cited or linked to' : 'Most linked to' }}</option>
                <option value="title">Title</option>
              </select>
              <label v-if="selectionCount" class="flex items-center gap-1 cursor-pointer">
                <input v-model="selectedOnly" type="checkbox" class="checkbox checkbox-xs" />Selected only
              </label>
              <label v-if="checkCount || checkOnly" class="flex items-center gap-1 cursor-pointer" data-testid="needs-checking-filter">
                <input v-model="checkOnly" type="checkbox" class="checkbox checkbox-xs" />Needs checking
                <span class="tabular-nums text-base-content/55">({{ checkCount }})</span>
              </label>
              <label v-if="unanalyzedOnly || (unanalyzed.length && unanalyzed.length < scoped.length)" class="flex items-center gap-1 cursor-pointer" data-testid="unanalyzed-filter">
                <input v-model="unanalyzedOnly" type="checkbox" class="checkbox checkbox-xs" />Unread
                <span class="tabular-nums text-base-content/55">({{ unanalyzed.length }})</span>
              </label>
              <span class="text-base-content/50 tabular-nums">{{ shown.length }} of {{ papers.length }}</span>
              <button class="btn btn-xs btn-ghost" :disabled="!shown.length" @click="selectShown">
                {{ allShownSelected ? 'Unselect shown' : 'Select shown' }}
              </button>
              <span class="flex-1" />
              <div v-if="shown.length" class="dropdown dropdown-end">
                <button tabindex="0" type="button" class="btn btn-xs btn-ghost gap-1" data-testid="library-export-menu" title="Export visible sources">
                  <Download :size="12" aria-hidden="true" />Export
                </button>
                <ul tabindex="0" class="dropdown-content menu menu-xs z-[60] mt-1 w-48 rounded-box border border-base-300 bg-base-100 p-1 shadow-lg">
                  <li><button type="button" data-testid="export-library-csv" @click="exportLibraryCsv">Reading list (CSV)</button></li>
                  <li v-if="hasPapers"><button type="button" data-testid="export-library-bibtex" @click="exportLibraryCitations('bibtex')">Bibliography (BibTeX)</button></li>
                  <li v-if="hasPapers"><button type="button" data-testid="export-library-ris" @click="exportLibraryCitations('ris')">Bibliography (RIS)</button></li>
                </ul>
              </div>
              <template v-if="canWrite">
                <button
                  v-if="!unanalyzed.length && scoped.length"
                  class="btn btn-xs btn-ghost"
                  :disabled="analyzing"
                  title="Read titles, authors, report numbers, details and links again (after an update, or a wrong result)"
                  @click="analyzeAgain"
                ><span v-if="analyzing" class="loading loading-spinner loading-xs" />Read {{ selectionCount ? 'selected' : 'all' }} again</button>
                <button
                  v-if="renameCandidates.length || !unanalyzed.length"
                  class="btn btn-xs btn-ghost"
                  :disabled="!renameCandidates.length"
                  data-testid="rename-sources-button"
                  @click="openRenamePreview"
                >{{ paperToolsVisible ? 'Rename to descriptive names' : 'Rename from titles' }} ({{ renameCandidates.length }})</button>
                <span v-else class="text-base-content/55" data-testid="rename-needs-analysis">Rename to descriptive names: analyze first</span>
              </template>
            </div>

            <ul class="divide-y divide-base-300/70 border-y border-base-300/70" data-testid="research-paper-list">
              <li
                v-for="p in shown"
                :key="p.document_id"
                class="flex items-start gap-3 py-2.5 px-1"
                :class="openId === p.document_id ? 'bg-base-200/60' : 'hover:bg-base-200/30'"
              >
                <input
                  type="checkbox"
                  class="checkbox checkbox-xs mt-1"
                  :checked="selectedSet.has(p.document_id)"
                  :aria-label="`Select ${displayTitle(p)}`"
                  @change="selection.toggle(p.document_id)"
                />
                <button class="min-w-0 flex-1 text-left" @click="openPaper(p.document_id)">
                  <span class="block text-sm font-medium leading-snug">
                    {{ displayTitle(p) }}
                    <ClassificationBadge v-if="p.classification_effective" :marking="p.classification_effective" class="align-middle ml-1.5" />
                    <span v-if="p.kind === 'book'" class="badge badge-ghost badge-xs align-middle ml-1">book</span>
                    <span v-else-if="p.kind === 'report'" class="badge badge-ghost badge-xs align-middle ml-1">report</span>
                    <span v-if="p.report_number" class="badge badge-ghost badge-xs font-mono align-middle ml-1" data-testid="row-report-number">{{ p.report_number }}</span>
                    <span v-if="p.revision" class="badge badge-outline badge-xs font-mono align-middle ml-1">{{ p.revision }}</span>
                    <span
                      v-if="needsChecking(p)"
                      class="badge badge-warning badge-outline badge-xs align-middle ml-1"
                      :title="checkReasons(p).join('\n')"
                      data-testid="needs-checking"
                    >needs checking</span>
                  </span>
                  <span v-if="isDocument(p)" class="block text-xs text-base-content/60 mt-0.5" data-testid="document-line">
                    <template v-if="p.analyzed">
                      <span v-if="detailLine(p)">{{ detailLine(p) }}</span>
                      <span v-if="detailLine(p) && p.filename !== displayTitle(p)" class="text-base-content/50"> · </span>
                      <span v-if="p.filename !== displayTitle(p)" class="text-base-content/50">{{ p.filename }}</span>
                    </template>
                    <template v-else>Not read yet</template>
                  </span>
                  <span v-else class="block text-xs text-base-content/60 mt-0.5">
                    <template v-if="p.analyzed">
                      <span :class="doubtful(p, 'authors') ? 'italic' : ''">{{ authorsLine(p) || 'Authors unknown' }}</span><span v-if="p.year"> · {{ p.year }}<span v-if="doubtful(p, 'year')">?</span></span><span v-if="p.venue"> · {{ p.venue }}</span>
                    </template>
                    <template v-else>Not analyzed</template>
                    <span v-if="p.analyzed && p.missing?.length" class="text-warning" :title="`A citation of this source lacks: ${missingLabel(p.missing)}. Open it to add.`"> · cite: no {{ missingLabel(p.missing) }}</span>
                    <span v-if="p.title && !doubtful(p, 'title') && p.filename !== p.suggested_filename" class="text-base-content/50"> · {{ p.filename }}</span>
                  </span>
                  <span v-if="verdicts[p.document_id]?.evidence?.[0]" class="block text-xs text-base-content/70 mt-1 line-clamp-2">
                    “{{ verdicts[p.document_id].evidence[0].quote }}” <span class="text-base-content/55">p. {{ verdicts[p.document_id].evidence[0].page }}</span>
                  </span>
                </button>
                <div class="flex flex-col items-end gap-1 shrink-0 text-xs">
                  <span v-if="verdicts[p.document_id]" class="badge badge-sm" :class="VERDICTS[verdicts[p.document_id].verdict]?.tone">
                    {{ VERDICTS[verdicts[p.document_id].verdict]?.label }}
                  </span>
                  <span class="text-base-content/60 tabular-nums text-right">
                    <button v-if="p.unread_reviews" class="link link-hover text-primary" @click="view = 'reviews'">Unread review</button>
                    <span v-if="p.unread_reviews && (p.cited_by || p.references)"> · </span>
                    <span v-if="p.cited_by" :title="`Cited by ${p.cited_by} of your sources`">cited by {{ p.cited_by }}</span>
                    <span v-if="p.cited_by && p.references"> · </span>
                    <span v-if="p.references" :title="`${p.references} references`">{{ p.references }} ref{{ p.references === 1 ? '' : 's' }}</span>
                  </span>
                  <span v-if="p.links_out || p.linked_from" class="text-base-content/60 tabular-nums text-right" data-testid="row-links">
                    <span v-if="p.links_out" :title="`Links to ${p.links_out} other source${p.links_out === 1 ? '' : 's'} or names`">links to {{ p.links_out }}</span>
                    <span v-if="p.links_out && p.linked_from"> · </span>
                    <span v-if="p.linked_from" :title="`${p.linked_from} source${p.linked_from === 1 ? ' links' : 's link'} here`">linked from {{ p.linked_from }}</span>
                  </span>
                  <span v-if="p.missing_files" class="badge badge-warning badge-outline badge-xs" :title="`${p.missing_files} link${p.missing_files === 1 ? '' : 's'} to files not in this collection`">{{ p.missing_files }} missing</span>
                </div>
              </li>
            </ul>
          </template>
        </div>

        <ResearchMap
          v-else-if="view === 'map'"
          :collection-id="collectionId"
          :document-ids="selectionCount ? scopeIds : null"
          :can-download="canWrite && capabilities.link_download"
          :refresh-key="refreshKey"
          :question="question"
          :details-id="isWide ? openId : null"
          @open="openPaper"
          @close-details="openId = null"
        >
          <!-- On wide screens the map shows the open source in its own side
               panel, so the details never float over the page or the graph. -->
          <template #details>
            <ResearchPaperPanel
              v-if="openId"
              :document-id="openId"
              :collection-id="collectionId"
              :provider-id="providerId"
              :question="question"
              @close="openId = null"
              @open="openPaper"
              @changed="onChanged"
            />
          </template>
        </ResearchMap>

        <ResearchPortfolioPanel
          v-else-if="view === 'portfolio'"
          :collection-id="collectionId"
          :can-write="canWrite"
        />

        <ResearchWriting
          v-else-if="view === 'write'"
          :collection-id="collectionId"
          :papers="papers"
          :selected-ids="selectionCount ? scopeIds : []"
          :provider-id="providerId"
          @open="openPaper"
        />

        <ResearchReviews
          v-else
          :collection-id="collectionId"
          :papers="papers"
          :selected-ids="selectionCount ? scopeIds : []"
          :provider-id="providerId"
          :can-write="canWrite"
          :refresh-key="refreshKey"
          @open="openPaper"
          @changed="loadPapers"
        />
      </div>

      <!-- Source panel: beside the list on wide screens, a full sheet on
           narrow ones. Over the map on wide screens it lives in the map's
           own side panel instead (above). -->
      <div
        v-if="openId && !(view === 'map' && isWide)"
        class="fixed inset-0 z-[65] bg-base-100 lg:static lg:z-auto lg:w-[26rem] lg:shrink-0 lg:border lg:border-base-300 lg:rounded-box lg:max-h-[calc(100vh-10rem)] lg:sticky lg:top-2 overflow-hidden"
      >
        <ResearchPaperPanel
          :document-id="openId"
          :collection-id="collectionId"
          :provider-id="providerId"
          :question="question"
          @close="openId = null"
          @open="openPaper"
          @changed="onChanged"
        />
      </div>
    </div>

    <!-- Rename preview -->
    <dialog :ref="renameModal.dialogRef" class="modal" aria-labelledby="research-rename-title" @close="renameModal.onClosed">
      <div class="modal-box max-w-3xl space-y-3">
        <h3 id="research-rename-title" class="font-semibold">Rename to descriptive names</h3>
        <p class="text-sm text-base-content/70">
          Names are built from each source's title, report number, authors and year as read from it (or its catalogue record).
          Sources without a known title are left alone. Each keeps its original name, so renames can be undone.
        </p>
        <div class="flex flex-wrap items-center gap-1.5" role="group" aria-label="Naming presets" data-testid="rename-presets">
          <button
            v-for="preset in namingPresets"
            :key="preset.id"
            type="button"
            class="btn btn-xs font-normal"
            :class="pattern === preset.pattern ? 'btn-primary' : 'btn-ghost border border-base-300'"
            :data-testid="`rename-preset-${preset.id}`"
            @click="applyNamingPreset(preset.pattern)"
          >{{ preset.label }}</button>
        </div>
        <label class="form-control">
          <span class="label-text text-xs mb-1">Pattern — {{ namingFields }}</span>
          <input v-model="pattern" class="input input-bordered input-sm font-mono" />
        </label>
        <p v-if="renameError" class="text-xs text-error" role="alert">{{ renameError }}</p>
        <div class="max-h-80 overflow-y-auto space-y-3">
          <ul class="divide-y divide-base-300/60 text-xs" data-testid="rename-ready">
            <li v-for="p in renameReady" :key="p.document_id" class="py-1.5 flex items-start gap-2">
              <input v-model="renameChecked" type="checkbox" class="checkbox checkbox-xs mt-0.5" :value="p.document_id" :aria-label="`Rename ${p.filename}`" />
              <div class="min-w-0">
                <div class="text-base-content/50 line-through truncate">{{ p.filename }}</div>
                <div class="truncate">{{ p.newName }}</div>
              </div>
            </li>
          </ul>
          <section v-if="renameDoubtful.length" data-testid="rename-check-first">
            <div class="flex items-center justify-between gap-2">
              <h4 class="text-xs font-semibold">Check these first</h4>
              <button
                type="button"
                class="btn btn-xs btn-ghost"
                data-testid="rename-toggle-doubtful"
                @click="toggleAllDoubtful"
              >{{ allDoubtfulChecked ? 'Uncheck these' : 'Check all' }}</button>
            </div>
            <p class="text-xs text-base-content/60 mb-1">
              The title or authors these names are built from need checking. Open a source to correct its details, or tick it to rename anyway.
            </p>
            <ul class="divide-y divide-base-300/60 text-xs">
              <li v-for="p in renameDoubtful" :key="p.document_id" class="py-1.5 flex items-start gap-2">
                <input v-model="renameChecked" type="checkbox" class="checkbox checkbox-xs mt-0.5" :value="p.document_id" :aria-label="`Rename ${p.filename}`" />
                <div class="min-w-0 flex-1">
                  <div class="text-base-content/50 truncate">{{ p.filename }}</div>
                  <div class="truncate text-base-content/70">{{ p.newName }}</div>
                </div>
                <button class="btn btn-xs btn-ghost shrink-0" @click="openFromRename(p.document_id)">Open</button>
              </li>
            </ul>
          </section>
          <p v-if="!renamePreview.length && !renameError" class="text-xs text-base-content/60 py-2">
            Every source with a known title already matches this pattern.
          </p>
        </div>
        <div class="modal-action flex-wrap justify-between gap-2">
          <div>
            <button
              v-if="restorableSources.length"
              type="button"
              class="btn btn-sm btn-ghost"
              :disabled="renaming"
              data-testid="rename-restore-all"
              @click="restoreAllRenamed"
            >Restore {{ restorableSources.length }} original name{{ restorableSources.length === 1 ? '' : 's' }}</button>
          </div>
          <div class="flex items-center gap-2">
            <button class="btn btn-sm btn-ghost" @click="renameModal.close()">Cancel</button>
            <button class="btn btn-sm btn-primary" :disabled="!renameChecked.length || renaming" @click="renameSelected">
              <span v-if="renaming" class="loading loading-spinner loading-xs" />Rename {{ renameChecked.length }}
            </button>
          </div>
        </div>
      </div>
      <form method="dialog" class="modal-backdrop"><button aria-label="Close">close</button></form>
    </dialog>
  </div>
</template>

<script setup>
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { Compass, Download, Library, ListChecks, MessageSquare, Network, NotebookPen, Quote } from 'lucide-vue-next'
import ClassificationBadge from './ClassificationBadge.vue'
import ResearchPaperPanel from './ResearchPaperPanel.vue'
import ResearchReviews from './ResearchReviews.vue'
import ResearchWriting from './ResearchWriting.vue'
import { lazyView } from '../utils/lazyView'

// The map brings the canvas force graph; load it only when the map is opened.
// lazyView says what is loading, and offers Try again if the chunk fails (F19).
const ResearchMap = lazyView(() => import('./ResearchMap.vue'), { name: 'Library map' })
const ResearchPortfolioPanel = lazyView(() => import('./ResearchPortfolioPanel.vue'), { name: 'Research portfolio' })
import { researchApi, VERDICTS, authorsLine, checkReasons, displayTitle, doubtful, isDocument, propertiesLine, propertyLabel, visibleProperties } from '../utils/researchApi.js'
import { createJobPoller, finishNotice, isActive } from '../utils/researchJobs.js'
import { useModal } from '../composables/useModal'
import { downloadText, missingLabel, useCitationStyle } from '../utils/citations.js'
import { useCollectionStore } from '../stores/collectionStore'
import { useProviderStore } from '../stores/providerStore'
import { useUiStore } from '../stores/uiStore'
import { useUserStore } from '../stores/userStore'
import { useBackgroundJobsStore } from '../stores/backgroundJobsStore'
import { useSelectionStore } from '../stores/selectionStore'

const DEFAULT_PRESETS = [
  { id: 'title', label: 'Document title', pattern: '{title}' },
  { id: 'standard', label: 'Year · Authors · Title', pattern: '{year} - {authors} - {title}' },
  { id: 'report', label: 'Report # · Title', pattern: '{report_number} - {title}' },
  { id: 'report_year', label: 'Year · Report # · Title', pattern: '{year} - {report_number} - {title}' },
  { id: 'org_year', label: 'Org · Year · Title', pattern: '{organization} - {year} - {title}' },
]

// The tab itself is the Library: a clean catalog of sources and how they
// connect. Reviews and Cite & check stay tucked away unless real papers are
// detected, the user toggles Paper tools, or one is opened directly.
const ALL_VIEWS = [
  { id: 'library', label: 'Catalog', short: 'Catalog', icon: Library },
  { id: 'map', label: 'Map', short: 'Map', icon: Network },
  { id: 'portfolio', label: 'Portfolio', short: 'Portfolio', icon: Compass },
  { id: 'reviews', label: 'Reviews', short: 'Reviews', icon: NotebookPen, papers: true },
  { id: 'write', label: 'Cite & check', short: 'Cite', icon: Quote, papers: true },
]
const paperToolsOpen = ref(false)
const screenOpen = ref(false)
const paperToolsVisible = computed(() => hasPapers.value || paperToolsOpen.value)
const views = computed(() => ALL_VIEWS.filter(v => !v.papers || paperToolsVisible.value || view.value === v.id))

const collectionStore = useCollectionStore()
const providerStore = useProviderStore()
const ui = useUiStore()
const userStore = useUserStore()
const jobsStore = useBackgroundJobsStore()
const selection = useSelectionStore()
const citationStyle = useCitationStyle()

const collectionId = computed(() => collectionStore.currentCollectionId)
const providerId = computed(() => providerStore.activeProviderId || null)

// Tailwind's lg breakpoint: where panels sit beside content, not over it.
const wideQuery = typeof window !== 'undefined' && window.matchMedia ? window.matchMedia('(min-width: 1024px)') : null
const isWide = ref(wideQuery ? wideQuery.matches : true)
const onWide = (e) => { isWide.value = e.matches }
wideQuery?.addEventListener?.('change', onWide)

// Shared with the ribbon, which can open the Library on a given view.
const view = computed({ get: () => ui.researchView, set: (v) => { ui.researchView = v } })
const papers = ref([])
const stats = ref({})
const capabilities = ref({})
const canWrite = ref(false)
const naming = ref({ default_pattern: '{year} - {authors} - {title}', fields: [], presets: DEFAULT_PRESETS })
const loaded = ref(false)
const refreshKey = ref(0)
const openId = ref(null)
const selectedOnly = ref(false)
const filter = ref('')
const kindFilter = ref('')
const unanalyzedOnly = ref(false)
const sort = ref('recent')
const question = ref('')
const pastQuestions = ref([])
const verdicts = ref({})
// The question the verdicts above answer: they lag a typed question by a request.
const verdictsFor = ref('')
const analyzingPending = ref(false)
const screeningPending = ref(false)
const renameOpen = ref(false)
// A real modal (focus trap, inert page, Escape); closing by any route lands in onClose.
const renameModal = useModal({ onClose: () => { renameOpen.value = false } })
const renaming = ref(false)
const pattern = ref('')
const renameChecked = ref([])
let previewTimer = null
const checkOnly = ref(false)
// The server's job list for this collection, kept by every poll: the job
// strip reads it, so it shows the same thing however a job was started.
const jobs = ref([])
const dismissedJobIds = ref(new Set())
const activeJobs = computed(() => jobs.value.filter(isActive))
const stopping = ref(new Set())
// Analyze and Screen each follow their own jobs: one starting never stops
// the other's poll (whose spinner would then never clear).
const poller = createJobPoller(async (cid) => {
  const list = (await researchApi.jobs(cid)).jobs || []
  if (cid === collectionId.value) jobs.value = list
  return list
})
const ANALYZE_WORDS = { noun: 'Analysis', past: 'analyzed', failed: 'could not be read' }
const SCREEN_WORDS = { noun: 'Screening', past: 'screened', failed: 'could not be screened' }
const REVIEW_WORDS = { noun: 'Reviews', past: 'reviewed', failed: 'could not be reviewed' }
const RESOLVE_WORDS = { noun: 'The search for open copies', past: 'looked up', failed: 'could not be looked up' }
// The job kinds as stored (assess and brief predate R9's names).
const KIND = { analyze: 'analyze', assess: 'screen', screen: 'screen', brief: 'review', review: 'review', resolve: 'resolve' }
const retrying = ref(false)
const watched = new Set()

const analyzing = computed(() => analyzingPending.value || activeJobs.value.some(j => KIND[j.kind] === 'analyze'))
const screening = computed(() => screeningPending.value || activeJobs.value.some(j => KIND[j.kind] === 'screen'))

// Recent failed or partial analysis jobs stay actionable right in the Sources view.
const problemAnalyzeJobs = computed(() => jobs.value.filter(j =>
  KIND[j.kind] === 'analyze'
  && !isActive(j)
  && (j.status === 'failed' || j.status === 'done_with_errors')
  && !dismissedJobIds.value.has(j.job_id),
))
const problemErrorEntries = computed(() => {
  const out = []
  for (const j of problemAnalyzeJobs.value) {
    if (j.errors?.length) {
      for (const e of j.errors) out.push(e)
    } else if (j.current) {
      out.push({ document_id: null, filename: null, error: j.current })
    }
  }
  return out
})
const failedAnalyzeDocIds = computed(() => {
  const present = new Set(papers.value.map(p => p.document_id))
  const ids = new Set()
  for (const e of problemErrorEntries.value) {
    if (e.document_id && present.has(e.document_id)) ids.add(e.document_id)
  }
  return [...ids]
})
const problemSummary = computed(() => {
  const n = failedAnalyzeDocIds.value.length
  if (n) return `Analysis had trouble reading ${n} source${n === 1 ? '' : 's'}.`
  const stopped = problemAnalyzeJobs.value.find(j => j.current)
  if (stopped) return `Analysis stopped early: ${stopped.current}`
  return 'A recent analysis job finished with errors.'
})

async function retryFailedAnalysis() {
  const ids = failedAnalyzeDocIds.value
  if (!ids.length) return
  await dismissProblemJobs()
  await analyzeNew({ onlyNew: false, documentIds: ids })
}

async function dismissProblemJobs() {
  const toDismiss = problemAnalyzeJobs.value.map(j => j.job_id)
  dismissedJobIds.value = new Set([...dismissedJobIds.value, ...toDismiss])
  if (!canWrite.value) return
  const cid = collectionId.value
  await Promise.allSettled(toDismiss.map(id => researchApi.removeJob(cid, id)))
  jobs.value = jobs.value.filter(j => !toDismiss.includes(j.job_id))
}

function jobLabel(job) {
  const kind = KIND[job.kind]
  if (job.status === 'queued' && job.params?.not_before) return 'Reviews scheduled'
  if (kind === 'analyze') {
    if (job.params?.parts > 1) return `Analyzing (part ${job.params.part} of ${job.params.parts})`
    return job.params?.automatic ? 'Analyzing new sources' : 'Analyzing'
  }
  if (kind === 'resolve') return job.params?.filename ? `Finding open copies for ${job.params.filename}` : 'Finding open copies'
  if (kind === 'screen') return job.params?.question ? `Screening for “${job.params.question}”` : 'Screening'
  if (kind === 'review') return job.params?.depth === 'thorough' ? 'Preparing thorough reviews' : 'Preparing reviews'
  return 'Working'
}

// Follow jobs to their end: spinners, the strip and the finish notice.
function follow(ids, kind) {
  const fresh = ids.filter(id => !watched.has(id))
  if (!fresh.length) return
  fresh.forEach(id => watched.add(id))
  let lastProgress = ''
  poller.watch(fresh, {
    context: collectionId.value,
    onProgress: (list) => {
      const key = list.map(j => `${j.job_id}:${j.done || 0}:${j.failed || 0}`).join('|')
      if (!list.some(j => (j.done || 0) + (j.failed || 0) > 0) || key === lastProgress) return
      lastProgress = key
      if (kind === 'screen') loadVerdicts()
      else loadPapers()
    },
    onFinished: (list, extra) => {
      fresh.forEach(id => { watched.delete(id); stopping.value.delete(id) })
      stopping.value = new Set(stopping.value)
      if (kind === 'analyze') { analyzingPending.value = false; loadPapers(); refreshKey.value++ }
      if (kind === 'screen') { screeningPending.value = false; loadVerdicts() }
      if (kind === 'review' || kind === 'resolve') { loadPapers(); refreshKey.value++ }
      reportFinish(list, { analyze: ANALYZE_WORDS, screen: SCREEN_WORDS, review: REVIEW_WORDS, resolve: RESOLVE_WORDS }[kind], extra)
    },
  })
}

// On opening the tab (or a reload): pick up whatever is still running.
async function attachRunningJobs() {
  const cid = collectionId.value
  if (!cid) return
  try {
    const list = (await researchApi.jobs(cid)).jobs || []
    if (cid !== collectionId.value) return
    jobs.value = list
    for (const kind of ['analyze', 'screen', 'review', 'resolve']) {
      const ids = list.filter(j => isActive(j) && KIND[j.kind] === kind).map(j => j.job_id)
      if (ids.length) follow(ids, kind)
    }
  } catch { /* the strip is an extra; the buttons still work */ }
}

async function retryCatalogues() {
  retrying.value = true
  try {
    const out = await researchApi.retryLookups(collectionId.value)
    const started = out.jobs?.length ? out.jobs : (out.job ? [out.job] : [])
    if (started.length) {
      jobs.value = [...jobs.value.filter(j => !started.some(s => s.job_id === j.job_id)), ...started]
      follow(started.map(j => j.job_id), 'analyze')
    } else {
      loadPapers()
    }
  } catch (err) {
    ui.toastError(err, 'Could not ask the catalogues again')
  } finally {
    retrying.value = false
  }
}

async function stopJob(job) {
  stopping.value = new Set([...stopping.value, job.job_id])
  try {
    await researchApi.cancelJob(collectionId.value, job.job_id)
  } catch (err) {
    stopping.value.delete(job.job_id)
    stopping.value = new Set(stopping.value)
    ui.toastError(err, 'Could not stop the job')
  }
}

let papersSeq = 0
async function loadPapers() {
  const cid = collectionId.value
  if (!cid) return
  const mine = ++papersSeq
  try {
    const data = await researchApi.papers(cid)
    if (mine !== papersSeq || cid !== collectionId.value) return
    papers.value = data.papers || []
    stats.value = data.stats || {}
    capabilities.value = data.capabilities || {}
    canWrite.value = Boolean(data.can_write)
    naming.value = { ...naming.value, ...(data.naming || {}) }
    if (!pattern.value) pattern.value = naming.value.default_pattern
  } catch (err) {
    if (mine !== papersSeq || cid !== collectionId.value) return
    ui.toastError(err, 'Could not load sources')
  } finally {
    if (mine === papersSeq) loaded.value = true
  }
}

// Runs on question edits (debounced) and on collection switches; only the
// newest reply may land, or a slow one would show another question's
// verdicts under this one.
let verdictsSeq = 0
async function loadVerdicts() {
  const cid = collectionId.value
  const q = question.value.trim()
  const mine = ++verdictsSeq
  try {
    const data = await researchApi.readingList(cid, q || null)
    if (mine !== verdictsSeq || cid !== collectionId.value) return
    pastQuestions.value = data.questions || []
    verdicts.value = q ? Object.fromEntries((data.items || []).map(i => [i.document_id, i])) : {}
    verdictsFor.value = q
    if (q && Object.keys(verdicts.value).length) sort.value = 'verdict'
  } catch { /* the reading list is an extra */ }
}

watch(collectionId, () => {
  openId.value = null
  verdicts.value = {}
  loaded.value = false
  // Jobs belong to a collection: the previous one's watches end here.
  poller.stopAll()
  watched.clear()
  jobs.value = []
  dismissedJobIds.value = new Set()
  analyzingPending.value = false
  screeningPending.value = false
  kindFilter.value = ''
  unanalyzedOnly.value = false
  loadPapers()
  loadVerdicts()
  attachRunningJobs()
}, { immediate: true })

// Reviews started from the Reviews view or a source panel join the strip.
watch(refreshKey, () => attachRunningJobs())

let verdictTimer = null
watch(question, () => {
  clearTimeout(verdictTimer)
  verdictTimer = setTimeout(loadVerdicts, 400)
})

// New sources finished indexing (e.g. downloaded references): refresh.
// A4: new papers are analysed on their own after indexing; the strip
// picks that job up here, and the records arrive without a click.
watch(() => jobsStore.dataRefreshTick, () => {
  if (jobsStore.dataRefreshCollectionId !== collectionId.value) return
  loadPapers()
  attachRunningJobs()
})

onBeforeUnmount(() => {
  poller.stopAll(); clearTimeout(verdictTimer); clearTimeout(previewTimer)
  wideQuery?.removeEventListener?.('change', onWide)
})

// The selection can hold spreadsheets or code too; here it counts only the
// sources this view works on. With nothing selected, the scope is all of them.
const selectedSet = computed(() => new Set(selection.currentIds))
const selectedPapers = computed(() => papers.value.filter(p => selectedSet.value.has(p.document_id)))
const selectionCount = computed(() => selectedPapers.value.length)
const scoped = computed(() => selectionCount.value ? selectedPapers.value : papers.value)
const scopeIds = computed(() => scoped.value.map(p => p.document_id))
watch(selectionCount, (n) => { if (!n) selectedOnly.value = false })

const unanalyzed = computed(() => scoped.value.filter(p => !p.analyzed))
watch(() => unanalyzed.value.length, (n) => { if (!n) unanalyzedOnly.value = false })
// Papers and books are cited and screened; with none here the Library shows
// what notes and pages need instead. Until the list loads, assume papers, so
// the views do not appear and vanish.
const hasPapers = computed(() => {
  if (!loaded.value || !stats.value.forms) return true
  return (stats.value.forms.paper || 0) + (stats.value.forms.book || 0) > 0
})
const relationKeys = computed(() => new Set(stats.value.relation_keys || []))
// "Platform · M2 · Remote": the details that are not links to other documents.
function detailLine(p) {
  const keys = visibleProperties(p.properties).map(([k]) => k).filter(k => !relationKeys.value.has(k))
  return propertiesLine(p, keys)
}

function sourceCategory(p) {
  if (isDocument(p)) return 'document'
  if (p.kind === 'report') return 'report'
  if (p.kind === 'book') return 'book'
  return 'article'
}
const KIND_LABELS = { article: 'Articles', report: 'Reports', book: 'Books', document: 'Documents' }
const kindOptions = computed(() => {
  const counts = new Map()
  for (const p of papers.value) {
    const cat = sourceCategory(p)
    counts.set(cat, (counts.get(cat) || 0) + 1)
  }
  return ['report', 'article', 'book', 'document']
    .filter(id => counts.has(id))
    .map(id => ({ id, label: KIND_LABELS[id], count: counts.get(id) }))
})

// "Department: Platform (3)", for every detail two or more sources share.
const propertyFilter = ref('')
const classificationFilter = ref('')
const missingOnly = ref(false)
const classificationOptions = computed(() => {
  const counts = new Map()
  for (const p of papers.value) {
    const id = p.classification_effective
    if (id) counts.set(id, (counts.get(id) || 0) + 1)
  }
  const byId = Object.fromEntries((userStore.classifications || []).map(c => [c.id, c.label]))
  return [...counts.entries()]
    .map(([id, count]) => ({ id, label: byId[id] || id.replaceAll('_', ' '), count }))
    .sort((a, b) => b.count - a.count || a.label.localeCompare(b.label))
})
const propertyOptions = computed(() => {
  const groups = new Map()
  for (const p of papers.value) {
    for (const [key, raw] of visibleProperties(p.properties)) {
      if (relationKeys.value.has(key)) continue
      for (const value of (Array.isArray(raw) ? raw : [raw]).map(String)) {
        if (!groups.has(key)) groups.set(key, new Map())
        const counts = groups.get(key)
        counts.set(value, (counts.get(value) || 0) + 1)
      }
    }
  }
  return [...groups.entries()]
    .map(([key, counts]) => ({
      key, label: propertyLabel(key),
      values: [...counts.entries()].filter(([, n]) => n >= 2).sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]))
        .slice(0, 25).map(([value, count]) => ({ id: `${key}\u0000${value}`, value, count })),
    }))
    .filter(g => g.values.length)
    .slice(0, 12)
})
function hasProperty(p, id) {
  const [key, value] = id.split('\u0000')
  const raw = (p.properties || {})[key]
  return (Array.isArray(raw) ? raw : [raw]).map(String).includes(value)
}
watch(() => collectionId.value, () => {
  propertyFilter.value = ''
  classificationFilter.value = ''
  missingOnly.value = false
  paperToolsOpen.value = false
  screenOpen.value = false
})
// R3: records with a title, authors or year that are not known to be right.
const needsChecking = (p) => Object.keys(p.needs_checking || {}).length > 0
const checkCount = computed(() => scoped.value.filter(needsChecking).length)
watch(checkCount, (n) => { if (!n) checkOnly.value = false })
const hasVerdicts = computed(() => Object.keys(verdicts.value).length > 0)
const shown = computed(() => {
  const f = filter.value.trim().toLowerCase()
  let list = selectedOnly.value ? selectedPapers.value : papers.value
  if (kindFilter.value) list = list.filter(p => sourceCategory(p) === kindFilter.value)
  if (checkOnly.value) list = list.filter(needsChecking)
  if (unanalyzedOnly.value) list = list.filter(p => !p.analyzed)
  if (missingOnly.value) list = list.filter(p => p.missing_files)
  if (classificationFilter.value === '__unclassified') list = list.filter(p => !p.classification_effective)
  else if (classificationFilter.value) list = list.filter(p => p.classification_effective === classificationFilter.value)
  if (propertyFilter.value) list = list.filter(p => hasProperty(p, propertyFilter.value))
  if (f) {
    list = list.filter(p => [
      p.title, p.filename, (p.authors || []).join(' '), p.year, p.venue,
      p.report_number, p.revision, p.details?.organization, p.doi, p.arxiv_id, p.isbn,
      ...visibleProperties(p.properties).flatMap(([, v]) => (Array.isArray(v) ? v : [v])),
    ].some(v => String(v || '').toLowerCase().includes(f)))
  }
  const rank = { relevant: 0, partial: 1, not_established: 2, not_relevant: 4 }
  const by = {
    verdict: (a, b) => (rank[verdicts.value[a.document_id]?.verdict] ?? 3) - (rank[verdicts.value[b.document_id]?.verdict] ?? 3),
    recent: (a, b) => String(b.uploaded || '').localeCompare(String(a.uploaded || '')),
    year: (a, b) => (b.year || 0) - (a.year || 0),
    cited: (a, b) => ((b.cited_by || 0) + (b.linked_from || 0)) - ((a.cited_by || 0) + (a.linked_from || 0)),
    title: (a, b) => displayTitle(a).localeCompare(displayTitle(b)),
  }
  return [...list].sort(by[sort.value] || by.recent)
})

// Screening skips sources already screened for this question (R10); when
// every one has been, Screen asks them all again.
const currentVerdicts = computed(() => (question.value.trim() && verdictsFor.value === question.value.trim() ? verdicts.value : {}))
const alreadyScreened = computed(() => scopeIds.value.filter(id => currentVerdicts.value[id]))
const screenTargets = computed(() => {
  if (!question.value.trim()) return scopeIds.value
  const fresh = scopeIds.value.filter(id => !currentVerdicts.value[id])
  return fresh.length ? fresh : scopeIds.value
})
const screenLabel = computed(() => {
  const n = screenTargets.value.length
  const noun = `source${n === 1 ? '' : 's'}`
  if (question.value.trim() && alreadyScreened.value.length) {
    return alreadyScreened.value.length === scopeIds.value.length ? `Screen all ${n} again` : `Screen ${n} more ${noun}`
  }
  return `Screen ${n} ${selectionCount.value ? 'selected ' : ''}${noun}`
})
const canScreen = computed(() => canWrite.value && providerId.value && question.value.trim().length >= 3 && screenTargets.value.length)
const screenHint = computed(() => {
  if (!providerId.value) return 'Screening needs a model. Without one, open a source to see where it discusses your question.'
  if (!canWrite.value) return 'Open a source to check it; screening the collection needs edit access.'
  return ''
})

const allShownSelected = computed(() => shown.value.length > 0 && shown.value.every(p => selectedSet.value.has(p.document_id)))

function selectShown() {
  const ids = shown.value.map(p => p.document_id)
  if (allShownSelected.value) selection.remove(ids)
  else selection.set([...selection.currentIds, ...ids])
}

function openPaper(id) {
  openId.value = id
}

function onChanged() {
  loadPapers()
  loadVerdicts()
  refreshKey.value++
}

// Any finish that is not clean (failures, a budget stop, a cancel) says so.
function reportFinish(jobsList, words, extra) {
  const notice = finishNotice(jobsList, words, extra)
  if (notice) ui.notify(notice.message, notice.type, { duration: notice.type === 'error' ? 8000 : 6000 })
}

function analyzeAgain() {
  return analyzeNew({ onlyNew: false })
}

async function analyzeNew({ onlyNew = true, documentIds = null } = {}) {
  analyzingPending.value = true
  try {
    const out = await researchApi.analyzeMany(collectionId.value, {
      only_new: onlyNew,
      document_ids: documentIds || (selectionCount.value ? scopeIds.value : null),
    })
    if (!out.job) { analyzingPending.value = false; return loadPapers() }
    // A big selection comes back as several jobs (one after another).
    const started = out.jobs?.length ? out.jobs : [out.job]
    jobs.value = [...jobs.value.filter(j => !started.some(s => s.job_id === j.job_id)), ...started]
    follow(started.map(j => j.job_id), 'analyze')
    analyzingPending.value = false
  } catch (err) {
    analyzingPending.value = false
    ui.toastError(err, 'Analysis failed to start')
  }
}

async function screen() {
  if (!canScreen.value) return
  screeningPending.value = true
  try {
    const out = await researchApi.startJob(collectionId.value, {
      kind: 'screen', question: question.value.trim(), document_ids: screenTargets.value,
    }, providerId.value)
    sort.value = 'verdict'
    jobs.value = [...jobs.value.filter(j => j.job_id !== out.job.job_id), out.job]
    follow([out.job.job_id], 'screen')
    screeningPending.value = false
  } catch (err) {
    screeningPending.value = false
    ui.toastError(err, 'Screening failed to start')
  }
}

// ── export reading list / bibliography ──
function csvCell(value) {
  let s = String(value ?? '').replace(/\r?\n/g, ' ')
  // Guard against spreadsheet formula injection
  if (/^[=+\-@\t\r]/.test(s)) s = `'${s}`
  return /[",]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s
}

function exportLibraryCsv() {
  const headers = ['Title', 'Filename', 'Type', 'Report Number', 'Revision', 'Organization', 'Authors', 'Year', 'Venue', 'DOI', 'Verdict', 'Cited By', 'References']
  const rows = shown.value.map(p => [
    p.title || '',
    p.filename || '',
    p.kind || p.form || '',
    p.report_number || '',
    p.revision || '',
    p.details?.organization || '',
    (p.authors || []).join('; '),
    p.year || '',
    p.venue || '',
    p.doi || '',
    VERDICTS[verdicts.value[p.document_id]?.verdict]?.label || '',
    p.cited_by || 0,
    p.references || 0,
  ].map(csvCell).join(','))
  const name = (collectionStore.currentCollection?.name || collectionId.value || 'library').replace(/[^A-Za-z0-9._-]+/g, '-')
  downloadText([headers.join(','), ...rows].join('\n'), `${name}-reading-list.csv`, 'text/csv;charset=utf-8')
}

async function exportLibraryCitations(format) {
  const ids = shown.value.map(p => p.document_id)
  if (!ids.length) return
  try {
    const out = await researchApi.citations(collectionId.value, {
      document_ids: ids, style: citationStyle.value, export: format,
    })
    if (out.export?.content) {
      downloadText(out.export.content, out.export.filename, out.export.media_type)
    }
  } catch (err) {
    ui.toastError(err, 'Export failed')
  }
}

// ── rename ──
// Any scoped source with a known title can be renamed (papers, reports, books and notes alike).
const renameEligible = computed(() => scoped.value.filter(p =>
  Boolean((p.title || '').trim()) || Boolean(p.suggested_filename) || Boolean(p.title_filename),
))
const renameCandidates = computed(() => scoped.value.filter(p =>
  (p.suggested_filename && p.suggested_filename !== p.filename)
  || (p.title_filename && p.title_filename !== p.filename),
))
const restorableSources = computed(() => scoped.value.filter(p => p.original_filename && p.original_filename !== p.filename))
const namingFields = computed(() => (naming.value.fields || []).map(f => `{${f}}`).join(' '))
const namingPresets = computed(() => naming.value.presets?.length ? naming.value.presets : DEFAULT_PRESETS)
const renamePreview = ref([])
const renameError = ref('')

function isReadyForPattern(paper, pat) {
  if (!paper) return false
  if (doubtful(paper, 'title')) return false
  if (isDocument(paper)) return true
  const usesAuthors = /\{(?:authors|first_author)\}/.test(pat || '')
  if (usesAuthors) return Boolean(paper.rename_ready)
  // Title / report-number / org patterns don't depend on author-line certainty.
  return paper.rename_ready !== false || !doubtful(paper, 'title')
}

// The server builds the names (one implementation of the rules); the
// dialog asks it for a dry run whenever the pattern changes.
let previewSeq = 0
async function refreshPreview({ checkAll = false } = {}) {
  const candidates = renameEligible.value
  const ids = candidates.map(p => p.document_id)
  if (!ids.length) { renamePreview.value = []; return }
  const mine = ++previewSeq
  const activePattern = pattern.value
  try {
    const out = await researchApi.renameMany(collectionId.value, ids, activePattern, true)
    if (mine !== previewSeq) return
    renameError.value = ''
    const byId = new Map(candidates.map(p => [p.document_id, p]))
    renamePreview.value = (out.renamed || []).map(r => ({
      document_id: r.document_id,
      filename: r.previous_filename,
      newName: r.filename,
      ready: isReadyForPattern(byId.get(r.document_id), activePattern),
    }))
    const valid = new Set(renamePreview.value.map(p => p.document_id))
    // A3: only names built from fields known to be right are
    // ticked to begin with; the rest wait under "Check these first".
    renameChecked.value = checkAll
      ? renamePreview.value.filter(p => p.ready).map(p => p.document_id)
      : renameChecked.value.filter(id => valid.has(id))
  } catch (err) {
    if (mine !== previewSeq) return
    renameError.value = err?.message || 'That pattern cannot be used'
    renamePreview.value = []
  }
}
watch(pattern, () => {
  if (!renameOpen.value) return
  clearTimeout(previewTimer)
  previewTimer = setTimeout(() => refreshPreview({ checkAll: true }), 300)
})

function applyNamingPreset(newPattern) {
  pattern.value = newPattern
  if (renameOpen.value) {
    clearTimeout(previewTimer)
    refreshPreview({ checkAll: true })
  }
}

async function openRenamePreview() {
  if (!hasPapers.value) {
    pattern.value = '{title}'
  } else {
    pattern.value = pattern.value || naming.value.default_pattern
  }
  renameOpen.value = true
  renameModal.open()
  await refreshPreview({ checkAll: true })
}

const renameReady = computed(() => renamePreview.value.filter(p => p.ready))
const renameDoubtful = computed(() => renamePreview.value.filter(p => !p.ready))
const allDoubtfulChecked = computed(() =>
  renameDoubtful.value.length > 0 && renameDoubtful.value.every(p => renameChecked.value.includes(p.document_id)),
)

function toggleAllDoubtful() {
  const doubtfulIds = renameDoubtful.value.map(p => p.document_id)
  if (allDoubtfulChecked.value) {
    const drop = new Set(doubtfulIds)
    renameChecked.value = renameChecked.value.filter(id => !drop.has(id))
  } else {
    renameChecked.value = [...new Set([...renameChecked.value, ...doubtfulIds])]
  }
}

function openFromRename(id) {
  renameModal.close()
  openPaper(id)
}

// Every source renamed in one go gets its arrival name back (each kept it).
async function undoRename(ids) {
  const cid = collectionId.value
  const results = await Promise.allSettled(ids.map(id => researchApi.restoreName(cid, id)))
  const failed = results.filter(r => r.status === 'rejected').length
  ui.notify(failed ? `Restored ${ids.length - failed} names; ${failed} could not be restored` : `Restored ${ids.length} original names`,
    failed ? 'warning' : 'success')
  ui.sourcesChanged()
  onChanged()
}

async function restoreAllRenamed() {
  const ids = restorableSources.value.map(p => p.document_id)
  if (!ids.length) return
  renaming.value = true
  try {
    await undoRename(ids)
    renameModal.close()
  } finally {
    renaming.value = false
  }
}

async function renameSelected() {
  renaming.value = true
  try {
    const out = await researchApi.renameMany(collectionId.value, renameChecked.value, pattern.value)
    const ids = out.renamed.map(r => r.document_id)
    ui.notify(`Renamed ${out.renamed.length} source${out.renamed.length === 1 ? '' : 's'}`
      + (out.skipped.length ? ` · ${out.skipped.length} left as they were` : ''), 'success',
    ids.length > 1 ? { duration: 12000, action: { label: 'Undo all', run: () => undoRename(ids) } } : {})
    renameModal.close()
    ui.sourcesChanged()
    onChanged()
  } catch (err) {
    ui.toastError(err, 'Rename failed')
  } finally {
    renaming.value = false
  }
}
</script>

<style scoped>
.library-main { container-type: inline-size; }
</style>
