<template>
  <div class="space-y-2" data-testid="research-map">
    <p v-if="graph && !graph.stats.analyzed && !hasNetworkLenses" class="text-sm text-base-content/60 py-8 text-center">
      Analyze your sources to draw the graph: their reference lists are what connect them.
    </p>

    <div
      v-else
      ref="frame"
      class="research-graph @container relative flex rounded-box border border-base-300 bg-base-100 overflow-hidden h-[calc(100dvh-22.25rem)] md:h-[calc(100dvh-18.25rem)] min-h-[420px] select-none"
    >
      <!-- Canvas area: every overlay is positioned inside it, never against the viewport -->
      <div class="relative flex-1 min-w-0">
        <div ref="host" class="absolute inset-0" data-testid="research-graph-canvas" />

        <p v-if="graph && !shown.nodes.length" class="absolute inset-0 grid place-items-center text-sm text-base-content/55 pointer-events-none">
          Nothing to show with these filters.
        </p>

        <!-- Toolbar: primary controls on row 1, active mode chips on row 2 -->
        <div class="absolute top-3 left-3 right-3 z-20 flex flex-col gap-1.5 pointer-events-none">
          <div class="flex flex-wrap items-center gap-2">
            <!-- Multi-lens switcher: Sources | Concepts | People -->
            <div
              v-if="lensOptions.length > 1"
              class="join shadow-sm pointer-events-auto"
              role="tablist"
              aria-label="Graph lens"
              data-testid="graph-lens-switcher"
            >
              <button
                v-for="opt in lensOptions"
                :key="opt.id"
                type="button"
                role="tab"
                class="btn btn-sm join-item border-base-300 font-normal gap-1"
                :class="lens === opt.id ? 'btn-primary' : 'bg-base-100/95 text-base-content/75'"
                :aria-selected="lens === opt.id"
                :data-testid="`graph-lens-${opt.id}`"
                @click="setLens(opt.id)"
              >
                <span>{{ opt.label }}</span>
                <span class="text-[11px] opacity-75 tabular-nums">{{ opt.count }}</span>
              </button>
            </div>

            <label class="input input-sm flex items-center gap-1.5 w-52 max-w-full bg-base-100/95 shadow-sm pointer-events-auto">
              <Search :size="13" class="text-base-content/50 shrink-0" aria-hidden="true" />
              <input
                v-model="settings.search"
                type="search"
                class="grow min-w-0"
                :placeholder="lens === 'sources' ? 'Find a title, author or year' : `Find in ${lens}`"
                aria-label="Search the graph"
                @keydown.enter.prevent="nextMatch($event.shiftKey ? -1 : 1)"
                @keydown.esc="settings.search = ''"
              />
              <span v-if="settings.search.trim()" class="text-xs text-base-content/55 tabular-nums shrink-0" aria-live="polite">
                {{ matchList.length ? `${matchCursor + 1}/${matchList.length}` : 'none' }}
              </span>
            </label>

            <button
              class="btn btn-sm btn-square border-base-300 bg-base-100/95 shadow-sm pointer-events-auto"
              :class="settingsOpen ? 'btn-active' : ''"
              aria-label="Graph settings"
              title="Graph settings"
              :aria-expanded="settingsOpen"
              @click="settingsOpen = !settingsOpen"
            ><Settings2 :size="15" /></button>

            <!-- Live Find matches overlay pill -->
            <button
              v-if="lens === 'sources' && findMatchIds.size > 0"
              type="button"
              class="btn btn-sm border-base-300 shadow-sm pointer-events-auto gap-1.5 font-normal"
              :class="highlightFind ? 'btn-primary' : 'bg-base-100/95 text-base-content/80'"
              :aria-pressed="highlightFind"
              title="Highlight the sources that matched your latest Find query"
              data-testid="graph-find-overlay"
              @click="highlightFind = !highlightFind"
            >
              <Search :size="13" aria-hidden="true" />
              <span>Find matches</span>
              <span class="tabular-nums text-xs opacity-80">{{ findMatchIds.size }}</span>
            </button>

            <!-- Recent source changes + 1-hop dependents overlay pill -->
            <button
              v-if="lens === 'sources' && recentChangeIds.size > 0"
              type="button"
              class="btn btn-sm border-base-300 shadow-sm pointer-events-auto gap-1.5 font-normal"
              :class="highlightChanges ? 'btn-warning' : 'bg-base-100/95 text-base-content/80'"
              :aria-pressed="highlightChanges"
              title="Highlight recently updated sources and the sources that depend on them"
              data-testid="graph-changes-overlay"
              @click="highlightChanges = !highlightChanges"
            >
              <Activity :size="13" aria-hidden="true" />
              <span>Recent updates</span>
              <span class="tabular-nums text-xs opacity-80">{{ recentChangeIds.size }}</span>
            </button>

            <!-- Timeline toggle (when sources span multiple years) -->
            <button
              v-if="lens === 'sources' && fullYears && fullYears.max > fullYears.min"
              type="button"
              class="btn btn-sm border-base-300 shadow-sm pointer-events-auto gap-1.5 font-normal"
              :class="timelineOpen ? 'btn-active' : 'bg-base-100/95 text-base-content/80'"
              :aria-pressed="timelineOpen"
              title="Scrub chronologically by publication year"
              data-testid="graph-timeline-toggle"
              @click="toggleTimeline"
            >
              <Clock :size="13" aria-hidden="true" />
              <span class="hidden sm:inline">Timeline</span>
            </button>

            <!-- Instant export dropdown for the active graph view -->
            <div v-if="shown.nodes.length" class="dropdown dropdown-bottom pointer-events-auto">
              <button
                type="button"
                tabindex="0"
                class="btn btn-sm btn-square border-base-300 bg-base-100/95 shadow-sm"
                title="Export current graph view"
                aria-label="Export current graph view"
                aria-haspopup="menu"
                data-testid="graph-export-menu"
              ><Download :size="14" /></button>
              <ul tabindex="0" class="dropdown-content menu menu-xs z-[60] mt-1 w-44 rounded-box border border-base-300 bg-base-100 p-1.5 shadow-lg" role="menu">
                <li class="menu-title">Export view</li>
                <li><button type="button" role="menuitem" @click="downloadMapPng">Image (PNG)</button></li>
                <li><button type="button" role="menuitem" @click="downloadMapFormat('graphml')">GraphML (Gephi)</button></li>
                <li><button type="button" role="menuitem" @click="downloadMapFormat('json')">JSON data</button></li>
                <li><button type="button" role="menuitem" @click="downloadMapFormat('mermaid')">Mermaid (.mmd)</button></li>
              </ul>
            </div>

            <span class="flex-1" />
            <button
              v-if="!panelVisible"
              class="btn btn-sm border-base-300 bg-base-100/95 shadow-sm pointer-events-auto"
              title="Show the map overview"
              data-testid="show-overview"
              @click="setOverview(true)"
            ><PanelRightOpen :size="15" aria-hidden="true" />Overview</button>
          </div>

          <!-- Secondary status chip rail: local neighborhood, searchable path tracer, legend filter -->
          <div
            v-if="localOf || pickingPathFrom || activePath || activeGroupFilter"
            class="flex flex-wrap items-start gap-2"
            data-testid="graph-mode-rail"
          >
            <div v-if="localOf" class="flex items-center gap-2 rounded-full border border-base-300 bg-base-100/95 pl-3 pr-1 py-1 text-xs shadow-sm pointer-events-auto max-w-full">
              <Crosshair :size="13" class="text-primary shrink-0" aria-hidden="true" />
              <span class="max-w-[12rem] truncate" :title="nodeTitle(nodeById[localOf])">Around {{ shortLabel(nodeById[localOf] || {}, 40) }}</span>
              <label class="flex items-center gap-1 text-base-content/60">
                depth
                <input v-model.number="settings.localDepth" type="range" class="range range-xs w-14" v-bind="SLIDERS.localDepth" aria-label="Local graph depth" />
                <span class="tabular-nums w-2">{{ settings.localDepth }}</span>
              </label>
              <button class="btn btn-ghost btn-xs btn-circle" aria-label="Back to the whole graph" @click="localOf = null"><X :size="13" /></button>
            </div>

            <div
              v-if="pickingPathFrom"
              class="relative flex flex-wrap items-center gap-2 rounded-box border border-primary bg-base-100/95 pl-3 pr-1.5 py-1 text-xs shadow-md pointer-events-auto max-w-full"
              role="status"
              data-testid="graph-path-picking"
            >
              <GitFork :size="13" class="text-primary shrink-0" aria-hidden="true" />
              <span class="truncate">Path from <strong>{{ shortLabel(nodeById[pickingPathFrom] || {}, 24) }}</strong> to</span>
              <div class="relative">
                <input
                  v-model="pathTargetQuery"
                  type="search"
                  class="input input-xs input-bordered w-44 max-w-full bg-base-100"
                  placeholder="Type a node or click canvas…"
                  aria-label="Destination node for shortest path"
                  data-testid="graph-path-search"
                  @keydown.enter.prevent="pathTargetCandidates.length && resolvePathTo(pathTargetCandidates[0].id)"
                  @keydown.esc.prevent="clearPath"
                />
                <ul
                  v-if="pathTargetCandidates.length"
                  class="absolute left-0 top-full mt-1 z-40 w-64 max-h-48 overflow-y-auto rounded-box border border-base-300 bg-base-100 p-1 shadow-lg"
                  role="listbox"
                  aria-label="Matching destination nodes"
                  data-testid="graph-path-candidates"
                >
                  <li v-for="cand in pathTargetCandidates" :key="cand.id">
                    <button
                      type="button"
                      class="w-full text-left px-2 py-1.5 rounded text-xs hover:bg-base-200 flex items-center justify-between gap-2"
                      @click="resolvePathTo(cand.id)"
                    >
                      <span class="truncate font-medium">{{ shortLabel(cand, 44) }}</span>
                      <span v-if="cand.year" class="text-[10px] text-base-content/55 tabular-nums shrink-0">{{ cand.year }}</span>
                    </button>
                  </li>
                </ul>
              </div>
              <button class="btn btn-ghost btn-xs btn-circle" aria-label="Cancel path trace" @click="clearPath"><X :size="13" /></button>
            </div>

            <div
              v-else-if="activePath"
              class="flex items-center gap-2 rounded-full border border-primary bg-base-100/95 pl-3 pr-1 py-1 text-xs shadow-sm pointer-events-auto max-w-full"
              role="status"
              data-testid="graph-path-active"
            >
              <GitFork :size="13" class="text-primary shrink-0" aria-hidden="true" />
              <span class="tabular-nums">Path · {{ activePath.steps.length }} {{ activePath.steps.length === 1 ? 'hop' : 'hops' }}</span>
              <button class="btn btn-ghost btn-xs btn-circle" aria-label="Clear path" @click="clearPath"><X :size="13" /></button>
            </div>

            <div
              v-if="activeGroupFilter"
              class="flex items-center gap-2 rounded-full border border-primary/60 bg-base-100/95 pl-3 pr-1 py-1 text-xs shadow-sm pointer-events-auto max-w-full"
              data-testid="graph-group-chip"
            >
              <span class="legend-dot" :class="`legend-${activeGroupFilter.group}`" aria-hidden="true" />
              <span class="max-w-[11rem] truncate">{{ activeGroupFilter.label }}</span>
              <button
                v-if="lens === 'sources' && groupFilterSourceIds.length > 0"
                type="button"
                class="btn btn-ghost btn-xs h-5 min-h-0 px-1.5 text-primary"
                data-testid="select-group-sources"
                @click="selectSources(groupFilterSourceIds)"
              >Select {{ groupFilterSourceIds.length }}</button>
              <button class="btn btn-ghost btn-xs btn-circle" aria-label="Clear group filter" @click="activeGroupFilter = null"><X :size="13" /></button>
            </div>
          </div>
        </div>

        <!-- Settings drawer (Filters · Color · Display · Layout) -->
        <div
          v-if="settingsOpen"
          class="graph-settings absolute top-14 left-3 z-20 w-64 max-w-[calc(100%-1.5rem)] max-h-[calc(100%-4.5rem)] overflow-y-auto rounded-box border border-base-300 bg-base-100/95 shadow-lg backdrop-blur text-xs"
          data-testid="graph-settings"
        >
          <div class="flex items-center justify-between gap-1 px-3 pt-2">
            <span class="font-medium text-base-content/70">Graph settings</span>
            <span class="flex gap-0.5">
              <button class="btn btn-ghost btn-xs btn-square" title="Restore default settings" aria-label="Restore default settings" @click="restoreDefaults">
                <RotateCcw :size="13" />
              </button>
              <button class="btn btn-ghost btn-xs btn-square" aria-label="Close settings" @click="settingsOpen = false"><X :size="14" /></button>
            </span>
          </div>

          <section v-for="section in sections" :key="section.id" class="border-b border-base-300/60 last:border-b-0">
            <button class="flex w-full items-center gap-1 px-3 py-2 font-medium text-base-content/80 hover:text-base-content" :aria-expanded="open[section.id]" @click="open[section.id] = !open[section.id]">
              <ChevronRight :size="13" class="transition-transform" :class="open[section.id] ? 'rotate-90' : ''" aria-hidden="true" />
              {{ section.label }}
            </button>
            <div v-show="open[section.id]" class="space-y-2.5 px-3 pb-3">
              <template v-if="section.id === 'filters'">
                <template v-if="lens === 'sources'">
                  <label class="setting-row" title="Works your sources cite that are not in this collection"><span>Cited works you don't have</span><input v-model="settings.showCited" type="checkbox" class="toggle toggle-xs" /></label>
                  <div v-if="settings.showCited" class="setting-slider">
                    <span>Cited by at least <b class="tabular-nums">{{ settings.minCitations }}</b> of your sources</span>
                    <input v-model.number="settings.minCitations" type="range" class="range range-xs" v-bind="SLIDERS.minCitations" aria-label="Cited by at least" />
                  </div>
                  <label v-if="hasLinks" class="setting-row" title="Files your sources link to that are not in this collection, and names in front matter that no source has"><span>Missing files and named targets</span><input v-model="settings.showLinkTargets" type="checkbox" class="toggle toggle-xs" data-testid="toggle-link-targets" /></label>
                  <label class="setting-row" title="Sources with no citation or link either way"><span>Unconnected sources</span><input v-model="settings.showOrphans" type="checkbox" class="toggle toggle-xs" /></label>
                </template>
                <p v-else class="text-base-content/60">Showing top {{ shown.nodes.length }} {{ lens }} by co-occurrence and bridging strength.</p>
              </template>

              <template v-else-if="section.id === 'groups'">
                <div class="flex flex-wrap gap-1">
                  <button v-for="opt in colorOptions" :key="opt.id" class="btn btn-xs" :class="settings.colorBy === opt.id ? 'btn-active' : ''" :aria-pressed="settings.colorBy === opt.id" @click="settings.colorBy = opt.id">{{ opt.label }}</button>
                </div>
                <select v-if="settings.colorBy === 'property' && lens === 'sources'" v-model="settings.colorProperty" class="select select-bordered select-xs w-full" aria-label="Front-matter detail to color by" data-testid="color-property">
                  <option v-for="key in propertyKeys" :key="key" :value="key">{{ propertyLabel(key) }}</option>
                </select>
                <select v-if="settings.colorBy === 'relevance' && lens === 'sources'" v-model="relevanceQuestion" class="select select-bordered select-xs w-full" aria-label="Question the sources were screened against">
                  <option v-if="!questions.length" value="">No screening yet — use Screen in the Library</option>
                  <option v-for="q in questions" :key="q" :value="q">{{ q }}</option>
                </select>
              </template>

              <template v-else-if="section.id === 'display'">
                <label v-if="lens === 'sources'" class="setting-row"><span>Arrows</span><input v-model="settings.arrows" type="checkbox" class="toggle toggle-xs" /></label>
                <div class="setting-slider">
                  <span>Size by</span>
                  <div class="flex flex-wrap gap-1">
                    <button v-for="opt in SIZE_OPTIONS" :key="opt.id" class="btn btn-xs" :class="settings.sizeBy === opt.id ? 'btn-active' : ''" :aria-pressed="settings.sizeBy === opt.id" @click="settings.sizeBy = opt.id">{{ opt.label }}</button>
                  </div>
                </div>
                <div v-for="key in ['textFade', 'nodeSize', 'linkThickness']" :key="key" class="setting-slider">
                  <span>{{ sliderLabels[key] }}</span>
                  <input v-model.number="settings[key]" type="range" class="range range-xs" v-bind="SLIDERS[key]" :aria-label="sliderLabels[key]" />
                </div>
              </template>

              <template v-else-if="section.id === 'forces'">
                <div v-for="key in ['centerForce', 'repelForce', 'linkForce', 'linkDistance']" :key="key" class="setting-slider">
                  <span>{{ sliderLabels[key] }}</span>
                  <input v-model.number="settings[key]" type="range" class="range range-xs" v-bind="SLIDERS[key]" :aria-label="sliderLabels[key]" />
                </div>
              </template>
            </div>
          </section>
        </div>

        <!-- Chronological timeline scrubber -->
        <div
          v-if="timelineOpen && lens === 'sources' && fullYears && fullYears.max > fullYears.min"
          class="absolute bottom-10 left-3 right-14 z-20 flex items-center gap-2.5 rounded-box border border-base-300 bg-base-100/95 px-3 py-2 text-xs shadow-md backdrop-blur"
          data-testid="graph-timeline-bar"
        >
          <button
            type="button"
            class="btn btn-xs btn-circle btn-primary"
            :aria-label="timelinePlaying ? 'Pause timeline' : 'Play timeline'"
            @click="toggleTimelinePlay"
          >
            <Pause v-if="timelinePlaying" :size="11" />
            <Play v-else :size="11" />
          </button>
          <span class="tabular-nums text-base-content/60">{{ fullYears.min }}</span>
          <input
            v-model.number="timelineYear"
            type="range"
            class="range range-xs range-primary flex-1"
            :min="fullYears.min"
            :max="fullYears.max"
            step="1"
            aria-label="Show sources published up to year"
          />
          <span class="tabular-nums font-semibold min-w-[3.2rem] text-right">≤ {{ timelineYear }}</span>
          <button type="button" class="btn btn-ghost btn-xs btn-circle" aria-label="Close timeline" @click="closeTimeline"><X :size="12" /></button>
        </div>

        <!-- Floating hover peek card: quick title, connections, and matched excerpt without clicking -->
        <div
          v-if="hoveredNode && hoveredNode.id !== selectedId"
          class="pointer-events-none absolute left-3 z-20 max-w-sm rounded-box border border-base-300 bg-base-100/95 px-3 py-2 text-xs shadow-md backdrop-blur"
          :class="timelineOpen ? 'bottom-24' : 'bottom-10'"
          data-testid="graph-hover-peek"
        >
          <div class="flex items-center gap-1.5 text-[11px] text-base-content/60">
            <span>{{ kindLabel(hoveredNode) }}</span>
            <span v-if="hoveredNode.year" aria-hidden="true">·</span>
            <span v-if="hoveredNode.year" class="tabular-nums">{{ hoveredNode.year }}</span>
            <span aria-hidden="true">·</span>
            <span class="tabular-nums">{{ plural(shown.degree[hoveredNode.id] || 0, 'link', 'links') }}</span>
            <span v-if="hoveredFindHit" class="badge badge-primary badge-xs ml-auto tabular-nums">{{ hoveredFindHit.count }} {{ hoveredFindHit.count === 1 ? 'hit' : 'hits' }}</span>
          </div>
          <p class="font-semibold text-base-content leading-snug mt-0.5 line-clamp-2">{{ nodeTitle(hoveredNode) }}</p>
          <p v-if="hoveredFindHit?.topSnippet" class="text-base-content/75 mt-1 line-clamp-2 leading-relaxed">
            “{{ hoveredFindHit.topSnippet }}”
          </p>
        </div>

        <!-- Zoom & Pin controls -->
        <div class="absolute bottom-3 right-3 z-10 flex flex-col gap-1.5 items-end">
          <button
            v-if="pinnedCount > 0"
            type="button"
            class="btn btn-xs border-base-300 bg-base-100/95 shadow-sm gap-1 font-normal"
            title="Release all manually pinned nodes"
            data-testid="unpin-nodes"
            @click="unpinAll"
          >
            <PinOff :size="12" aria-hidden="true" />
            <span>Unpin</span>
          </button>
          <div class="join join-vertical shadow-sm">
            <button class="btn btn-xs btn-square join-item bg-base-100/95" aria-label="Zoom in" @click="zoomBy(1.4)"><Plus :size="13" /></button>
            <button class="btn btn-xs btn-square join-item bg-base-100/95" aria-label="Zoom out" @click="zoomBy(1 / 1.4)"><Minus :size="13" /></button>
            <button class="btn btn-xs btn-square join-item bg-base-100/95" aria-label="Zoom to fit" title="Zoom to fit" @click="fit"><Maximize :size="12" /></button>
          </div>
        </div>
        <p class="absolute bottom-3 left-3 right-14 z-0 truncate text-xs text-base-content/50 pointer-events-none">
          {{ statusLine }} · click a dot to inspect, drag to pin, double-click to open
        </p>
      </div>

      <!-- Side panel: the open source, active path, selected node, or map overview -->
      <Teleport v-if="panelVisible" :to="`#${belowId}`" :disabled="!overviewBelow" defer>
      <aside
        class="side-panel flex flex-col border-base-300 bg-base-100 select-text"
        :class="overviewBelow ? 'w-full max-h-[26rem] rounded-box border'
          : layout.docked ? 'static shrink-0 border-l'
            : layout.sheet ? 'absolute inset-x-0 bottom-0 z-30 max-h-[58%] rounded-t-box border-t shadow-[0_-8px_24px_-12px_rgb(0_0_0/0.35)]'
              : 'absolute inset-y-0 right-0 z-30 border-l shadow-xl'"
        :style="overviewBelow || layout.sheet ? null : { width: layout.docked ? `${layout.widthRem}rem` : `min(100%, ${layout.widthRem}rem)` }"
        :aria-label="showDetails ? 'Source details' : activePath ? 'Shortest path' : selected ? 'Selected node' : 'Map overview'"
        data-testid="graph-panel"
      >
        <span v-if="layout.sheet && !overviewBelow" class="mx-auto mt-2 h-1 w-10 shrink-0 rounded-full bg-base-content/20" aria-hidden="true" />
        <slot v-if="showDetails" name="details" />

        <!-- Traced shortest path view -->
        <template v-else-if="activePath">
          <header class="flex items-start gap-2 px-4 pt-3 pb-3 border-b border-base-300/70">
            <div class="min-w-0 flex-1">
              <p class="text-xs text-primary font-medium">Shortest connection</p>
              <h3 class="font-semibold leading-snug text-[0.9375rem] mt-0.5 tabular-nums">
                {{ activePath.steps.length }} {{ activePath.steps.length === 1 ? 'hop' : 'hops' }} across {{ activePath.nodeIds.length }} nodes
              </h3>
            </div>
            <button class="btn btn-ghost btn-sm btn-square -mr-1" aria-label="Close path view" @click="clearPath"><X :size="15" /></button>
          </header>
          <div class="flex-1 min-h-0 overflow-y-auto px-4 py-4 space-y-3 text-sm" data-testid="graph-path-panel">
            <ol class="space-y-2">
              <li v-for="(nid, idx) in activePath.nodeIds" :key="nid" class="space-y-1">
                <button class="node-row bg-base-200/60" @click="focusNode(nid, { keepPath: true })">
                  <span class="count-pill">{{ idx + 1 }}</span>
                  <span class="min-w-0 flex-1 font-medium wrap-anywhere">{{ nodeTitle(nodeById[nid]) || nid }}</span>
                </button>
                <div v-if="idx < activePath.steps.length" class="pl-6 text-xs text-base-content/60 flex items-center gap-1.5">
                  <span aria-hidden="true">{{ activePath.steps[idx].direction === 'in' ? '↑' : '↓' }}</span>
                  <span>{{ activePath.steps[idx].says }}</span>
                </div>
              </li>
            </ol>
            <button
              v-if="lens === 'sources' && pathSourceIds.length > 0"
              type="button"
              class="btn btn-sm btn-outline w-full gap-1.5"
              @click="selectSources(pathSourceIds)"
            >
              <CheckSquare :size="14" aria-hidden="true" />
              Select {{ pathSourceIds.length }} {{ pathSourceIds.length === 1 ? 'source' : 'sources' }} on this path
            </button>
          </div>
        </template>

        <!-- Selected node: what it is, why it matters here, what to do with it -->
        <template v-else-if="selected">
          <header class="flex items-start gap-2 px-4 pt-3 pb-3 border-b border-base-300/70">
            <div class="min-w-0 flex-1">
              <p class="text-xs text-base-content/60">{{ kindLabel(selected) }}</p>
              <h3 class="font-semibold leading-snug text-[0.9375rem] mt-0.5 wrap-anywhere" :class="isAsCited(selected) ? 'italic' : ''" data-testid="graph-quickview-title">
                {{ nodeTitle(selected) }}
              </h3>
              <p v-if="metaLine(selected)" class="text-xs text-base-content/65 mt-1 wrap-anywhere">{{ metaLine(selected) }}</p>
            </div>
            <button class="btn btn-ghost btn-sm btn-square -mr-1" aria-label="Clear selection" @click="selectedId = null"><X :size="15" /></button>
          </header>
          <div class="flex-1 min-h-0 overflow-y-auto overflow-x-hidden px-4 py-4 space-y-5 text-sm wrap-anywhere" aria-live="polite" data-testid="graph-quickview">
            <div class="flex flex-wrap gap-2">
              <button v-if="selected.type === 'paper' || selected.in_collection" class="btn btn-sm btn-primary" @click="openNode(selected)">
                <BookOpen :size="14" aria-hidden="true" />Open details
              </button>
              <button
                v-else-if="canDownload && selected.downloadable"
                class="btn btn-sm btn-outline"
                :disabled="downloading"
                @click="downloadExternal(selected)"
              ><span v-if="downloading" class="loading loading-spinner loading-xs" /><Download v-else :size="14" aria-hidden="true" />Add to collection</button>
              <button
                v-if="lens !== 'sources' && selected.sources?.length"
                type="button"
                class="btn btn-sm btn-primary"
                data-testid="select-node-sources"
                @click="selectSources(selected.sources.map(s => s.document_id))"
              >
                <CheckSquare :size="14" aria-hidden="true" />Select {{ selected.sources.length }} {{ selected.sources.length === 1 ? 'source' : 'sources' }}
              </button>
              <button class="btn btn-sm btn-ghost" :title="localOf === selected.id ? 'Back to the whole map' : 'Show only what this connects to'" @click="localOf = localOf === selected.id ? null : selected.id">
                <Crosshair :size="14" aria-hidden="true" />{{ localOf === selected.id ? 'Whole map' : 'Only its links' }}
              </button>
              <button
                v-if="shown.edges.length > 0"
                type="button"
                class="btn btn-sm btn-ghost"
                title="Trace the shortest path from this node to another"
                data-testid="trace-path-btn"
                @click="startPathTrace(selected.id)"
              >
                <GitFork :size="14" aria-hidden="true" />Trace path
              </button>
            </div>

            <!-- Concept / People lens node summary & source citations -->
            <template v-if="lens !== 'sources'">
              <p v-if="selected.sentence" class="leading-snug text-base-content/80">{{ selected.sentence }}</p>
              <section v-if="selected.sources?.length" data-testid="concept-sources">
                <h4 class="panel-heading">In these sources <span class="font-normal tabular-nums text-base-content/55">{{ selected.source_count || selected.sources.length }}</span></h4>
                <ul class="space-y-0.5">
                  <li v-for="src in selected.sources" :key="src.document_id">
                    <button class="node-row" :title="src.title" @click="emit('open', src.document_id)">
                      <span class="min-w-0 flex-1 line-clamp-2">{{ src.title }}</span>
                    </button>
                  </li>
                </ul>
              </section>
              <section v-if="lensNeighbors.length">
                <h4 class="panel-heading">{{ lens === 'people' ? 'Co-authors' : 'Connected concepts' }} <span class="font-normal tabular-nums text-base-content/55">{{ lensNeighbors.length }}</span></h4>
                <ul class="space-y-0.5">
                  <li v-for="item in lensNeighbors.slice(0, expanded.neighbors ? Infinity : 10)" :key="item.node.id">
                    <button class="node-row" :title="nodeTitle(item.node)" @click="focusNode(item.node.id)">
                      <span class="legend-dot mt-1" :class="`legend-${groupOf(item.node, 'community', {}, activeCommunityOf)}`" aria-hidden="true" />
                      <span class="min-w-0 flex-1 line-clamp-2">{{ shortLabel(item.node, 100) }}</span>
                      <span class="shrink-0 text-xs tabular-nums text-base-content/55">{{ item.weight }}×</span>
                    </button>
                  </li>
                </ul>
                <button v-if="lensNeighbors.length > 10 && !expanded.neighbors" class="btn btn-ghost btn-xs text-xs px-0" @click="expanded.neighbors = true">
                  Show all {{ lensNeighbors.length }}
                </button>
              </section>
            </template>

            <!-- Sources lens quickview -->
            <template v-else>
              <!-- Inline Find evidence whenever this source matched the latest Find query -->
              <section
                v-if="selectedFindHit"
                class="rounded-box border border-primary/30 bg-primary/5 p-3 space-y-2"
                data-testid="graph-find-evidence"
              >
                <div class="flex items-center justify-between gap-2">
                  <h4 class="text-xs font-semibold text-primary">
                    Matched Find ({{ selectedFindHit.count }} {{ selectedFindHit.count === 1 ? 'passage' : 'passages' }})
                  </h4>
                  <button
                    type="button"
                    class="btn btn-ghost btn-xs h-5 min-h-0 px-1.5 text-primary font-normal"
                    data-testid="graph-jump-find"
                    @click="jumpToFindSource(selected.id)"
                  >View in Find</button>
                </div>
                <p v-if="searchStore.lastQuery" class="text-[11px] text-base-content/60 line-clamp-2">
                  Query: “{{ searchStore.lastQuery }}”
                </p>
                <ul v-if="selectedFindHit.excerpts?.length" class="space-y-1.5">
                  <li v-for="(ex, idx) in selectedFindHit.excerpts" :key="idx" class="text-xs leading-relaxed text-base-content/85">
                    <span v-if="ex.page" class="font-mono text-[10px] text-primary mr-1">p.{{ ex.page }}</span>
                    <span>“{{ ex.text }}”</span>
                  </li>
                </ul>
              </section>

              <section v-if="role.length || verdicts[selected.id]" data-testid="graph-role">
                <h4 class="panel-heading">Why it matters here</h4>
                <ul class="space-y-1.5">
                  <li v-if="verdicts[selected.id]" class="flex flex-wrap items-center gap-2">
                    <span class="badge badge-sm" :class="VERDICTS[verdicts[selected.id].verdict]?.tone">{{ VERDICTS[verdicts[selected.id].verdict]?.label }}</span>
                    <span class="text-base-content/70">for “{{ relevanceQuestion }}”</span>
                  </li>
                  <li v-for="line in role" :key="line.key" :class="line.key === 'caveat' ? 'text-xs text-base-content/60' : 'leading-snug'">
                    {{ line.text }}
                    <span v-if="line.detail" class="block text-xs text-base-content/65 mt-0.5">{{ line.detail }}</span>
                  </li>
                </ul>
              </section>

              <section v-if="selected.abstract">
                <h4 class="panel-heading">{{ selected.form === 'document' ? 'Summary' : selected.abstract_source?.kind === 'opening' ? 'Opening' : 'Abstract' }}</h4>
                <p class="leading-relaxed whitespace-pre-line" :class="abstractOpen ? '' : 'line-clamp-6'">{{ selected.abstract }}</p>
                <button v-if="selected.abstract.length > 420" class="btn btn-ghost btn-xs text-xs px-0 mt-1" @click="abstractOpen = !abstractOpen">
                  {{ abstractOpen ? 'Show less' : 'Show more' }}
                </button>
                <p v-if="selected.form !== 'document'" class="text-xs text-base-content/55 mt-1">{{ abstractLabel(selected.abstract_source) }}</p>
              </section>
              <section v-else-if="selected.as_cited">
                <h4 class="panel-heading">As your sources cite it</h4>
                <p class="leading-relaxed text-base-content/75 italic">{{ selected.as_cited }}</p>
              </section>
              <p v-else-if="selected.link_target" class="text-xs text-base-content/60 wrap-anywhere">Written as “{{ selected.as_written }}”.</p>
              <p v-else-if="selected.form !== 'document'" class="text-xs text-base-content/60">No abstract found.</p>

              <section v-for="group in linkGroups" :key="group.key">
                <h4 class="panel-heading">{{ group.title }} <span class="font-normal tabular-nums text-base-content/55">{{ group.items.length }}</span></h4>
                <ul class="space-y-0.5">
                  <li v-for="item in group.items.slice(0, group.limit)" :key="item.node.id">
                    <button class="node-row" :title="nodeTitle(item.node)" @click="focusNode(item.node.id)">
                      <span class="legend-dot mt-1" :class="`legend-${groupOf(item.node, settings.colorBy, verdicts, activeCommunityOf, propertyColors)}`" aria-hidden="true" />
                      <span class="min-w-0 flex-1 line-clamp-2" :class="isAsCited(item.node) ? 'italic text-base-content/70' : ''">{{ shortLabel(item.node, 120) }}</span>
                      <span v-if="group.says && item.says && item.says !== 'links to'" class="shrink-0 text-xs text-base-content/55">{{ item.says }}</span>
                    </button>
                  </li>
                </ul>
                <button v-if="group.items.length > group.limit" class="btn btn-ghost btn-xs text-xs px-0" @click="expanded[group.key] = true">
                  Show all {{ group.items.length }}
                </button>
                <p v-if="!group.items.length" class="text-xs text-base-content/60">{{ group.empty }}</p>
              </section>
            </template>
          </div>
        </template>

        <!-- Map overview: what the map says at a glance -->
        <template v-else>
          <header class="flex items-start gap-2 px-4 pt-3 pb-3 border-b border-base-300/70">
            <div class="min-w-0 flex-1">
              <h3 class="font-semibold text-[0.9375rem]">Overview</h3>
              <p class="text-xs text-base-content/65 mt-0.5">
                {{ overviewLine }}
              </p>
            </div>
            <button class="btn btn-ghost btn-sm btn-square -mr-1" aria-label="Hide the overview" title="Hide the overview" @click="setOverview(false)"><PanelRightClose :size="15" /></button>
          </header>
          <div class="flex-1 min-h-0 overflow-y-auto overflow-x-hidden px-4 py-4 space-y-6 text-sm wrap-anywhere" data-testid="graph-overview">
            <!-- Interactive Legend: click any group to highlight its cluster on the map -->
            <section data-testid="graph-legend">
              <div class="flex items-center justify-between gap-2">
                <h4 class="panel-heading mb-0">Color: {{ colorLabel }}</h4>
                <button class="btn btn-ghost btn-xs text-xs" @click="openSettings('groups')">Change</button>
              </div>
              <ul v-if="activeLegendItems.length" class="legend-row" :data-testid="settings.colorBy === 'property' ? 'property-legend' : 'interactive-legend'">
                <li v-for="item in activeLegendItems" :key="item.group">
                  <button
                    type="button"
                    class="legend-btn"
                    :class="{ 'is-active': activeGroupFilter?.group === item.group }"
                    :aria-pressed="activeGroupFilter?.group === item.group"
                    :title="`Highlight ${item.label} on the map`"
                    @click="toggleGroupFilter(item)"
                  >
                    <span class="legend-dot" :class="`legend-${item.group}`" aria-hidden="true" />
                    <span>{{ item.label }}</span>
                    <span v-if="item.size != null" class="tabular-nums text-base-content/55">{{ item.size }}</span>
                  </button>
                </li>
              </ul>
              <div v-else-if="effectiveColorBy === 'year' && years" class="mt-1.5 space-y-1 text-xs text-base-content/70">
                <div class="h-2 rounded-full legend-years" aria-hidden="true" />
                <div class="flex justify-between tabular-nums"><span>{{ years.min }}</span><span>{{ years.max }}</span></div>
              </div>
              <p v-else-if="effectiveColorBy === 'community'" class="mt-1 text-xs text-base-content/60">Groups are not available for this map.</p>
              <p v-if="effectiveColorBy === 'community' && activeNetwork?.definitions?.community" class="mt-1.5 text-xs text-base-content/60">{{ activeNetwork.definitions.community }}</p>
              <p v-if="effectiveColorBy === 'relevance' && relevanceQuestion" class="mt-1.5 text-xs text-base-content/60">Screened for “{{ relevanceQuestion }}”</p>
              <div
                v-if="lens === 'sources' && insights.supersedeLinks > 0"
                class="mt-2 flex items-center gap-2 text-xs text-base-content/75"
                data-testid="supersede-edge-legend"
              >
                <span class="inline-flex items-center gap-0.5 text-warning shrink-0" aria-hidden="true">
                  <span class="block w-4 h-0.5 rounded-full bg-warning"></span>
                  <span class="text-[10px] leading-none">▸</span>
                </span>
                <span>Replaces older version ({{ insights.supersedeLinks }})</span>
              </div>
              <p class="mt-1.5 text-xs text-base-content/60">
                {{ sizeCaption }}<template v-if="activeLegendItems.length > 1"> Click any legend group to isolate it.</template>
              </p>
            </section>

            <template v-if="lens === 'sources'">
              <div v-if="graph && !insights.links" class="space-y-2 border-l-2 border-base-300 pl-3 text-sm">
                <p v-if="hasLinks">None of the sources drawn here link to or cite each other.</p>
                <p v-else>None of these sources cite or link to each other, and no cited work reaches the current threshold.</p>
                <button v-if="settings.showCited && settings.minCitations > 1" class="btn btn-sm" @click="settings.minCitations = 1">
                  Show works cited by just one source
                </button>
                <button v-else-if="!settings.showCited" class="btn btn-sm" @click="settings.showCited = true">Show cited works</button>
              </div>

              <section v-if="insights.missingFiles.length" data-testid="map-missing-files">
                <h4 class="panel-heading">Linked, but not in your collection</h4>
                <p class="caption">Files your sources link to that this collection does not have: add them, or fix the link.</p>
                <ul class="space-y-0.5">
                  <li v-for="item in insights.missingFiles" :key="item.node.id">
                    <button class="node-row" :title="item.node.as_written" @click="focusNode(item.node.id)">
                      <span class="count-pill" :title="`Linked from ${item.count} of your sources`">{{ item.count }}</span>
                      <span class="min-w-0 flex-1 line-clamp-2">{{ item.node.as_written }}</span>
                    </button>
                  </li>
                </ul>
              </section>

              <section v-if="insights.linkHubs.length" data-testid="map-link-hubs">
                <h4 class="panel-heading">Linked to most</h4>
                <p class="caption">The sources the others point to: where to start reading.</p>
                <ul class="space-y-0.5">
                  <li v-for="item in insights.linkHubs" :key="item.node.id">
                    <button class="node-row" :title="nodeTitle(item.node)" @click="focusNode(item.node.id)">
                      <span class="count-pill" :title="`Linked from ${item.count} of your sources`">{{ item.count }}</span>
                      <span class="min-w-0 flex-1 line-clamp-2">{{ shortLabel(item.node, 120) }}</span>
                    </button>
                  </li>
                </ul>
              </section>

              <section v-if="insights.missing.length">
                <h4 class="panel-heading">Cited most, not in your collection</h4>
                <p class="caption">What your sources lean on that you haven't added: usually the next thing to read.</p>
                <ul class="space-y-0.5">
                  <li v-for="item in insights.missing" :key="item.node.id" class="flex items-start gap-1">
                    <button class="node-row" :title="nodeTitle(item.node)" @click="focusNode(item.node.id)">
                      <span class="count-pill" :title="`Cited by ${item.count} of your sources`">{{ item.count }}</span>
                      <span class="min-w-0 flex-1 line-clamp-2" :class="isAsCited(item.node) ? 'italic text-base-content/70' : ''">{{ shortLabel(item.node, 120) }}</span>
                    </button>
                    <button
                      v-if="canDownload && item.node.downloadable"
                      class="btn btn-ghost btn-xs btn-square mt-0.5"
                      :disabled="downloading"
                      :aria-label="`Add ${shortLabel(item.node, 60)} to the collection`"
                      title="Add to collection"
                      @click="downloadExternal(item.node)"
                    ><Download :size="13" /></button>
                  </li>
                </ul>
              </section>

              <section v-if="insights.hubs.length">
                <h4 class="panel-heading">Cited most by your sources</h4>
                <ul class="space-y-0.5">
                  <li v-for="item in insights.hubs" :key="item.node.id">
                    <button class="node-row" :title="nodeTitle(item.node)" @click="focusNode(item.node.id)">
                      <span class="count-pill" :title="`Cited by ${item.count} of your sources`">{{ item.count }}</span>
                      <span class="min-w-0 flex-1 line-clamp-2">{{ shortLabel(item.node, 120) }}</span>
                    </button>
                  </li>
                </ul>
              </section>

              <ResearchNetworkPanel
                v-if="networks.citation"
                section="papers"
                :citation="networks.citation"
                :node-by-id="nodeById"
                @focus="focusNode"
                @open="emit('open', $event)"
              />

              <section v-if="insights.outside.length">
                <h4 class="panel-heading">In the collection, outside the selection</h4>
                <ul class="space-y-0.5">
                  <li v-for="item in insights.outside" :key="item.node.id">
                    <button class="node-row" :title="nodeTitle(item.node)" @click="focusNode(item.node.id)">
                      <span class="count-pill">{{ item.count }}</span>
                      <span class="min-w-0 flex-1 line-clamp-2">{{ shortLabel(item.node, 120) }}</span>
                    </button>
                  </li>
                </ul>
              </section>

              <ResearchNetworkPanel
                v-if="networks.authors?.key_nodes?.length"
                section="people"
                :authors="networks.authors"
                @focus="focusNode"
                @open="emit('open', $event)"
              />
              <ResearchNetworkPanel
                v-if="networks.entities?.key_nodes?.length"
                section="concepts"
                :entities="networks.entities"
                @focus="focusNode"
                @open="emit('open', $event)"
              />

              <p v-if="insights.orphans" class="text-xs text-base-content/65">
                {{ insights.orphans }} source{{ insights.orphans === 1 ? '' : 's' }} connect{{ insights.orphans === 1 ? 's' : '' }} to nothing here.
                <button class="link link-hover" @click="settings.showOrphans = !settings.showOrphans">{{ settings.showOrphans ? 'Hide' : 'Show' }} {{ insights.orphans === 1 ? 'it' : 'them' }}</button>
              </p>
            </template>

            <!-- Concepts / People lens overview -->
            <template v-else>
              <section v-if="topLensNodes.length">
                <h4 class="panel-heading">{{ lens === 'people' ? 'Most connected people' : 'Most connected concepts' }}</h4>
                <ul class="space-y-0.5">
                  <li v-for="node in topLensNodes" :key="node.id">
                    <button class="node-row" :title="nodeTitle(node)" @click="focusNode(node.id)">
                      <span class="count-pill" :title="`Appears in ${node.source_count || 0} sources`">{{ node.source_count || shown.degree[node.id] || 0 }}</span>
                      <span class="min-w-0 flex-1 line-clamp-2">{{ shortLabel(node, 100) }}</span>
                    </button>
                  </li>
                </ul>
              </section>
              <ResearchNetworkPanel
                v-if="lens === 'people' && networks.authors"
                section="people"
                :authors="networks.authors"
                @focus="focusNode"
                @open="emit('open', $event)"
              />
              <ResearchNetworkPanel
                v-if="lens === 'concepts' && networks.entities"
                section="concepts"
                :entities="networks.entities"
                @focus="focusNode"
                @open="emit('open', $event)"
              />
            </template>
          </div>
        </template>
      </aside>
      </Teleport>
    </div>
    <div :id="belowId" data-testid="graph-below" />
  </div>
</template>

<script setup>
import { computed, nextTick, onBeforeUnmount, onMounted, reactive, ref, shallowRef, useSlots, watch } from 'vue'
import ForceGraph from 'force-graph'
import { forceCollide, forceX, forceY } from 'd3-force-3d'
import {
  Activity, BookOpen, CheckSquare, ChevronRight, Clock, Crosshair, Download, GitFork, Maximize, Minus,
  PanelRightClose, PanelRightOpen, Pause, PinOff, Play, Plus, RotateCcw, Search, Settings2, X,
} from 'lucide-vue-next'
import {
  DEFAULT_SETTINGS, RELEVANCE_LEGEND, SIZE_OPTIONS, SLIDERS, TYPE_LEGEND, colorableProperties, communityLegend, connections,
  exportGraphJson, exportGraphMermaid, exportGraphMl, filterByYear, groupOf, isAsCited, labelAlpha, labelRank, loadSettings,
  localIds, mapInsights, matchesQuery, metricIndex, metricRadius, neighborIds, nodeRadius, nodeRole, nodesInGroup, panelLayout,
  placeLabels, projectNetworkGraph, propertySlots, saveSettings, shortLabel, shortestPath, visibleGraph, wrapLabel, yearRange,
  yearStrength,
} from '../utils/citationGraph.js'
import ResearchNetworkPanel from './ResearchNetworkPanel.vue'
import { researchApi, authorsShort, abstractLabel, propertyLabel, VERDICTS } from '../utils/researchApi.js'
import { useUiStore } from '../stores/uiStore'
import { useBackgroundJobsStore } from '../stores/backgroundJobsStore'
import { useChangesStore } from '../stores/changesStore'
import { useSearchStore } from '../stores/searchStore'
import { useSelectionStore } from '../stores/selectionStore'

const props = defineProps({
  collectionId: { type: String, required: true },
  documentIds: { type: Array, default: null },
  canDownload: { type: Boolean, default: false },
  refreshKey: { type: Number, default: 0 },
  // The Library's current question, the default for color by relevance.
  question: { type: String, default: '' },
  // The source whose details the parent shows in this map's side panel
  // (through the #details slot), or null.
  detailsId: { type: String, default: null },
})
const emit = defineEmits(['open', 'close-details'])
const slots = useSlots()

const ui = useUiStore()
const jobsStore = useBackgroundJobsStore()
const changesStore = useChangesStore()
const searchStore = useSearchStore()
const selectionStore = useSelectionStore()

const sections = [
  { id: 'filters', label: 'Filters' },
  { id: 'groups', label: 'Color' },
  { id: 'display', label: 'Display' },
  { id: 'forces', label: 'Layout' },
]
const open = reactive({ filters: true, groups: true, display: false, forces: false })

const settings = reactive(loadSettings())
const settingsOpen = ref(false)
const graph = shallowRef(null)
const lens = ref('sources') // 'sources' | 'concepts' | 'people'
const selectedId = ref(null)
const hoveredId = ref(null)
const localOf = ref(null)
const downloading = ref(false)
const abstractOpen = ref(false)
const expanded = reactive({})
const frame = ref(null)
const host = ref(null)

// Dynamic exploration states: legend cluster filter, Find/Changes overlays, shortest-path tracer, timeline, pinned nodes.
const activeGroupFilter = ref(null) // { group, label }
const highlightFind = ref(false)
const highlightChanges = ref(false)
const pickingPathFrom = ref('')
const activePath = shallowRef(null)
const timelineOpen = ref(false)
const timelineYear = ref(null)
const timelinePlaying = ref(false)
const pinnedIds = reactive(new Set())
let timelineTimer = null

// ── data ────────────────────────────────────────────────────────────────

// The network measures (key papers, people, concepts, communities). They are
// extra: if a call fails the map still works and the panel simply has no data.
const NO_NETWORKS = { citation: null, authors: null, entities: null }
const networks = shallowRef(NO_NETWORKS)
let graphSeq = 0
let networkSeq = 0
let networkScope = ''

async function loadGraph(args) {
  const seq = ++graphSeq
  try {
    const data = await researchApi.graph(props.collectionId, args)
    if (seq === graphSeq) graph.value = data
  } catch (err) {
    if (seq === graphSeq) ui.toastError(err, 'Could not load the graph')
  }
}

// Separate from the graph, because the analysis can take far longer than the
// map: the map never waits for it. Results of another collection or selection
// are cleared at once rather than shown under this one.
async function loadNetworks(args) {
  const seq = ++networkSeq
  const scope = `${props.collectionId}|${(props.documentIds || []).join(',')}`
  if (scope !== networkScope) {
    networkScope = scope
    networks.value = NO_NETWORKS
  }
  const results = await Promise.allSettled(['citation', 'authors', 'entities'].map(
    kind => researchApi.network(props.collectionId, { ...args, graph: kind })))
  if (seq !== networkSeq) return   // a newer request has superseded this one
  const [citation, authors, entities] = results.map(r => (r.status === 'fulfilled' ? r.value : null))
  networks.value = { citation, authors, entities }
}

function load() {
  // Link targets come with the externals; the map filters each kind itself.
  const args = { includeExternal: settings.showCited || settings.showLinkTargets !== false, minCitations: settings.minCitations, documentIds: props.documentIds }
  loadGraph(args)
  loadNetworks(args)
}
watch(() => [props.collectionId, props.refreshKey, settings.showCited, settings.showLinkTargets, settings.minCitations,
  (props.documentIds || []).join(',')], load, { immediate: true })

// Screening verdicts for one question, from Library → Screen.
const questions = ref([])
const relevanceQuestion = ref('')
const verdicts = shallowRef({})
async function loadVerdicts() {
  try {
    const data = await researchApi.readingList(props.collectionId, relevanceQuestion.value || null)
    questions.value = data.questions || []
    if (!relevanceQuestion.value && questions.value.length) {
      relevanceQuestion.value = questions.value.includes(props.question) ? props.question : questions.value[0]
      return   // the watcher below loads that question's verdicts
    }
    verdicts.value = relevanceQuestion.value
      ? Object.fromEntries((data.items || []).map(i => [i.document_id, i])) : {}
  } catch { verdicts.value = {} }
}
watch(() => [props.collectionId, props.refreshKey, relevanceQuestion.value, settings.colorBy], () => {
  if (settings.colorBy === 'relevance') loadVerdicts()
}, { immediate: true })
watch(verdicts, () => redraw())

// ── multi-lens network model ────────────────────────────────────────────

const conceptsGraph = computed(() => projectNetworkGraph(networks.value.entities, 'concepts'))
const peopleGraph = computed(() => projectNetworkGraph(networks.value.authors, 'people'))

const lensOptions = computed(() => {
  const list = [{ id: 'sources', label: 'Sources', count: (graph.value?.nodes || []).filter(n => n.type === 'paper').length }]
  if (conceptsGraph.value.nodes.length > 0) {
    list.push({ id: 'concepts', label: 'Concepts', count: conceptsGraph.value.nodes.length })
  }
  if (peopleGraph.value.nodes.length > 0) {
    list.push({ id: 'people', label: 'People', count: peopleGraph.value.nodes.length })
  }
  return list
})
const hasNetworkLenses = computed(() => lensOptions.value.length > 1)

watch(lensOptions, (opts) => {
  if (!opts.some(o => o.id === lens.value)) lens.value = 'sources'
})

function setLens(next) {
  if (lens.value === next) return
  stopTimelinePlay()
  lens.value = next
  selectedId.value = null
  hoveredId.value = null
  localOf.value = null
  activeGroupFilter.value = null
  clearPath()
  pinnedIds.clear()
  nodeCache.clear()
  labelCache.clear()
}

const activeNetwork = computed(() => {
  if (lens.value === 'concepts') return networks.value.entities
  if (lens.value === 'people') return networks.value.authors
  return networks.value.citation
})

const metrics = computed(() => metricIndex(activeNetwork.value))
const activeCommunityOf = computed(() => Object.fromEntries(
  Object.values(metrics.value.byId).filter(r => r.community !== null && r.community !== undefined).map(r => [r.id, r.community])))
const communityRows = computed(() => communityLegend(activeNetwork.value))

// On Concepts / People lenses, default colour-by to Louvain community groups.
const effectiveColorBy = computed(() => {
  if (lens.value !== 'sources') return settings.colorBy === 'none' ? 'none' : 'community'
  return settings.colorBy
})

// Relevance and year describe papers; a front-matter detail ("department")
// describes documents. Only the ones that mean something here are offered.
const colorOptions = computed(() => {
  if (lens.value !== 'sources') {
    return [{ id: 'community', label: 'Group' }, { id: 'none', label: 'None' }]
  }
  return [
    { id: 'type', label: 'Type' },
    ...(propertyKeys.value.length ? [{ id: 'property', label: 'Detail' }] : []),
    ...(hasPapers.value ? [{ id: 'relevance', label: 'Relevance' }, { id: 'year', label: 'Year' }] : []),
    { id: 'community', label: 'Group' }, { id: 'none', label: 'None' },
  ]
})
const sliderLabels = {
  textFade: 'Titles appear when zoomed in to', nodeSize: 'Dot size', linkThickness: 'Line thickness',
  centerForce: 'Center force', repelForce: 'Repel force', linkForce: 'Link force', linkDistance: 'Link distance',
}

const sizeDefinition = computed(() => activeNetwork.value?.definitions?.[settings.sizeBy] || '')
const sizeCaption = computed(() => settings.sizeBy === 'citations' || !sizeDefinition.value
  ? 'Bigger dots have more links.' : `Dot size shows ${sizeDefinition.value.charAt(0).toLowerCase()}${sizeDefinition.value.slice(1)}`)
const colorLabel = computed(() => effectiveColorBy.value === 'property' && settings.colorProperty
  ? propertyLabel(settings.colorProperty)
  : colorOptions.value.find(o => o.id === effectiveColorBy.value)?.label || (effectiveColorBy.value === 'community' ? 'Group' : 'None'))
const reliable = computed(() => networks.value.citation?.reliability?.reliable !== false)
const role = computed(() => lens.value === 'sources'
  ? nodeRole(selected.value, {
    links: selectedLinks.value, shown: shown.value, brokers: networks.value.citation?.brokers || [], reliable: reliable.value,
  })
  : [])
function openSettings(section) {
  open[section] = true
  settingsOpen.value = true
}

// Radius of a dot: links by default, or a network measure when chosen.
function radiusOf(node) {
  const size = settings.nodeSize
  if (settings.sizeBy === 'citations') {
    const deg = lens.value === 'sources'
      ? (shown.value.degree[node.id] || 0)
      : Math.max(shown.value.degree[node.id] || 0, node.source_count || 0)
    return nodeRadius(node, deg, size)
  }
  const row = metrics.value.byId[node.id]
  return metricRadius(node, row?.[settings.sizeBy], metrics.value.max[settings.sizeBy], size)
}

const baseSourcesGraph = computed(() => visibleGraph(graph.value, settings, localOf.value))
const fullYears = computed(() => yearRange(baseSourcesGraph.value.nodes))

// Visible graph for whichever lens is active (applying local neighborhood and timeline).
const shown = computed(() => {
  if (lens.value === 'sources') {
    if (timelineOpen.value && Number.isFinite(timelineYear.value)) {
      return filterByYear(baseSourcesGraph.value, timelineYear.value)
    }
    return baseSourcesGraph.value
  }
  const projected = lens.value === 'concepts' ? conceptsGraph.value : peopleGraph.value
  if (localOf.value && projected.nodes.some(n => n.id === localOf.value)) {
    const keep = localIds(localOf.value, projected.edges, settings.localDepth)
    const nodes = projected.nodes.filter(n => keep.has(n.id))
    const edges = projected.edges.filter(e => keep.has(e.source) && keep.has(e.target))
    const deg = {}
    for (const e of edges) {
      deg[e.source] = (deg[e.source] || 0) + 1
      deg[e.target] = (deg[e.target] || 0) + 1
    }
    return { nodes, edges, degree: deg }
  }
  return projected
})

const nodeById = computed(() => Object.fromEntries((shown.value.nodes || []).map(n => [n.id, n])))
const selected = computed(() => nodeById.value[selectedId.value] || null)
const years = computed(() => yearRange(shown.value.nodes))
const insights = computed(() => mapInsights(shown.value))
const sourceNodes = computed(() => (graph.value?.nodes || []).filter(n => n.type === 'paper'))
const hasPapers = computed(() => !graph.value || sourceNodes.value.some(n => n.form !== 'document'))
const hasLinks = computed(() => Boolean(graph.value?.stats?.link_edges)
  || (graph.value?.edges || []).some(e => e.kind === 'link'))
const propertyKeys = computed(() => colorableProperties(sourceNodes.value))

// A colour choice that means nothing here falls back to type.
watch([propertyKeys, hasPapers, graph], () => {
  if (!graph.value) return
  if (settings.colorBy === 'property' && !propertyKeys.value.length) settings.colorBy = 'type'
  if (settings.colorBy === 'property' && !propertyKeys.value.includes(settings.colorProperty)) {
    settings.colorProperty = propertyKeys.value[0] || ''
  }
  if (['relevance', 'year'].includes(settings.colorBy) && !hasPapers.value) settings.colorBy = 'type'
})
const propertyColors = computed(() => effectiveColorBy.value === 'property'
  ? propertySlots(shown.value.nodes, settings.colorProperty) : null)
watch(propertyColors, () => redraw())

// Find-search matches present on the current Sources map.
const findMatchIds = computed(() => {
  const hits = searchStore.matchedSourcesById
  if (!hits || !hits.size) return new Set()
  const present = new Set()
  for (const n of shown.value.nodes) {
    const did = n.document_id || n.id
    if (hits.has(did)) present.add(n.id)
  }
  return present
})
watch(findMatchIds, (ids) => {
  if (ids.size === 0) highlightFind.value = false
})

// Recently updated sources and their 1-hop dependents present on the Sources map.
const recentChangeIds = computed(() => {
  const events = changesStore.events || []
  if (!events.length) return new Set()
  const changed = new Set()
  const impacted = new Set()
  for (const ev of events) {
    for (const did of ev.document_ids || []) changed.add(did)
    for (const row of ev.affects?.linked_from || []) if (row.document_id) impacted.add(row.document_id)
    for (const row of ev.affects?.cited_by || []) if (row.document_id) impacted.add(row.document_id)
  }
  if (!changed.size && !impacted.size) return new Set()
  const present = new Set()
  for (const n of shown.value.nodes) {
    const did = n.document_id || n.id
    if (changed.has(did) || impacted.has(did)) present.add(n.id)
  }
  return present
})
watch(recentChangeIds, (ids) => {
  if (ids.size === 0) highlightChanges.value = false
})

// Interactive legend items & cluster filtering.
const legend = computed(() => {
  if (effectiveColorBy.value === 'relevance') return RELEVANCE_LEGEND
  if (effectiveColorBy.value === 'type') {
    const drawn = new Set(shown.value.nodes.map(n => groupOf(n, 'type')))
    return TYPE_LEGEND.filter(row => drawn.has(row.group))
  }
  return []
})
const activeLegendItems = computed(() => {
  if (effectiveColorBy.value === 'property' && propertyColors.value?.legend?.length) return propertyColors.value.legend
  if (effectiveColorBy.value === 'community' && communityRows.value.length) return communityRows.value
  return legend.value
})
watch(() => [effectiveColorBy.value, settings.colorProperty, lens.value], () => {
  activeGroupFilter.value = null
})
function toggleGroupFilter(item) {
  activeGroupFilter.value = activeGroupFilter.value?.group === item.group ? null : item
}
const groupFilterIds = computed(() => activeGroupFilter.value
  ? nodesInGroup(shown.value.nodes, activeGroupFilter.value.group, effectiveColorBy.value, verdicts.value, activeCommunityOf.value, propertyColors.value)
  : null)
const groupFilterSourceIds = computed(() => {
  if (!groupFilterIds.value || lens.value !== 'sources') return []
  return shown.value.nodes
    .filter(n => groupFilterIds.value.has(n.id) && (n.type === 'paper' || n.in_collection))
    .map(n => n.document_id || n.id)
    .filter(Boolean)
})

// Neighbors & top nodes for Concepts / People lenses.
const lensNeighbors = computed(() => {
  if (lens.value === 'sources' || !selected.value) return []
  const id = selected.value.id
  const out = []
  for (const e of shown.value.edges || []) {
    const s = e.source?.id ?? e.source
    const t = e.target?.id ?? e.target
    const otherId = s === id ? t : t === id ? s : null
    if (!otherId || !nodeById.value[otherId]) continue
    out.push({ node: nodeById.value[otherId], weight: e.weight || 1 })
  }
  return out.sort((a, b) => b.weight - a.weight || shortLabel(a.node, 80).localeCompare(shortLabel(b.node, 80)))
})
const topLensNodes = computed(() => {
  if (lens.value === 'sources') return []
  return [...shown.value.nodes]
    .sort((a, b) => (b.source_count || shown.value.degree[b.id] || 0) - (a.source_count || shown.value.degree[a.id] || 0))
    .slice(0, 8)
})

// ── hover peek & inline Find evidence ───────────────────────────────────

const hoveredNode = computed(() => (hoveredId.value ? nodeById.value[hoveredId.value] || null : null))

function findHitFor(node) {
  if (!node || lens.value !== 'sources') return null
  const hits = searchStore.matchedSourcesById
  if (!hits || !hits.size) return null
  return hits.get(node.id) || hits.get(node.document_id) || hits.get(node.filename) || null
}

const hoveredFindHit = computed(() => findHitFor(hoveredNode.value))
const selectedFindHit = computed(() => findHitFor(selected.value))

function jumpToFindSource(sourceId) {
  if (!sourceId) return
  searchStore.setActiveSourceFilter(sourceId)
  ui.openView('search')
}

watch(
  () => [ui.graphHighlightFind, findMatchIds.value.size],
  ([requested, count]) => {
    if (requested && count > 0) {
      lens.value = 'sources'
      highlightFind.value = true
      ui.graphHighlightFind = false
    } else if (requested) {
      ui.graphHighlightFind = false
    }
  },
  { immediate: true },
)

// ── shortest-path tracer ────────────────────────────────────────────────

const pathTargetQuery = ref('')

const pathTargetCandidates = computed(() => {
  if (!pickingPathFrom.value) return []
  const q = pathTargetQuery.value.trim()
  if (!q) return []
  return shown.value.nodes
    .filter(n => n.id !== pickingPathFrom.value && matchesQuery(n, q))
    .sort((a, b) => (shown.value.degree[b.id] || 0) - (shown.value.degree[a.id] || 0))
    .slice(0, 6)
})

function startPathTrace(fromId) {
  activePath.value = null
  pickingPathFrom.value = fromId
  pathTargetQuery.value = ''
}
function clearPath() {
  pickingPathFrom.value = ''
  pathTargetQuery.value = ''
  activePath.value = null
}
function resolvePathTo(targetId) {
  const start = pickingPathFrom.value
  if (!start || !targetId || targetId === start) return
  pickingPathFrom.value = ''
  pathTargetQuery.value = ''
  const found = shortestPath(start, targetId, shown.value.edges)
  if (!found) {
    ui.notify('No connection between those two nodes in the current view.', 'info')
    return
  }
  activePath.value = found
  selectedId.value = null
  if (layout.value.autoOverview) settings.showPanel = true
}
const pathSourceIds = computed(() => {
  if (!activePath.value || lens.value !== 'sources') return []
  return activePath.value.nodeIds
    .map(id => nodeById.value[id])
    .filter(n => n && (n.type === 'paper' || n.in_collection))
    .map(n => n.document_id || n.id)
    .filter(Boolean)
})

// ── timeline playback ───────────────────────────────────────────────────

function stopTimelinePlay() {
  timelinePlaying.value = false
  if (timelineTimer) { clearInterval(timelineTimer); timelineTimer = null }
}
function toggleTimeline() {
  if (timelineOpen.value) {
    closeTimeline()
    return
  }
  if (!fullYears.value) return
  timelineYear.value = fullYears.value.max
  timelineOpen.value = true
}
function closeTimeline() {
  stopTimelinePlay()
  timelineOpen.value = false
}
function toggleTimelinePlay() {
  if (timelinePlaying.value) {
    stopTimelinePlay()
    return
  }
  if (!fullYears.value) return
  if (timelineYear.value >= fullYears.value.max) timelineYear.value = fullYears.value.min
  timelinePlaying.value = true
  timelineTimer = setInterval(() => {
    if (!fullYears.value || timelineYear.value >= fullYears.value.max) {
      stopTimelinePlay()
      return
    }
    timelineYear.value += 1
  }, 650)
}

// ── status & overview copy ──────────────────────────────────────────────

const plural = (n, one, many) => `${n} ${n === 1 ? one : many}`
const statusLine = computed(() => {
  if (lens.value === 'concepts') {
    return [plural(shown.value.nodes.length, 'concept', 'concepts'),
      plural(shown.value.edges.length, 'co-occurrence', 'co-occurrences')].join(' · ')
  }
  if (lens.value === 'people') {
    return [plural(shown.value.nodes.length, 'person', 'people'),
      plural(shown.value.edges.length, 'co-authorship', 'co-authorships')].join(' · ')
  }
  const sources = shown.value.nodes.filter(n => n.type === 'paper').length
  const others = shown.value.nodes.length - sources
  return [plural(sources, 'source', 'sources'),
    others ? plural(others, 'other', 'others') : '',
    plural(shown.value.edges.length, 'connection', 'connections')].filter(Boolean).join(' · ')
})
const overviewLine = computed(() => {
  if (lens.value !== 'sources') return statusLine.value
  const i = insights.value
  return [
    plural(i.papers, 'source', 'sources'),
    i.documentLinks ? plural(i.documentLinks, 'link', 'links') : '',
    i.supersedeLinks ? plural(i.supersedeLinks, 'replacement', 'replacements') : '',
    i.citationLinks || (!i.documentLinks && !i.supersedeLinks) ? plural(i.citationLinks, 'citation', 'citations') : '',
    i.missingFilesTotal ? plural(i.missingFilesTotal, 'missing file', 'missing files') : '',
    settings.showCited && i.missingTotal ? `${plural(i.missingTotal, 'cited work', 'cited works')} you don't have` : '',
  ].filter(Boolean).join(' · ')
})
const matchList = computed(() => settings.search.trim()
  ? shown.value.nodes.filter(n => matchesQuery(n, settings.search))
    .sort((a, b) => (shown.value.degree[b.id] || 0) - (shown.value.degree[a.id] || 0))
  : [])
const matchIds = computed(() => new Set(matchList.value.map(n => n.id)))
const matchCursor = ref(0)
watch(() => settings.search, () => { matchCursor.value = 0 })
const focus = computed(() => {
  if (activePath.value) return activePath.value.nodeSet
  const id = hoveredId.value || selectedId.value
  return id ? neighborIds(id, shown.value.edges) : null
})
watch(selectedId, (id) => {
  abstractOpen.value = false
  for (const key of Object.keys(expanded)) delete expanded[key]
  if (id && layout.value.autoOverview) settings.showPanel = true
  if (!id && localOf.value) localOf.value = null
})

// The map's own width decides where the panel goes (panelLayout).
const frameWidth = ref(0)
const layout = computed(() => panelLayout(frameWidth.value))
const overviewOnNarrow = ref(false)
let frameObserver = null
watch(frame, (el) => {
  frameObserver?.disconnect()
  frameObserver = null
  if (!el) return
  frameWidth.value = el.getBoundingClientRect().width
  if (typeof ResizeObserver !== 'undefined') {
    frameObserver = new ResizeObserver(() => { frameWidth.value = el.getBoundingClientRect().width })
    frameObserver.observe(el)
  }
}, { flush: 'post' })
function setOverview(openState) {
  if (layout.value.autoOverview) settings.showPanel = openState
  else overviewOnNarrow.value = openState
}
const overviewShown = computed(() => layout.value.autoOverview ? settings.showPanel : overviewOnNarrow.value)
const overviewBelow = computed(() => !layout.value.docked && overviewShown.value && !showDetails.value && !selected.value && !activePath.value)
const belowId = `research-map-below-${Math.random().toString(36).slice(2, 9)}`

const showDetails = computed(() => Boolean(props.detailsId && slots.details))
const panelVisible = computed(() => showDetails.value || Boolean(activePath.value) || Boolean(selected.value) || overviewShown.value)

// The source open in the details panel is the one lit on the map.
watch(() => props.detailsId, (id) => {
  if (!id || lens.value !== 'sources') return
  const node = nodeById.value[id] || (graph.value?.nodes || []).find(n => n.document_id === id)
  if (node) selectedId.value = node.id
})

const selectedLinks = computed(() => selected.value && lens.value === 'sources'
  ? connections(selected.value.id, shown.value)
  : { cites: [], citedBy: [], linksTo: [], linkedFrom: [], replacedBy: [], replaces: [] })
const linkGroups = computed(() => {
  const node = selected.value
  if (!node || lens.value !== 'sources') return []
  const l = selectedLinks.value
  const document = node.form === 'document' || node.link_target
  const groups = []
  if (l.replacedBy.length) {
    groups.push({ key: 'replacedBy', title: 'Replaced by', items: l.replacedBy, says: false, empty: '' })
  }
  if (l.replaces.length) {
    groups.push({ key: 'replaces', title: 'Replaces', items: l.replaces, says: false, empty: '' })
  }
  if (node.type === 'paper' && (document || l.linksTo.length)) {
    groups.push({ key: 'linksTo', title: 'Links to', items: l.linksTo, says: true, empty: 'It links to nothing drawn here.' })
  }
  if (document || l.linkedFrom.length) {
    groups.push({ key: 'linkedFrom', title: 'Linked from', items: l.linkedFrom, says: true, empty: 'Nothing drawn here links to it.' })
  }
  if (node.type === 'paper' && (!document || l.cites.length)) {
    groups.push({ key: 'cites', title: 'Cites', items: l.cites,
      empty: settings.showCited ? 'None of its references are drawn here.' : 'Turn on cited works in Filters to see its references.' })
  }
  if (!node.link_target && (!document || l.citedBy.length)) {
    groups.push({ key: 'citedBy', title: 'Cited by', items: l.citedBy, empty: 'Nothing drawn here cites it.' })
  }
  return groups.map(g => ({ ...g, limit: expanded[g.key] ? Infinity : 8 }))
})

function nodeTitle(node) {
  if (!node) return ''
  return node.title || node.label || node.filename || ''
}
function kindLabel(node) {
  if (node.type === 'concepts') return `Concept · in ${plural(node.source_count || 0, 'source', 'sources')}`
  if (node.type === 'people') return `Person · in ${plural(node.source_count || 0, 'source', 'sources')}`
  if (node.type === 'paper') {
    if (node.kind === 'book') return 'Book in your collection'
    return node.form === 'document' ? 'Note or page in your collection' : 'Source in your collection'
  }
  if (node.missing_file) return 'Linked file not in your collection'
  if (node.named_only) return 'Named in front matter · no source here has this title'
  if (node.in_collection) return node.link_target ? 'In your collection, not on this map' : 'In your collection, outside the selection'
  return isAsCited(node) ? 'Cited work you don\'t have · title as printed in the reference' : 'Cited work you don\'t have'
}
function metaLine(node) {
  if (node.type === 'concepts' || node.type === 'people') {
    return node.is_broker ? 'Bridges separate topic clusters' : ''
  }
  return [authorsShort(node.authors), node.year, node.venue].filter(Boolean).join(' · ')
}

function selectSources(ids) {
  const unique = [...new Set((ids || []).filter(Boolean))]
  if (!unique.length) return
  selectionStore.set(unique, props.collectionId)
  ui.notify(`Selected ${plural(unique.length, 'source', 'sources')} for Ask, Find and reports.`, 'success')
}

// ── colours, read from the active theme ─────────────────────────────────

const colors = reactive({
  content: '#888', primary: '#55f', secondary: '#c4c', info: '#3ad', base: '#fff', warning: '#fb0', success: '#2b6',
  accent: '#1bb', error: '#e43', neutral: '#445',
})
const COMMUNITY_COLORS = ['primary', 'secondary', 'accent', 'info', 'success', 'warning', 'error', 'neutral']

function readColors() {
  const style = getComputedStyle(frame.value || document.documentElement)
  for (const [key, cssVar] of Object.entries({
    content: '--color-base-content', primary: '--color-primary', secondary: '--color-secondary',
    info: '--color-info', base: '--color-base-100', warning: '--color-warning', success: '--color-success',
    accent: '--color-accent', error: '--color-error', neutral: '--color-neutral',
  })) {
    const value = style.getPropertyValue(cssVar).trim()
    if (value) colors[key] = value
  }
}

function withAlpha(color, alpha) {
  const c = String(color).trim()
  if (/^(oklch|oklab|lab|lch|rgb|hsl|hwb)\(/.test(c) && !c.includes('/')) return c.replace(/\)$/, ` / ${alpha})`)
  if (/^#[0-9a-f]{6}$/i.test(c)) {
    const n = parseInt(c.slice(1), 16)
    return `rgba(${n >> 16}, ${(n >> 8) & 255}, ${n & 255}, ${alpha})`
  }
  return c
}

function fillFor(node) {
  const group = groupOf(node, effectiveColorBy.value, verdicts.value, activeCommunityOf.value, propertyColors.value)
  if (group === 'missing-file') return colors.warning
  if (group === 'community-other') return withAlpha(colors.content, 0.25)
  if (group.startsWith('community-')) return colors[COMMUNITY_COLORS[Number(group.slice(10))]]
  if (group === 'relevant') return colors.success
  if (group === 'partial') return colors.info
  if (group === 'not_established') return colors.warning
  if (group === 'not_relevant') return withAlpha(colors.content, 0.25)
  if (group === 'unscreened') return withAlpha(colors.content, 0.5)
  if (group === 'year') return withAlpha(colors.primary, yearStrength(node.year, years.value))
  if (group === 'book') return colors.secondary
  if (group === 'outside') return colors.info
  if (group === 'cited') return withAlpha(colors.content, 0.35)
  return withAlpha(colors.content, 0.72)
}

// ── the force graph ─────────────────────────────────────────────────────

const LABEL_PX = 11
const LABEL_LINE = 13.5
const LABEL_WIDTH = { normal: 150, anchor: 230 }
const FONT_STACK = '"Inter Variable", Inter, system-ui, sans-serif'

let fg = null
let resizeObserver = null
let themeObserver = null
let fitPending = true
let lastClick = { id: null, at: 0 }
const nodeCache = new Map()
const labelCache = new Map()

const pinnedCount = computed(() => pinnedIds.size)
function unpinAll() {
  for (const id of pinnedIds) {
    const n = nodeCache.get(id)
    if (n) { n.fx = undefined; n.fy = undefined }
  }
  pinnedIds.clear()
  fg?.d3ReheatSimulation()
}

function labelFont(node, anchor) {
  return `${isAsCited(node) ? 'italic ' : ''}${anchor ? 600 : 400} ${LABEL_PX}px ${FONT_STACK}`
}

function measureLabel(ctx, node, anchor) {
  const text = anchor ? nodeTitle(node) : shortLabel(node, 90)
  const key = `${anchor ? 'a' : 'n'}|${node.id}|${text}`
  let hit = labelCache.get(key)
  if (!hit) {
    ctx.font = labelFont(node, anchor)
    const measure = s => ctx.measureText(s).width
    const lines = wrapLabel(text, anchor ? LABEL_WIDTH.anchor : LABEL_WIDTH.normal, measure, anchor ? 3 : 2)
    hit = { lines, w: Math.ceil(Math.max(0, ...lines.map(measure))), h: lines.length * LABEL_LINE }
    if (labelCache.size > 4000) labelCache.clear()
    labelCache.set(key, hit)
  }
  return hit
}

function isDimmed(node) {
  const searching = Boolean(settings.search.trim())
  if (activePath.value) return !activePath.value.nodeSet.has(node.id)
  if (highlightFind.value && findMatchIds.value.size > 0 && !findMatchIds.value.has(node.id)) return true
  if (highlightChanges.value && recentChangeIds.value.size > 0 && !recentChangeIds.value.has(node.id)) return true
  if (groupFilterIds.value && !groupFilterIds.value.has(node.id)) return true
  return (focus.value && !focus.value.has(node.id)) || (searching && !matchIds.value.has(node.id))
}

function drawNode(node, ctx, scale) {
  const r = radiusOf(node)
  const searching = Boolean(settings.search.trim())
  const isMatch = matchIds.value.has(node.id)
  const isFindHit = highlightFind.value && findMatchIds.value.has(node.id)
  const onPath = Boolean(activePath.value?.nodeSet.has(node.id))
  ctx.globalAlpha = isDimmed(node) ? 0.14 : 1

  ctx.beginPath()
  ctx.arc(node.x, node.y, r, 0, 2 * Math.PI)
  if (node.type === 'external' && !node.in_collection && !node.missing_file && effectiveColorBy.value !== 'community') {
    ctx.fillStyle = colors.base
    ctx.fill()
    ctx.lineWidth = 1.1 / scale + 0.4
    ctx.strokeStyle = withAlpha(colors.content, 0.55)
    ctx.stroke()
  } else {
    ctx.fillStyle = node.id === hoveredId.value || node.id === selectedId.value || onPath ? colors.primary : fillFor(node)
    ctx.fill()
  }
  if (node.id === selectedId.value || node.id === pickingPathFrom.value || onPath || isFindHit || (searching && isMatch)) {
    ctx.beginPath()
    ctx.arc(node.x, node.y, r + 2.2 / scale + 0.6, 0, 2 * Math.PI)
    ctx.lineWidth = 1.6 / scale
    ctx.strokeStyle = (searching && isMatch && !onPath && !isFindHit && node.id !== selectedId.value) ? colors.warning : colors.primary
    ctx.stroke()
  }
  ctx.globalAlpha = 1
}

function drawLabels(ctx, scale) {
  if (!fg) return
  const anchorId = hoveredId.value || selectedId.value
  const fade = labelAlpha(scale, settings.textFade)
  const rankCtx = { anchorId, focusIds: focus.value, matchIds: highlightFind.value ? findMatchIds.value : matchIds.value, degree: shown.value.degree }
  const items = []
  for (const node of fg.graphData().nodes) {
    if (!Number.isFinite(node.x) || isDimmed(node)) continue
    const emphasised = Boolean(focus.value?.has(node.id))
      || matchIds.value.has(node.id)
      || (highlightFind.value && findMatchIds.value.has(node.id))
      || (highlightChanges.value && recentChangeIds.value.has(node.id))
      || Boolean(activePath.value?.nodeSet.has(node.id))
      || Boolean(groupFilterIds.value?.has(node.id))
    const alpha = emphasised ? 1 : fade
    if (alpha <= 0.02) continue
    const anchor = node.id === anchorId || Boolean(activePath.value?.nodeSet.has(node.id))
    const at = fg.graph2ScreenCoords(node.x, node.y)
    const r = radiusOf(node) * scale
    const m = measureLabel(ctx, node, anchor)
    items.push({ id: node.id, node, x: at.x, y: at.y + r + 3, w: m.w, h: m.h, lines: m.lines, alpha, anchor,
      force: node.id === anchorId, rank: labelRank(node, rankCtx) })
  }
  items.sort((a, b) => a.rank - b.rank)
  const placed = placeLabels(items, { left: 0, top: 0, right: fg.width(), bottom: fg.height() })

  const dpr = window.devicePixelRatio || 1
  ctx.save()
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0)
  ctx.textAlign = 'center'
  ctx.textBaseline = 'top'
  ctx.lineJoin = 'round'
  for (const p of placed) {
    ctx.globalAlpha = p.alpha * (p.anchor || !focus.value || focus.value.has(p.id) ? 1 : 0.6)
    ctx.font = labelFont(p.node, p.anchor)
    const cx = p.rect.left + p.w / 2
    p.lines.forEach((line, i) => {
      const y = p.rect.top + i * LABEL_LINE
      ctx.lineWidth = 3
      ctx.strokeStyle = withAlpha(colors.base, 0.9)
      ctx.strokeText(line, cx, y)
      ctx.fillStyle = colors.content
      ctx.fillText(line, cx, y)
    })
  }
  ctx.restore()
}

function paintPointerArea(node, color, ctx) {
  const r = radiusOf(node)
  ctx.fillStyle = color
  ctx.beginPath()
  ctx.arc(node.x, node.y, r + 3, 0, 2 * Math.PI)
  ctx.fill()
}

function edgeOnPath(link) {
  if (!activePath.value) return false
  const s = link.source?.id ?? link.source
  const t = link.target?.id ?? link.target
  return activePath.value.edgeKeys.has(`${s}->${t}`)
}
function linkLit(link) {
  if (activePath.value) return edgeOnPath(link)
  const anchor = hoveredId.value || selectedId.value
  const s = link.source?.id ?? link.source
  const t = link.target?.id ?? link.target
  return Boolean(anchor) && (s === anchor || t === anchor)
}
function linkColor(link) {
  if (link.kind === 'supersede') {
    if (linkLit(link)) return withAlpha(colors.warning, 0.98)
    const faded = Boolean(activePath.value || hoveredId.value || selectedId.value || groupFilterIds.value
      || (highlightFind.value && findMatchIds.value.size > 0)
      || (highlightChanges.value && recentChangeIds.value.size > 0))
    return withAlpha(colors.warning, faded ? 0.16 : 0.85)
  }
  if (linkLit(link)) return withAlpha(colors.primary, 0.92)
  const faded = Boolean(activePath.value || hoveredId.value || selectedId.value || groupFilterIds.value
    || (highlightFind.value && findMatchIds.value.size > 0)
    || (highlightChanges.value && recentChangeIds.value.size > 0))
  return withAlpha(colors.content, faded ? 0.06 : 0.24)
}
const linkWidth = (link) => {
  const weightBoost = link.weight > 1 ? Math.min(2.2, 1 + Math.log2(link.weight) * 0.45) : 1
  const kindBoost = link.kind === 'supersede' ? 1.5 : 1
  return settings.linkThickness * weightBoost * kindBoost * (linkLit(link) ? 1.9 : 0.9)
}
const linkArrowLength = (link) => {
  if (lens.value !== 'sources') return 0
  if (link.kind === 'supersede') return 4.2 * settings.linkThickness + 1.5
  return settings.arrows ? 3.5 * settings.linkThickness + 1 : 0
}
const linkParticles = (link) => (edgeOnPath(link) ? 3 : 0)

function applyForces() {
  if (!fg) return
  fg.d3Force('center', null)
  fg.d3Force('x', forceX(0).strength(settings.centerForce))
  fg.d3Force('y', forceY(0).strength(settings.centerForce))
  fg.d3Force('charge').strength(-settings.repelForce).distanceMax(600)
  fg.d3Force('link').distance(settings.linkDistance).strength(settings.linkForce)
  fg.d3Force('collide', forceCollide(node => radiusOf(node) + 2))
  fg.d3ReheatSimulation()
}

function redraw() {
  if (!fg) return
  fg.nodeCanvasObject(drawNode)
  fg.linkColor(linkColor).linkWidth(linkWidth)
    .linkDirectionalArrowLength(linkArrowLength)
    .linkDirectionalArrowColor(linkColor)
    .linkDirectionalParticles(linkParticles)
    .linkDirectionalParticleWidth(3.2)
    .linkDirectionalParticleSpeed(0.008)
    .linkDirectionalParticleColor(() => colors.primary)
}

function setData() {
  if (!fg) return
  const nodes = shown.value.nodes.map(n => {
    const prev = nodeCache.get(n.id)
    const node = prev ? Object.assign(prev, n) : { ...n }
    nodeCache.set(n.id, node)
    return node
  })
  const links = shown.value.edges.map(e => ({
    source: e.source, target: e.target, external: e.external, reason: e.reason,
    kind: e.kind || 'citation', says: e.says || '', weight: e.weight || 1,
  }))
  fg.graphData({ nodes, links })
}

function openNode(node) {
  if (node.type === 'paper' || node.in_collection) emit('open', node.document_id || node.id)
}

function onNodeClick(node) {
  // If we're waiting for a second node to trace a shortest path, resolve it now.
  if (pickingPathFrom.value) {
    if (node.id === pickingPathFrom.value) {
      pickingPathFrom.value = ''
      pathTargetQuery.value = ''
      return
    }
    resolvePathTo(node.id)
    return
  }

  const now = Date.now()
  const double = lastClick.id === node.id && now - lastClick.at < 350
  lastClick = { id: node.id, at: now }
  selectedId.value = node.id
  if (layout.value.sheet && fg) fg.centerAt(node.x, node.y + sheetShift(fg.zoom()), 300)
  if (double || (props.detailsId && lens.value === 'sources')) {
    if (node.type === 'paper' || node.in_collection) openNode(node)
    else if (props.detailsId) emit('close-details')
  }
}

function init() {
  if (fg || !host.value) return
  readColors()
  fg = ForceGraph()(host.value)
    .backgroundColor('rgba(0,0,0,0)')
    .nodeId('id')
    .nodeLabel(() => '')
    .nodeCanvasObjectMode(() => 'replace')
    .nodeCanvasObject(drawNode)
    .nodePointerAreaPaint(paintPointerArea)
    .onRenderFramePost(drawLabels)
    .linkColor(linkColor)
    .linkWidth(linkWidth)
    .linkLineDash(link => (link.external ? [2, 2] : null))
    .linkDirectionalArrowRelPos(1)
    .linkDirectionalArrowLength(linkArrowLength)
    .linkDirectionalArrowColor(linkColor)
    .linkDirectionalParticles(linkParticles)
    .linkDirectionalParticleWidth(3.2)
    .linkDirectionalParticleSpeed(0.008)
    .linkDirectionalParticleColor(() => colors.primary)
    .d3VelocityDecay(0.32)
    .cooldownTime(4000)
    .minZoom(0.1)
    .maxZoom(8)
    .onNodeDragEnd(node => {
      node.fx = node.x
      node.fy = node.y
      pinnedIds.add(node.id)
    })
    .onNodeHover(node => {
      hoveredId.value = node?.id ?? null
      host.value.style.cursor = node ? 'pointer' : ''
    })
    .onNodeClick(onNodeClick)
    .onBackgroundClick(() => {
      if (pickingPathFrom.value) { pickingPathFrom.value = ''; return }
      selectedId.value = null
      settingsOpen.value = false
    })
    .onEngineStop(() => {
      if (fitPending) { fitPending = false; fit() }
    })
  const size = () => {
    const rect = host.value?.getBoundingClientRect()
    if (rect && fg) fg.width(rect.width).height(rect.height)
  }
  resizeObserver = new ResizeObserver(size)
  resizeObserver.observe(host.value)
  size()
  themeObserver = new MutationObserver(() => { readColors(); labelCache.clear(); redraw() })
  themeObserver.observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme', 'class'] })
  applyForces()
  setData()
}

watch(host, (el) => { if (el) nextTick(init) })
watch(shown, () => { setData(); if (fg) { fitPending = !timelineOpen.value; fg.d3ReheatSimulation() } })
watch(() => [settings.centerForce, settings.repelForce, settings.linkForce, settings.linkDistance, settings.nodeSize, settings.sizeBy], applyForces)
watch(networks, () => {
  if (settings.sizeBy !== 'citations') applyForces()
  redraw()
})
watch(() => [hoveredId.value, selectedId.value, settings.search, settings.colorBy, settings.arrows,
  settings.textFade, settings.nodeSize, settings.sizeBy, settings.linkThickness, matchCursor.value,
  highlightFind.value, highlightChanges.value, activeGroupFilter.value, activePath.value, pickingPathFrom.value, lens.value], redraw)
watch(settings, () => saveSettings(settings), { deep: true })
watch(localOf, () => nextTick(() => fit()))

// Escape steps back: path mode, settings, then selection. Not while a dialog is open.
function onKey(event) {
  if (event.key !== 'Escape' || document.querySelector('dialog[open]')) return
  if (pickingPathFrom.value || activePath.value) clearPath()
  else if (settingsOpen.value) settingsOpen.value = false
  else if (selectedId.value && !props.detailsId) selectedId.value = null
}
const onThemeChanged = () => { readColors(); labelCache.clear(); redraw() }
onMounted(() => {
  window.addEventListener('keydown', onKey)
  window.addEventListener('theme-changed', onThemeChanged)
})

onBeforeUnmount(() => {
  stopTimelinePlay()
  window.removeEventListener('keydown', onKey)
  window.removeEventListener('theme-changed', onThemeChanged)
  resizeObserver?.disconnect()
  frameObserver?.disconnect()
  themeObserver?.disconnect()
  if (fg) { fg.pauseAnimation(); fg._destructor?.() }
  fg = null
})

// ── controls & instant exports ──────────────────────────────────────────

function fit() { fg?.zoomToFit(400, 60) }
function zoomBy(factor) { if (fg) fg.zoom(fg.zoom() * factor, 250) }

function focusNode(id, { keepPath = false } = {}) {
  if (!keepPath) activePath.value = null
  selectedId.value = id
  const node = nodeCache.get(id)
  if (!node || !fg || !Number.isFinite(node.x)) return
  const zoom = Math.max(fg.zoom(), 1.8)
  fg.centerAt(node.x, node.y + sheetShift(zoom), 400)
  if (fg.zoom() < 1.6) fg.zoom(zoom, 400)
}

function sheetShift(zoom) {
  if (!layout.value.sheet || !host.value) return 0
  return (host.value.clientHeight * 0.28) / zoom
}

function nextMatch(step = 1) {
  const list = matchList.value
  if (!list.length) return
  matchCursor.value = (matchCursor.value + step + list.length) % list.length
  focusNode(list[matchCursor.value].id)
}

function restoreDefaults() {
  Object.assign(settings, { ...DEFAULT_SETTINGS })
  activeGroupFilter.value = null
  highlightFind.value = false
  highlightChanges.value = false
  clearPath()
  closeTimeline()
  unpinAll()
}

function triggerBlobDownload(blob, filename) {
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = filename
  document.body.appendChild(a)
  a.click()
  document.body.removeChild(a)
  URL.revokeObjectURL(url)
}

function downloadMapPng() {
  const canvas = host.value?.querySelector('canvas')
  if (!canvas) return
  const copy = document.createElement('canvas')
  copy.width = canvas.width
  copy.height = canvas.height
  const ctx = copy.getContext('2d')
  ctx.fillStyle = colors.base || '#ffffff'
  ctx.fillRect(0, 0, copy.width, copy.height)
  ctx.drawImage(canvas, 0, 0)
  copy.toBlob((blob) => {
    if (blob) triggerBlobDownload(blob, `clio-${lens.value}-map.png`)
  }, 'image/png')
}

function downloadMapFormat(fmt) {
  const meta = { collection_id: props.collectionId, lens: lens.value }
  if (fmt === 'json') {
    const content = exportGraphJson(shown.value, meta)
    triggerBlobDownload(new Blob([content], { type: 'application/json' }), `clio-${lens.value}-map.json`)
  } else if (fmt === 'graphml') {
    const content = exportGraphMl(shown.value, { directed: lens.value === 'sources' })
    triggerBlobDownload(new Blob([content], { type: 'application/graphml+xml' }), `clio-${lens.value}-map.graphml`)
  } else if (fmt === 'mermaid') {
    const content = exportGraphMermaid(shown.value)
    triggerBlobDownload(new Blob([content], { type: 'text/plain;charset=utf-8' }), `clio-${lens.value}-map.mmd`)
  }
}

async function downloadExternal(node) {
  downloading.value = true
  try {
    const out = await researchApi.download(props.collectionId, { reference_ids: node.reference_ids })
    if (out.job) jobsStore.addUploadJob(out.job)
    ui.notify(out.queued?.length ? 'Downloading into this collection' : (out.skipped?.[0]?.reason || 'No open copy found'),
      out.queued?.length ? 'success' : 'info')
  } catch (err) {
    ui.toastError(err, 'Download failed')
  } finally {
    downloading.value = false
  }
}
</script>

<style scoped>
.research-graph {
  background-color: var(--color-base-100);
  background-image: radial-gradient(
    color-mix(in oklch, var(--color-base-content) 9%, transparent) 1px,
    transparent 1px
  );
  background-size: 22px 22px;
  box-shadow: inset 0 1px 0 color-mix(in oklch, var(--color-base-100) 75%, transparent);
}
.wrap-anywhere { overflow-wrap: anywhere; word-break: normal; }
.panel-heading { margin-bottom: 0.375rem; font-family: var(--font-serif); font-size: 0.9375rem; font-weight: 500; line-height: 1.3; color: var(--color-base-content); }
.caption { margin-bottom: 0.375rem; font-size: 0.75rem; line-height: 1.45; color: color-mix(in oklch, var(--color-base-content) 62%, transparent); }
.legend-row { display: flex; flex-wrap: wrap; gap: 0.25rem 0.5rem; margin-top: 0.375rem; font-size: 0.75rem; color: color-mix(in oklch, var(--color-base-content) 75%, transparent); }
.legend-row li { display: inline-flex; }
.legend-btn {
  display: inline-flex; align-items: center; gap: 0.375rem;
  border-radius: 9999px; padding: 0.15rem 0.45rem;
  border: 1px solid transparent;
  transition: background-color 120ms ease, border-color 120ms ease;
  cursor: pointer;
}
.legend-btn:hover, .legend-btn:focus-visible { background: color-mix(in oklch, var(--color-base-content) 7%, transparent); }
.legend-btn.is-active {
  border-color: color-mix(in oklch, var(--color-primary) 65%, transparent);
  background: color-mix(in oklch, var(--color-primary) 12%, transparent);
  color: var(--color-base-content);
  font-weight: 500;
}
.node-row { display: flex; width: 100%; min-width: 0; align-items: flex-start; gap: 0.5rem; border-radius: 0.375rem; padding: 0.25rem 0.375rem; margin-inline: -0.375rem; text-align: left; font-size: 0.8125rem; line-height: 1.35; }
.node-row:hover, .node-row:focus-visible { background: color-mix(in oklch, var(--color-base-content) 7%, transparent); }
.count-pill { flex-shrink: 0; min-width: 1.5rem; margin-top: 0.05rem; border-radius: 9999px; padding: 0 0.35rem; text-align: center; font-size: 0.75rem; font-variant-numeric: tabular-nums; background: color-mix(in oklch, var(--color-base-content) 10%, transparent); color: color-mix(in oklch, var(--color-base-content) 75%, transparent); }
.setting-row { display: flex; align-items: center; justify-content: space-between; gap: 0.5rem; cursor: pointer; color: color-mix(in oklch, var(--color-base-content) 80%, transparent); }
.setting-slider { display: flex; flex-direction: column; gap: 0.3rem; color: color-mix(in oklch, var(--color-base-content) 70%, transparent); }
.legend-dot { width: 0.6rem; height: 0.6rem; border-radius: 9999px; flex-shrink: 0; }
.legend-article, .legend-node { background: color-mix(in oklch, var(--color-base-content) 72%, transparent); }
.legend-book { background: var(--color-secondary); }
.legend-outside { background: var(--color-info); }
.legend-cited { border: 1.5px solid color-mix(in oklch, var(--color-base-content) 55%, transparent); }
.legend-missing-file { background: var(--color-warning); }
.legend-year { background: var(--color-primary); }
.legend-relevant { background: var(--color-success); }
.legend-partial { background: var(--color-info); }
.legend-not_established { background: var(--color-warning); }
.legend-not_relevant { background: color-mix(in oklch, var(--color-base-content) 25%, transparent); }
.legend-unscreened { background: color-mix(in oklch, var(--color-base-content) 50%, transparent); }
.legend-community-0 { background: var(--color-primary); }
.legend-community-1 { background: var(--color-secondary); }
.legend-community-2 { background: var(--color-accent); }
.legend-community-3 { background: var(--color-info); }
.legend-community-4 { background: var(--color-success); }
.legend-community-5 { background: var(--color-warning); }
.legend-community-6 { background: var(--color-error); }
.legend-community-7 { background: var(--color-neutral); }
.legend-community-other { background: color-mix(in oklch, var(--color-base-content) 25%, transparent); }
.legend-years { background: linear-gradient(to right, color-mix(in oklch, var(--color-primary) 30%, transparent), var(--color-primary)); }
</style>
