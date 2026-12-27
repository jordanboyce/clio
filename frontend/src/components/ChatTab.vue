<template>
  <div class="flex flex-col h-full min-h-0" @dragover="onFilesOver" @drop="onFilesDropped">
      <h1 class="sr-only" tabindex="-1" data-main-focus>Ask</h1>

      <!-- Header row -->
      <div class="flex items-center justify-between flex-shrink-0 py-1.5 mb-1 border-b border-base-300/60 print-title-row">
        <div class="flex items-center gap-1.5 min-w-0">
          <MessageSquare :size="14" class="text-base-content/40 flex-shrink-0" aria-hidden="true" />
          <form v-if="renaming" class="min-w-0" @submit.prevent="commitRename">
            <label for="chat-title-input" class="sr-only">Chat title</label>
            <input
              id="chat-title-input"
              ref="renameInputRef"
              v-model="renameDraft"
              class="input input-xs input-bordered w-64 max-w-full"
              maxlength="80"
              @keydown.esc.prevent="renaming = false"
              @blur="commitRename"
            />
          </form>
          <button
            v-else
            type="button"
            class="text-sm font-medium truncate text-base-content/80 hover:text-base-content text-left min-w-0"
            :class="{ 'cursor-default': messages.length === 0 }"
            :title="messages.length > 0 ? 'Rename this chat' : undefined"
            :aria-label="messages.length > 0 ? `Rename chat: ${activeSessionTitle}` : activeSessionTitle"
            @click="messages.length > 0 && startRename()"
          >{{ activeSessionTitle }}</button>
          <span v-if="messages.length > 0" class="text-xs text-base-content/40 ml-1 flex-shrink-0">
            · {{ messages.length }}
          </span>
        </div>

        <div class="flex items-center gap-0.5">

          <button
            v-if="hasAnswerTurns"
            type="button"
            class="btn btn-xs btn-ghost btn-square text-base-content/50 hover:text-base-content"
            :disabled="promotingReport"
            title="Save this chat as a cited report"
            aria-label="Save this chat as a cited report"
            data-testid="promote-to-report"
            @click="promoteThreadToReport"
          >
            <span v-if="promotingReport" class="loading loading-spinner loading-xs" aria-hidden="true"></span>
            <FileText v-else :size="13" aria-hidden="true" />
          </button>

          <button
            v-if="messages.length > 0"
            class="btn btn-xs btn-ghost btn-square text-base-content/50 hover:text-base-content"
            title="Export this chat as Markdown"
            aria-label="Export this chat as Markdown"
            @click="exportChat"
          >
            <Download :size="13" aria-hidden="true" />
          </button>

          <!-- Session switcher -->
          <div class="dropdown dropdown-end">
            <label
              tabindex="0"
              class="btn btn-xs btn-ghost btn-square text-base-content/50 hover:text-base-content"
              title="Switch chat"
              :aria-label="`Switch chat. Current: ${activeSessionTitle}`"
              aria-haspopup="menu"
            >
              <History :size="13" aria-hidden="true" />
            </label>
            <ul tabindex="0" class="dropdown-content z-[60] menu p-2 shadow-lg bg-base-100 border border-base-300 rounded-box w-72 max-h-96 overflow-y-auto">
              <li class="menu-title">
                <span class="text-xs">Chats ({{ sessions.length }})</span>
              </li>
              <li v-if="sessions.length > 4" class="px-1 pb-1">
                <label class="sr-only" for="chat-session-filter">Find a chat</label>
                <input
                  id="chat-session-filter"
                  v-model="sessionFilter"
                  type="search"
                  class="input input-xs input-bordered w-full"
                  placeholder="Find a chat…"
                  @click.stop
                  @keydown.stop
                />
              </li>
              <li v-if="sessionFilter && filteredSessions.length === 0" class="disabled">
                <span class="text-xs text-base-content/50">No chats match</span>
              </li>
              <li v-for="session in filteredSessions" :key="session.id">
                <div
                  class="flex items-start gap-2 group"
                  :class="{ 'bg-primary/10': session.id === activeSessionId }"
                >
                  <button class="flex-1 text-left" @click="switchSession(session.id)">
                    <div class="text-sm font-medium truncate">{{ session.title || 'New chat' }}</div>
                    <div class="text-xs text-base-content/50">
                      {{ session.messages.length }} message{{ session.messages.length !== 1 ? 's' : '' }}
                      · {{ formatRelativeTime(session.updatedAt) }}
                    </div>
                  </button>
                  <button
                    class="btn btn-xs btn-ghost btn-circle hover-reveal"
                    title="Delete chat"
                    :aria-label="`Delete chat: ${session.title || 'New chat'}`"
                    @click.stop="deleteSession(session.id)"
                  >
                    <Trash2 :size="12" />
                  </button>
                </div>
              </li>
            </ul>
          </div>

          <button
            class="btn btn-xs btn-ghost btn-square text-base-content/50 hover:text-base-content"
            @click="startNewChat"
            title="New chat"
            aria-label="New chat"
          >
            <Plus :size="13" />
          </button>

          <button
            v-if="messages.length > 0"
            class="btn btn-xs btn-ghost btn-square text-base-content/50 hover:text-error"
            @click="clearChat"
            title="Clear this chat"
            aria-label="Clear this chat"
          >
            <Trash2 :size="13" />
          </button>
        </div>
      </div>

      <!-- Source scope: what this conversation is allowed to read. -->
      <div
        class="flex items-center gap-2 flex-shrink-0 mb-1 px-1 py-1 text-xs text-base-content/60"
        role="status"
        aria-live="polite"
      >
        <ListTree :size="13" class="text-base-content/40 flex-shrink-0" aria-hidden="true" />
        <span class="flex-1 min-w-0">
          <template v-if="scope === 'all'">
            All accessible collections<span v-if="selectionActive"> · Your source selection does not apply.</span>
          </template>
          <template v-else-if="selectionActive">
            Asking about <span class="font-semibold tabular-nums">{{ selectionStore.count }}</span>
            <span v-if="documentCount"> of {{ documentCount.toLocaleString() }}</span>
            selected {{ selectionStore.count === 1 ? 'source' : 'sources' }}
            <span class="text-base-content/50">· answers stay inside the selection</span>
          </template>
          <template v-else>{{ collectionStore.currentCollection?.name || 'Current collection' }}<template v-if="statsStore.loaded"> · All {{ documentCount.toLocaleString() }} {{ documentCount === 1 ? 'source' : 'sources' }}</template></template>
          <template v-if="focusSummaryText">
            <span class="text-base-content/40"> · </span>
            <span class="text-primary font-medium" data-testid="active-focus-summary">{{ focusSummaryText }}</span>
          </template>
          <span
            v-if="collectionGuide && scope === 'current'"
            class="ml-1.5 inline-flex items-center gap-1 rounded-full border border-base-300 bg-base-200/70 px-1.5 py-0.5 text-[10px] font-medium text-base-content/70 align-middle"
            :title="`Collection guide active: ${collectionGuide}`"
            data-testid="space-guide-badge"
          >
            <ScrollText :size="10" aria-hidden="true" />
            <span>Space guide</span>
          </span>
        </span>
        <button v-if="hasFocusFilter" type="button" class="btn btn-ghost btn-xs" @click="clearFocusFilters" title="Reset focus filters">Reset focus</button>
        <button v-if="scope === 'all' && selectionActive" class="btn btn-ghost btn-xs h-auto py-2" @click="scope = 'current'">Use selection</button>
        <button v-if="!sourcesOpen" class="btn btn-ghost btn-xs" @click="$emit('show-sources')" title="Change the selection in the Sources panel">Sources</button>
        <button v-if="selectionActive" class="btn btn-ghost btn-xs" @click="selectionStore.clear()" title="Use every source again" aria-label="Clear source selection">Clear</button>
      </div>

      <!-- No model: said once, by the header's Connect a model and the empty
           state below; a banner here repeated both. -->

      <!-- Chat Settings Drawer -->
      <AISettingsDrawer
        v-model:open="settingsDrawerOpen"
        title="Chat settings"
        :provider-id="selectedProvider"
        v-model:top-k="topK"
        v-model:search-mode="searchMode"
        v-model:rerank="rerank"
        v-model:cache-threshold="cacheThreshold"
        top-k-label="Passages per answer"
        :top-k-max="20"
        @switch-tab="$emit('switch-tab', $event)"
      >
        <template #advanced>
          <!-- Scope -->
          <div class="space-y-2">
            <span class="text-xs font-semibold text-base-content/60 uppercase tracking-wider">Scope</span>
            <div class="flex items-center gap-1 rounded-lg border border-base-300 p-1 bg-base-200/60">
              <button
                class="btn btn-xs gap-1 flex-1 transition-all"
                :class="scope === 'current' ? 'btn-primary' : 'btn-ghost'"
                @click="scope = 'current'"
              >
                <Layers :size="12" />
                Current
              </button>
              <button
                class="btn btn-xs gap-1 flex-1 transition-all"
                :class="scope === 'all' ? 'btn-secondary' : 'btn-ghost'"
                @click="scope = 'all'"
              >
                <Database :size="12" />
                All
              </button>
            </div>
          </div>
        </template>
      </AISettingsDrawer>

      <!-- No data notice / mid-ingest status -->
      <div v-if="statsStore.failed && !statsStore.loaded" class="notice flex-shrink-0" role="status" data-testid="counts-failed">
        <span>This collection's sources could not be counted just now. You can still ask.</span>
        <button type="button" class="link ml-1" @click="statsStore.fetchStats()">Try again</button>
      </div>
      <div v-if="documentCount === 0 && indexingActive" class="notice flex-shrink-0" role="status">
        <span class="loading loading-spinner loading-xs" aria-hidden="true"></span>
        <span>Indexing in progress — Ask becomes available as sources land.</span>
      </div>
      <div v-else-if="indexingActive" class="notice flex-shrink-0" role="status">
        <span class="loading loading-spinner loading-xs" aria-hidden="true"></span>
        <span>{{ documentCount.toLocaleString() }} {{ documentCount === 1 ? 'source' : 'sources' }} indexed so far — indexing continues in the background.</span>
      </div>

      <!-- Error -->
      <div v-if="error" class="notice notice-error flex-shrink-0 items-start" role="alert">
        <CircleAlert :size="15" class="text-error mt-0.5" aria-hidden="true" />
        <div class="min-w-0 flex-1">
          <p>{{ error }}</p>
          <details v-if="errorDetail" class="mt-1 text-xs text-base-content/70">
            <summary class="cursor-pointer hover:text-base-content">Provider details</summary>
            <pre class="mt-1 max-h-28 overflow-auto whitespace-pre-wrap break-words font-sans">{{ errorDetail }}</pre>
          </details>
        </div>
        <button v-if="chatStore.ask.retry && !loading" type="button" class="btn btn-xs btn-outline gap-1"
          data-testid="chat-retry" @click="retryLast">
          <RefreshCw :size="11" aria-hidden="true" /> Retry
        </button>
        <button class="side-icon-btn side-icon-btn-sm text-base-content/60" @click="dismissError" aria-label="Dismiss error"><X :size="13" aria-hidden="true" /></button>
      </div>

      <!-- Saved report confirmation bar with one-click jump to Reports -->
      <div
        v-if="lastSavedReport"
        class="notice flex-shrink-0 items-center justify-between gap-2 text-xs no-print"
        role="status"
        data-testid="saved-report-banner"
      >
        <div class="flex items-center gap-2 min-w-0">
          <Check :size="14" class="text-success flex-shrink-0" aria-hidden="true" />
          <span class="truncate">Saved “{{ lastSavedReport.title }}” in Reports.</span>
        </div>
        <div class="flex items-center gap-1 flex-shrink-0">
          <button
            type="button"
            class="btn btn-xs btn-primary"
            data-testid="open-saved-report"
            @click="openSavedReport"
          >Open in Reports</button>
          <button
            type="button"
            class="btn btn-xs btn-ghost btn-square"
            aria-label="Dismiss saved report notice"
            @click="lastSavedReport = null"
          ><X :size="12" aria-hidden="true" /></button>
        </div>
      </div>

      <!-- Reading room + optional side-by-side Source Reader -->
      <div class="flex-1 min-h-0 flex gap-3">
      <div class="flex-1 min-w-0 flex flex-col h-full min-h-0">

      <!-- Message list -->
      <div ref="messagesContainer" class="flex-1 overflow-y-auto space-y-4 min-h-0 pr-1">

        <!-- Empty state -->
        <div v-if="messages.length === 0" class="flex flex-col items-center justify-center min-h-full py-8 px-4">
          <!-- out-in: the two states swap rather than drawing over each other. -->
          <Transition name="rise" mode="out-in" appear>
            <div v-if="hasAnyProvider && documentCount > 0" class="w-full max-w-xl">
              <div class="flex items-center gap-3 mb-2">
                <span class="clio-medallion !w-10 !h-10 !rounded-xl shrink-0" aria-hidden="true">
                  <span class="brand-art brand-art-mark h-5 w-5"></span>
                </span>
                <div class="min-w-0">
                  <h3 class="clio-display text-[25px] leading-tight font-medium text-base-content/95 truncate">
                    {{ collectionStore.currentCollection?.name || 'Your collection' }}
                  </h3>
                  <p class="mt-0.5 text-sm text-base-content/60">
                    <span class="font-mono text-xs tabular-nums">{{ documentCount.toLocaleString() }}</span> {{ documentCount === 1 ? 'source' : 'sources' }} ready · Ask a question and verify every citation.
                  </p>
                </div>
              </div>
              <div class="mt-6" aria-live="polite">
                <p v-if="isSampleCollection" class="side-label text-base-content/45 mb-1.5">Try a question</p>
                <p v-else-if="starters.length || startersLoading" class="side-label text-base-content/45 mb-1.5">From your sources</p>
                <template v-if="startersLoading && !starters.length && !isSampleCollection">
                  <div class="space-y-2">
                    <div v-for="n in 3" :key="n" class="skeleton h-9 w-full rounded-lg" aria-hidden="true"></div>
                  </div>
                  <span class="sr-only">Reading your sources for suggested questions</span>
                </template>
                <ul v-else class="divide-y divide-base-300/50">
                  <li v-for="suggestion in starterList" :key="suggestion">
                    <button
                      type="button"
                      class="group w-full text-left py-2.5 flex items-start gap-3 text-[15px] leading-snug text-base-content/80 hover:text-base-content disabled:opacity-50"
                      :disabled="loading"
                      @click="askQuestion(suggestion)"
                    >
                      <ArrowUp :size="14" class="mt-1 flex-shrink-0 rotate-45 text-base-content/30 group-hover:text-primary transition-colors" aria-hidden="true" />
                      <span>{{ suggestion }}</span>
                    </button>
                  </li>
                </ul>
              </div>
              <!-- "/ for commands" already sits under the composer. -->
              <p class="mt-8 text-xs text-base-content/40 hidden sm:block">
                <span class="kbd-hint">{{ MOD }}</span> <span class="kbd-hint">K</span> to jump anywhere
              </p>
            </div>
            <!-- Nothing indexed yet: one quiet invitation, not a warning. Waits
                 for the first stats load, or every visit opened on "is empty"
                 before the real count arrived. -->
            <!-- Sources but no model: still something to do. The questions run
                 as Find searches (sendMessage's no-model path), and the notice
                 above offers to connect a model for cited answers. -->
            <div v-else-if="providerStore.serverLoaded && !hasAnyProvider && documentCount > 0" class="w-full max-w-xl">
              <h3 class="text-[22px] leading-tight font-semibold tracking-tight text-base-content/90">
                {{ collectionStore.currentCollection?.name || 'Your collection' }}
              </h3>
              <p class="mt-1 text-sm text-base-content/55">
                <span class="tabular-nums">{{ documentCount.toLocaleString() }}</span> {{ documentCount === 1 ? 'source' : 'sources' }} ready.
                Without a model, a question runs as a Find search and shows the passages that answer it. Connect a model for a written, cited answer.
              </p>
              <div v-if="isSampleCollection" class="mt-6">
                <p class="side-label text-base-content/45 mb-1.5">Try a question</p>
                <ul class="divide-y divide-base-300/50">
                  <li v-for="suggestion in SAMPLE_QUESTIONS" :key="suggestion">
                    <button
                      type="button"
                      class="group w-full text-left py-2.5 flex items-start gap-3 text-[15px] leading-snug text-base-content/80 hover:text-base-content disabled:opacity-50"
                      :disabled="loading"
                      @click="askQuestion(suggestion)"
                    >
                      <Search :size="14" class="mt-1 flex-shrink-0 text-base-content/30 group-hover:text-primary transition-colors" aria-hidden="true" />
                      <span>{{ suggestion }}</span>
                    </button>
                  </li>
                </ul>
              </div>
            </div>
            <div v-else-if="statsStore.loaded && documentCount === 0 && !indexingActive" class="w-full max-w-md text-center">
              <div class="mx-auto w-12 h-12 rounded-2xl bg-base-content/[0.06] flex items-center justify-center">
                <FileText :size="20" class="text-base-content/45" aria-hidden="true" />
              </div>
              <h3 class="mt-4 text-[17px] font-semibold tracking-tight text-base-content/90">
                {{ collectionStore.currentCollection?.name || 'This collection' }} is empty
              </h3>
              <p class="mt-1.5 text-sm text-base-content/55 leading-relaxed">
                Add sources, a folder, a link or a recording. Clio indexes them locally and every answer cites the passage it came from.
              </p>
              <div class="mt-5 flex flex-wrap items-center justify-center gap-2">
                <button type="button" class="btn btn-sm btn-primary gap-1.5" @click="$emit('show-sources'); $emit('add-sources')">
                  <Plus :size="14" aria-hidden="true" />
                  Add sources
                </button>
                <button
                  v-if="collectionStore.canEditCurrent"
                  type="button"
                  class="btn btn-sm btn-ghost gap-1.5"
                  :disabled="addingSamples"
                  @click="trySamples"
                >
                  <span v-if="addingSamples" class="loading loading-spinner loading-xs" aria-hidden="true"></span>
                  <ScrollText v-else :size="14" aria-hidden="true" />
                  {{ addingSamples ? 'Adding samples…' : 'Try it with sample documents' }}
                </button>
              </div>
              <p v-if="collectionStore.canEditCurrent" class="mt-2 text-xs text-base-content/45">
                Four short fictional records: a policy, an amendment, a desk note and a checkout register.
              </p>
              <p class="mt-3 text-xs text-base-content/40 hidden sm:block"><span class="kbd-hint">{{ MOD }}</span> <span class="kbd-hint">U</span> from anywhere</p>
            </div>
          </Transition>
        </div>

        <!-- Messages: the reading room. A question is a quiet block on the
             right; the answer is prose on the page with no bubble, no avatar.
             New turns rise in. Keyed by message id: turns are cut on rerun
             and the whole list swaps when the session changes, so a position
             key would hand one answer's evidence state to another. -->
        <TransitionGroup name="rise" tag="div" class="space-y-7 max-w-3xl mx-auto w-full">
        <div v-for="(msg, index) in messages" :key="msg.id ?? index">

          <!-- User message -->
          <div v-if="msg.role === 'user'" class="flex justify-end">
            <div class="max-w-[88%] sm:max-w-[75%] rounded-xl bg-base-content/[0.07] px-4 py-2.5">
              <p class="text-[15px] leading-relaxed whitespace-pre-wrap">{{ msg.content }}</p>
            </div>
          </div>

          <!-- Assistant message -->
          <div v-else class="flex flex-col gap-1">
            <div class="flex items-start max-w-full">
              <div class="answer-block flex-1 min-w-0">
                <div
                  v-if="msg.slashCommand"
                  class="whitespace-pre-wrap font-mono text-xs leading-snug rounded-lg bg-base-content/[0.05] px-3 py-2.5"
                >{{ msg.content }}</div>

                <!-- Initial "Thinking…" placeholder before any content arrives -->
                <div v-else-if="msg.streaming && !msg.content && (!msg.structuredResults || msg.structuredResults.length === 0)"
                  class="flex items-center gap-2 text-sm text-base-content/50 py-0.5" data-testid="stream-status">
                  <span class="loading loading-dots loading-xs text-primary"></span>
                  <span :class="{ 'text-warning': msg.status?.stage === 'retry' }">{{ streamStatusText(msg, 'Thinking…') }}</span>
                </div>

                <!-- Live research steps timeline while Deep Search / tools run -->
                <ol
                  v-if="msg.streaming && liveResearchSteps(msg).length > 0"
                  class="mt-2 mb-2 space-y-1 border-s-2 border-base-300 ps-3 text-xs no-print"
                  aria-label="Research steps"
                  data-testid="research-steps"
                >
                  <li
                    v-for="(step, sIdx) in liveResearchSteps(msg)"
                    :key="sIdx"
                    class="flex items-center gap-2 text-base-content/75"
                  >
                    <span v-if="step.pending" class="loading loading-spinner loading-xs text-primary flex-shrink-0" aria-hidden="true"></span>
                    <CircleAlert v-else-if="step.error" :size="12" class="text-warning flex-shrink-0" aria-hidden="true" />
                    <Check v-else :size="12" class="text-success flex-shrink-0" aria-hidden="true" />
                    <span class="font-medium">{{ toolLabel(step) }}</span>
                    <span v-if="toolDetail(step)" class="font-mono text-[11px] text-base-content/55 truncate max-w-[16rem]">{{ toolDetail(step) }}</span>
                    <span v-if="stepResultHint(step)" class="text-[11px] text-base-content/50 ml-auto flex-shrink-0">{{ stepResultHint(step) }}</span>
                  </li>
                </ol>

                <!-- Structured query / metric results (rendered BEFORE the prose answer
                     so the synthesized response lands at the bottom of the message,
                     where the auto-scroll anchor keeps it in view as it streams) -->
                <details v-if="msg.structuredResults && msg.structuredResults.length > 0" class="mt-3 space-y-2" :open="(!msg.streaming && msg.structuredResults.some(sr => sr.error || sr.result?.partial_failure))">
                  <summary class="cursor-pointer text-xs text-base-content/70 py-2" aria-live="polite">
                    Search activity · {{ countOf(msg.structuredResults.filter(sr => sr.tool !== '_thinking').length, 'step') }}
                    <span v-if="msg.streaming"> · Working…</span>
                    <span v-else-if="msg.structuredResults.some(sr => sr.error || sr.result?.partial_failure)"> · Some steps failed</span>
                  </summary>
                  <template v-for="(sr, srIdx) in msg.structuredResults" :key="srIdx">

                  <!-- Thinking breadcrumb: prose the agent emitted between tool calls -->
                  <div
                    v-if="sr.tool === '_thinking'"
                    class="flex items-start gap-2 text-xs text-base-content/50 italic px-1 py-0.5"
                  >
                    <Feather :size="11" class="mt-0.5 flex-shrink-0 text-base-content/30" aria-hidden="true" />
                    <span class="whitespace-pre-wrap">{{ sr.result?.text }}</span>
                  </div>

                  <!-- Tool call card -->
                  <div
                    v-else
                    class="rounded-lg border bg-base-100 overflow-hidden transition-colors"
                    :class="sr.pending ? 'border-primary/40 bg-primary/5' : 'border-base-300'"
                  >
                    <div class="flex items-center gap-2 px-3 py-1.5 border-b"
                      :class="sr.pending ? 'bg-primary/10 border-primary/20' : 'bg-base-200 border-base-300'"
                    >
                      <!-- Spinning icon while pending, normal icon when done -->
                      <span v-if="sr.pending" class="loading loading-spinner loading-xs text-primary flex-shrink-0"></span>
                      <component v-else :is="toolIcon(sr.tool)" :size="12" :class="toolIconClass(sr.tool)" />
                      <span class="text-xs font-semibold">{{ toolLabel(sr) }}</span>
                      <span v-if="toolDetail(sr)" class="text-xs text-base-content/50 font-mono truncate">{{ toolDetail(sr) }}</span>
                      <span v-if="sr.pending" class="ml-auto text-xs text-primary/60 italic">running…</span>
                      <button
                        v-else
                        class="ml-auto btn btn-ghost btn-xs p-0 h-4 min-h-0 text-base-content/40"
                        @click="toggleStructuredDetail(srIdx, index)"
                        :title="isStructuredOpen(srIdx, index) ? 'Hide details' : 'Show details'"
                      >
                        <ChevronDown
                          :size="12"
                          class="transition-transform"
                          :class="isStructuredOpen(srIdx, index) ? 'rotate-180' : ''"
                        />
                      </button>
                    </div>

                    <!-- Error -->
                    <div v-if="sr.error" class="px-3 py-2 text-xs text-error">{{ sr.error }}</div>

                    <!-- Tabular result (query_table / get_table_rows / etc.) -->
                    <div
                      v-else-if="sr.result && sr.result.columns && sr.result.rows"
                      class="overflow-x-auto max-h-80"
                    >
                      <table class="table table-xs">
                        <thead>
                          <tr>
                            <th v-for="col in sr.result.columns" :key="col" class="text-xs">{{ col }}</th>
                          </tr>
                        </thead>
                        <tbody>
                          <tr v-for="(row, rIdx) in sr.result.rows" :key="rIdx">
                            <td
                              v-for="(cell, cIdx) in row"
                              :key="cIdx"
                              class="text-xs font-mono"
                              :class="{ 'text-right': isNumeric(cell) }"
                            >{{ formatCell(cell) }}</td>
                          </tr>
                        </tbody>
                      </table>
                      <div v-if="sr.result.truncated" class="px-3 py-1 text-xs text-base-content/40 border-t border-base-300">
                        Showing first {{ sr.result.row_count }} rows (truncated)
                      </div>
                    </div>

                    <!-- Breakdown result -->
                    <div v-else-if="sr.result && sr.result.groups" class="overflow-x-auto max-h-80">
                      <table class="table table-xs">
                        <thead>
                          <tr>
                            <th scope="col" class="text-xs">{{ sr.result.group_column || 'Group' }}</th>
                            <th scope="col" class="text-xs text-right">Total</th>
                            <th scope="col" class="text-xs text-right">Count</th>
                            <th scope="col" class="text-xs text-right">Share</th>
                          </tr>
                        </thead>
                        <tbody>
                          <tr v-for="(g, gIdx) in sr.result.groups" :key="gIdx">
                            <td class="text-xs">{{ g.group }}</td>
                            <td class="text-xs font-mono text-right">{{ formatCell(g.total) }}</td>
                            <td class="text-xs font-mono text-right">{{ g.count }}</td>
                            <td class="text-xs font-mono text-right">{{ g.pct != null ? g.pct.toFixed(2) + '%' : '' }}</td>
                          </tr>
                        </tbody>
                      </table>
                    </div>

                    <!-- Scalar metric result -->
                    <div v-else-if="sr.result && 'value' in sr.result" class="px-3 py-2 text-sm">
                      <span class="font-mono font-bold">{{ formatCell(sr.result.value) }}</span>
                      <span v-if="sr.result.column" class="ml-2 text-xs text-base-content/50">from "{{ sr.result.column }}"</span>
                    </div>

                    <!-- Document search results -->
                    <div v-else-if="['search_documents', 'deep_search', 'research_documents'].includes(sr.tool) && sr.result?.results" class="px-3 py-2 space-y-1">
                      <p v-if="sr.result.partial_failure" class="text-xs text-warning">Some searches failed. Evidence may be incomplete.</p>
                      <ul v-if="sr.result.coverage" class="text-xs space-y-1 pb-2">
                        <li v-for="(item, coverageIndex) in sr.result.coverage" :key="coverageIndex">
                          {{ item.query }} · {{ item.status === 'weak_evidence' ? 'Weak evidence only' : item.evidence_ids.length ? 'Passages retrieved' : item.status === 'search_failed' ? 'Search failed' : 'No selected evidence' }}
                        </li>
                      </ul>
                      <div class="text-xs text-base-content/50">
                        {{ sr.result.total_results }} result{{ sr.result.total_results === 1 ? '' : 's' }}
                      </div>
                      <ul class="space-y-0.5">
                        <li
                          v-for="r in sr.result.results.slice(0, 6)"
                          :key="r.rank + r.filename"
                          class="text-xs flex items-baseline gap-2"
                        >
                          <span class="text-base-content/40 font-mono">#{{ r.rank }}</span>
                          <span class="font-medium truncate">{{ r.filename }}</span>
                          <span v-if="r.page_number" class="text-base-content/40">{{ locationLabel(r.filename, r.page_number) }}</span>
                          <span v-if="r.similarity_score != null" class="text-base-content/40 ml-auto font-mono">{{ Number(r.similarity_score).toFixed(3) }}</span>
                        </li>
                      </ul>
                    </div>

                    <!-- Document context fetch -->
                    <div v-else-if="sr.tool === 'get_document_context' && sr.result" class="px-3 py-2 text-xs">
                      <div class="text-base-content/50">
                        {{ sr.result.filename }}
                        <span v-if="sr.result.total_pages">· {{ countOf(sr.result.total_pages, 'page') }}</span>
                        · {{ countOf(sr.result.total_chars, 'character') }} read
                      </div>
                    </div>

                    <!-- list_tables / list_collections / get_collection_info -->
                    <div v-else-if="sr.result?.tables" class="px-3 py-2 text-xs text-base-content/60">
                      {{ sr.result.tables.length }} table{{ sr.result.tables.length === 1 ? '' : 's' }}
                    </div>
                    <div v-else-if="sr.result?.collections" class="px-3 py-2 text-xs text-base-content/60">
                      {{ sr.result.collections.length }} collection{{ sr.result.collections.length === 1 ? '' : 's' }}
                    </div>

                    <!-- Generic key/value fallback -->
                    <div v-else-if="sr.result" class="px-3 py-2 text-xs font-mono space-y-0.5 max-h-48 overflow-y-auto">
                      <div v-for="(val, key) in sr.result" :key="key" class="flex gap-2">
                        <span class="text-base-content/50">{{ key }}:</span>
                        <span class="truncate">{{ formatCell(val) }}</span>
                      </div>
                    </div>

                    <!-- Details toggle (SQL, raw args) -->
                    <div v-if="isStructuredOpen(srIdx, index)" class="px-3 py-2 border-t border-base-300 bg-base-200/50">
                      <div v-if="sr.args?.sql" class="text-xs font-mono break-all text-base-content/60">
                        <span class="font-semibold">SQL:</span> {{ sr.args.sql }}
                      </div>
                      <dl v-else-if="sr.args" class="text-xs text-base-content/60 grid grid-cols-[auto_1fr] gap-x-2 gap-y-0.5">
                        <template v-for="(val, key) in sr.args" :key="key">
                          <dt class="text-base-content/50">{{ String(key).replace(/_/g, ' ') }}</dt>
                          <dd class="break-words">{{ formatCell(val) }}</dd>
                        </template>
                      </dl>
                    </div>
                  </div>
                  </template>
                </details>

                <!-- Live retrieved source chips while the model thinks / streams -->
                <div
                  v-if="msg.streaming && msg.sources?.length"
                  class="mt-2 mb-1.5 flex flex-wrap items-center gap-1.5 no-print"
                  data-testid="streaming-sources"
                >
                  <span class="text-[11px] font-medium text-base-content/50">Sources found:</span>
                  <button
                    v-for="(src, sIdx) in msg.sources.slice(0, 6)"
                    :key="`${src.document_id}-${src.page_number}-${sIdx}`"
                    type="button"
                    class="btn btn-xs btn-ghost h-auto min-h-0 py-0.5 px-2 gap-1 font-normal border border-base-300 text-base-content/75 hover:border-primary/40"
                    :title="src.filename"
                    @click="openSourceReader({ index: sIdx, sourceNumber: sIdx + 1, sources: msg.sources })"
                  >
                    <span class="font-mono text-[10px] text-primary">{{ sIdx + 1 }}</span>
                    <span class="truncate max-w-[10rem] text-[11px]">{{ src.filename }}</span>
                    <span v-if="src.page_number" class="text-[10px] text-base-content/45">{{ locationLabel(src.filename, src.page_number) }}</span>
                  </button>
                  <span v-if="msg.sources.length > 6" class="text-[11px] text-base-content/50">
                    +{{ msg.sources.length - 6 }} more
                  </span>
                </div>

                <!-- Synthesized prose answer — streams in below the tool cards so
                     auto-scroll keeps the final response visible. -->
                <div v-if="!msg.slashCommand && (msg.content || msg.streaming)" class="relative"
                  :class="{ 'mt-3': msg.structuredResults && msg.structuredResults.length > 0 }">
                  <AnswerEvidence
                    :content="msg.content"
                    :sources="msg.sources || []"
                    :checks="msg.answerChecks || []"
                    :uncited="msg.uncitedClaims || []"
                    :searched="msg.searched || ''"
                    :streaming="msg.streaming"
                    :reader-mode="isWideViewport"
                    answer
                    @inspect-source="openSourceReader"
                  />
                  <!-- Blinking cursor while streaming -->
                  <span v-if="msg.streaming && msg.content" class="answer-caret" aria-hidden="true"></span>
                  <!-- Post-tool "Synthesizing…" hint: tools finished, prose not started -->
                  <div
                    v-if="msg.streaming && !msg.content && msg.structuredResults?.length > 0 && !msg.structuredResults.some(sr => sr.pending)"
                    class="flex items-center gap-2 text-xs text-base-content/50 py-0.5" data-testid="stream-status"
                  >
                    <span class="loading loading-dots loading-xs text-primary"></span>
                    <span :class="{ 'text-warning': msg.status?.stage === 'retry' }">{{ streamStatusText(msg, 'Synthesizing answer…') }}</span>
                  </div>
                </div>

                <div v-if="msg.interrupted" class="flex items-center gap-2 mt-2 text-xs text-warning" data-testid="answer-interrupted">
                  <CircleAlert :size="12" aria-hidden="true" />
                  <span>This answer was interrupted before it finished.</span>
                  <button type="button" class="btn btn-xs btn-ghost gap-1" :disabled="loading" @click="rerunAnswer(index)">
                    <RefreshCw :size="11" aria-hidden="true" /> Retry
                  </button>
                </div>

                <!-- Footer: one muted line of provenance, actions on the right -->
                <div
                  v-if="!msg.streaming && (msg.aiUsage || msg.content)"
                  class="flex items-center gap-x-2 gap-y-1 mt-2.5 flex-wrap text-xs text-base-content/45"
                >
                  <span v-if="msg.depth" class="inline-flex items-center gap-1" :title="msg.depth === 'quick' ? 'Quick answer: one pass from the retrieved passages' : 'Deep search: searches of your sources and checks ran before answering'">
                    <Zap v-if="msg.depth === 'quick'" :size="10" aria-hidden="true" />
                    <Search v-else :size="10" aria-hidden="true" />
                    {{ depthLabel(msg.depth) }}
                  </span>
                  <template v-if="msg.answerStyle && msg.answerStyle !== 'default'">
                    <span aria-hidden="true">·</span>
                    <span>{{ answerStyleLabel(msg.answerStyle) }}</span>
                  </template>
                  <template v-if="msg.cached">
                    <span aria-hidden="true">·</span>
                    <span :title="msg.cachedQuestion ? `Cached answer originally generated for: ${msg.cachedQuestion}` : 'Served from the answer cache'">
                      cached<template v-if="msg.cachedSimilarity != null && msg.cachedSimilarity < 0.9995"> · {{ Math.round(msg.cachedSimilarity * 100) }}% match</template>
                    </span>
                  </template>
                  <template v-else-if="msg.aiUsage">
                    <span aria-hidden="true">·</span>
                    <span>{{ providerDisplayName(msg.provider || selectedProvider) }}</span>
                    <span aria-hidden="true">·</span>
                    <span class="tabular-nums" :title="`${msg.aiUsage.total_input_tokens} in · ${msg.aiUsage.total_output_tokens} out`">{{ formatTokens(msg.aiUsage.total_input_tokens + msg.aiUsage.total_output_tokens) }} tokens</span>
                    <template v-if="msg.aiUsage.features_used?.includes('reranking')"><span aria-hidden="true">·</span><span>reranked</span></template>
                    <template v-if="msg.aiUsage.features_used?.includes('structured_tools')"><span aria-hidden="true">·</span><span class="inline-flex items-center gap-1"><Table2 :size="10" aria-hidden="true" />tables</span></template>
                    <template v-if="msg.scope === 'all'"><span aria-hidden="true">·</span><span>all collections</span></template>
                  </template>
                  <span class="ml-auto"></span>
                  <template v-if="msg.content && index === lastAssistantIndex">
                    <button
                      v-if="msg.depth === 'quick'"
                      class="btn btn-ghost btn-xs h-5 min-h-0 px-1.5 gap-1 text-base-content/50 hover:text-base-content"
                      title="Answer again with searches of your sources and verification"
                      :disabled="loading"
                      @click="rerunAnswer(index, { depth: 'deep' })"
                    >
                      <Search :size="11" aria-hidden="true" />
                      <span class="text-xs">Go deeper</span>
                    </button>
                    <!-- Rewrite: re-synthesize in another format, model, or configured provider -->
                    <div class="dropdown dropdown-top dropdown-end" data-testid="rewrite-menu">
                      <button
                        type="button"
                        tabindex="0"
                        class="btn btn-ghost btn-xs h-5 min-h-0 px-1.5 gap-1 text-base-content/50 hover:text-base-content"
                        title="Rewrite this answer in a different format or with another model"
                        aria-label="Rewrite this answer"
                        aria-haspopup="menu"
                        :disabled="loading"
                        @click="loadRewriteModels(msg)"
                      >
                        <Sparkles :size="11" aria-hidden="true" />
                        <span class="text-xs">Rewrite</span>
                        <ChevronDown :size="10" aria-hidden="true" />
                      </button>
                      <ul tabindex="0" class="dropdown-content z-[80] menu menu-xs p-1.5 shadow-lg bg-base-100 border border-base-300 rounded-box w-56 max-h-80 overflow-y-auto">
                        <li class="menu-title px-2 py-0.5 text-[10px]">Format</li>
                        <li v-for="st in ANSWER_STYLES" :key="st.key">
                          <button
                            type="button"
                            class="flex items-center justify-between text-xs"
                            :data-testid="`rewrite-style-${st.key}`"
                            @click="rewriteWith(index, { style: st.key, depth: st.key === 'compare' ? 'deep' : '', reuseSources: st.key !== 'compare' })"
                          >
                            <span>{{ st.label }}</span>
                            <Check v-if="(msg.answerStyle || 'default') === st.key" :size="11" class="text-primary" aria-hidden="true" />
                          </button>
                        </li>
                        <template v-if="rewriteModelsFor(msg).length">
                          <li class="menu-title px-2 pt-1.5 pb-0.5 text-[10px] border-t border-base-300/60 mt-1">
                            Switch model ({{ providerDisplayName(msg.provider || selectedProvider) }})
                          </li>
                          <li v-for="m in rewriteModelsFor(msg)" :key="m.id">
                            <button
                              type="button"
                              class="flex items-center justify-between text-xs"
                              :data-testid="`rewrite-model-${m.id}`"
                              @click="rewriteWith(index, { model: m.id, provider: msg.provider || selectedProvider, reuseSources: true })"
                            >
                              <span class="truncate">{{ m.label || m.id }}</span>
                              <Check v-if="msg.aiUsage?.synthesis?.model === m.id" :size="11" class="text-primary flex-shrink-0" aria-hidden="true" />
                            </button>
                          </li>
                        </template>
                        <template v-if="otherProvidersFor(msg).length">
                          <li class="menu-title px-2 pt-1.5 pb-0.5 text-[10px] border-t border-base-300/60 mt-1">Model provider</li>
                          <li v-for="pid in otherProvidersFor(msg)" :key="pid">
                            <button
                              type="button"
                              class="text-xs"
                              :data-testid="`rewrite-provider-${pid}`"
                              @click="rewriteWith(index, { provider: pid, reuseSources: true })"
                            >
                              {{ providerDisplayName(pid) }}
                            </button>
                          </li>
                        </template>
                      </ul>
                    </div>
                    <button
                      class="btn btn-ghost btn-xs h-5 min-h-0 px-1.5 gap-1 text-base-content/50 hover:text-base-content"
                      :title="msg.cached ? 'Bypass the cache and generate a fresh answer' : 'Generate this answer again'"
                      :aria-label="msg.cached ? 'Generate a fresh answer' : 'Regenerate this answer'"
                      :disabled="loading"
                      @click="rerunAnswer(index)"
                    >
                      <RefreshCw :size="11" aria-hidden="true" />
                      <span class="text-xs">{{ msg.cached ? 'Fresh answer' : 'Regenerate' }}</span>
                    </button>
                  </template>
                  <button
                    v-if="msg.content"
                    class="btn btn-ghost btn-xs h-5 min-h-0 px-1.5 text-base-content/50 hover:text-base-content gap-1"
                    :title="copiedMessageIndex === index ? 'Copied!' : 'Copy answer with evidence'"
                    :aria-label="copiedMessageIndex === index ? 'Copied to clipboard' : 'Copy answer with evidence to clipboard'"
                    @click="copyMessage(msg, index)"
                  >
                    <Check v-if="copiedMessageIndex === index" :size="11" class="text-success" />
                    <Copy v-else :size="11" />
                    <span class="text-xs">{{ copiedMessageIndex === index ? 'Copied' : 'Copy with evidence' }}</span>
                  </button>
                  <button
                    v-if="msg.content && !msg.streaming"
                    type="button"
                    class="btn btn-ghost btn-xs h-5 min-h-0 px-1.5 text-base-content/50 hover:text-base-content gap-1"
                    title="Download a timestamped, SHA-256-sealed Markdown Evidence Packet for quality, engineering, or audit review"
                    aria-label="Download audit evidence packet"
                    data-testid="download-evidence-packet"
                    @click="downloadEvidencePacket(msg, index)"
                  >
                    <Download :size="11" aria-hidden="true" />
                    <span class="text-xs">Evidence packet</span>
                  </button>
                  <!-- [Source N] becomes a real citation, page included, with a
                       reference list built from each source's own record. -->
                  <button
                    v-if="msg.content && msg.sources?.length && !msg.streaming"
                    class="btn btn-ghost btn-xs h-5 min-h-0 px-1.5 text-base-content/50 hover:text-base-content gap-1"
                    :title="`Copy the answer with ${styleLabel(citationStyle)} citations and a reference list (change the style in Library › Cite & check)`"
                    :aria-label="citedMessageIndex === index ? 'Copied with citations' : `Copy answer with ${styleLabel(citationStyle)} citations`"
                    data-testid="copy-with-citations"
                    @click="copyWithCitations(msg, index)"
                  >
                    <Check v-if="citedMessageIndex === index" :size="11" class="text-success" />
                    <Quote v-else :size="11" />
                    <span class="text-xs">{{ citedMessageIndex === index ? 'Copied' : `Copy with citations (${styleLabel(citationStyle)})` }}</span>
                  </button>
                  <button
                    v-if="canSaveForStaticExport(msg, index)"
                    type="button"
                    class="btn btn-ghost btn-xs h-5 min-h-0 px-1.5 text-base-content/50 hover:text-base-content gap-1"
                    :disabled="savingStaticQaIndex === index"
                    :title="savedStaticQaIds.has(msg.id || index) ? 'Saved for static website export (approve in Export › For a website)' : 'Save this question and cited answer for static website export and simulated chat'"
                    data-testid="save-static-qa"
                    @click="saveForStaticExport(msg, index)"
                  >
                    <Check v-if="savedStaticQaIds.has(msg.id || index)" :size="11" class="text-success" />
                    <BookmarkPlus v-else :size="11" />
                    <span class="text-xs">{{ savedStaticQaIds.has(msg.id || index) ? 'Saved Q&A' : 'Save Q&A' }}</span>
                  </button>
                  <!-- A3: what the reader thought of it, kept on this server
                       with the sources cited; the question is not sent. -->
                  <template v-if="msg.content && !msg.slashCommand">
                    <span v-if="msg.feedback" class="text-xs text-base-content/50" data-testid="feedback-given">
                      {{ msg.feedback === 'helpful' ? 'Marked helpful' : 'Reported. Thank you' }}
                    </span>
                    <template v-else-if="feedbackFor === msg.id">
                      <span class="text-xs">What is wrong?</span>
                      <button v-for="choice in FEEDBACK_PROBLEMS" :key="choice.value" type="button"
                        class="btn btn-ghost btn-xs h-5 min-h-0 px-1.5" :data-testid="`feedback-${choice.value}`"
                        @click="sendFeedback(msg, 'wrong', choice.value)">{{ choice.label }}</button>
                      <button type="button" class="btn btn-ghost btn-xs h-5 min-h-0 px-1.5 text-base-content/50"
                        @click="feedbackFor = null">Cancel</button>
                    </template>
                    <template v-else>
                      <button type="button" class="btn btn-ghost btn-xs h-5 min-h-0 px-1.5 text-base-content/50 hover:text-base-content gap-1"
                        data-testid="feedback-helpful" @click="sendFeedback(msg, 'helpful')">
                        <ThumbsUp :size="11" aria-hidden="true" /><span class="text-xs">Helpful</span>
                      </button>
                      <button type="button" class="btn btn-ghost btn-xs h-5 min-h-0 px-1.5 text-base-content/50 hover:text-base-content gap-1"
                        data-testid="feedback-wrong" @click="feedbackFor = msg.id">
                        <ThumbsDown :size="11" aria-hidden="true" /><span class="text-xs">Something is wrong</span>
                      </button>
                    </template>
                  </template>
                </div>

                <!-- Related: what a reader of this answer asks next. One tap asks it. -->
                <div
                  v-if="!msg.streaming && msg.relatedQuestions && msg.relatedQuestions.length"
                  class="mt-3 pt-2 border-t border-base-300/70 no-print"
                  data-testid="related-questions"
                >
                  <div class="flex items-center gap-1 text-xs font-medium text-base-content/60 mb-0.5">
                    <CornerDownRight :size="11" class="text-base-content/40" aria-hidden="true" />
                    Related
                  </div>
                  <ul class="divide-y divide-base-300/60">
                    <li v-for="question in msg.relatedQuestions" :key="question">
                      <button
                        type="button"
                        class="w-full text-left text-sm py-1.5 flex items-start gap-2 text-base-content/80 hover:text-primary disabled:opacity-50"
                        :disabled="loading"
                        @click="askQuestion(question)"
                      >
                        <Plus :size="13" class="mt-0.5 flex-shrink-0 text-base-content/40" aria-hidden="true" />
                        <span>{{ question }}</span>
                      </button>
                    </li>
                  </ul>
                </div>
              </div>
            </div>

          </div>

        </div>

        <!-- Waiting for the first SSE event -->
        <div v-if="loading && !hasStreamingMessage" key="connecting" class="flex items-center gap-2 text-sm text-base-content/50 max-w-3xl mx-auto w-full">
          <span class="loading loading-dots loading-xs text-primary"></span>
          <span>Connecting…</span>
        </div>
        </TransitionGroup>

        <div ref="messagesEnd"></div>
      </div>

      <!-- Input area -->
      <div class="flex-shrink-0 pt-3 no-print">

        <div
          class="clio-composer relative rounded-2xl"
        >
          <!-- Slash command picker (floats above the input) -->
          <SlashCommandPicker
            ref="slashPickerRef"
            :show="slashPickerOpen"
            :model-value="inputMessage"
            @select="onSlashSelect"
            @close="slashPickerOpen = false"
          />

          <!-- Textarea -->
          <label for="chat-input" class="sr-only">Ask a question about your sources</label>
          <textarea
            id="chat-input"
            ref="chatInputRef"
            v-model="inputMessage"
            class="composer-input w-full bg-transparent border-none outline-none resize-none text-[15px] leading-relaxed px-4 pt-3 pb-1 placeholder:text-base-content/35"
            rows="1"
            placeholder="Ask about your sources…"
            :disabled="loading"
            @input="onInputChange"
            @focus="warmModel"
            @keydown="onKeydown"
            @blur="onInputBlur"
          ></textarea>

          <!-- Bottom toolbar -->
          <div class="flex items-center justify-between px-3 pb-2">
            <!-- Left: inline controls -->
            <div class="flex items-center gap-1.5">
              <button
                class="btn btn-ghost btn-xs btn-circle"
                @click="settingsDrawerOpen = !settingsDrawerOpen"
                title="Chat settings"
                aria-label="Open chat settings"
                :aria-expanded="settingsDrawerOpen"
              >
                <SlidersHorizontal :size="14" />
              </button>
              <button
                class="btn btn-ghost btn-xs btn-circle font-mono"
                @mousedown.prevent="toggleSlashPicker"
                title="Slash commands"
                aria-label="Show slash commands"
                :aria-expanded="slashPickerOpen"
              >
                /
              </button>
              <!-- Answer depth: the one-tap Quick / Deep search choice. Without a
                   model there is no answer to shape, and the room goes to the
                   labelled Find passages button on a phone. -->
              <div v-if="!findsInstead" class="join rounded-full border border-base-300" role="radiogroup" aria-label="Answer depth">
                <button
                  type="button"
                  class="btn btn-xs join-item gap-1 border-0 rounded-l-full"
                  :class="depth === 'quick' ? 'btn-active' : 'btn-ghost text-base-content/60'"
                  role="radio"
                  :aria-checked="depth === 'quick'"
                  title="Quick: one pass from the retrieved passages. Fastest."
                  @click="depth = 'quick'"
                >
                  <Zap :size="12" aria-hidden="true" />
                  Quick
                </button>
                <button
                  type="button"
                  class="btn btn-xs join-item gap-1 border-0 rounded-r-full"
                  :class="depth === 'deep' ? 'btn-active' : 'btn-ghost text-base-content/60'"
                  role="radio"
                  :aria-checked="depth === 'deep'"
                  title="Deep search: searches your sources and checks what it finds before answering. Slower, more thorough."
                  data-testid="depth-deep"
                  @click="depth = 'deep'"
                >
                  <Search :size="12" aria-hidden="true" />
                  Deep search
                </button>
              </div>
              <!-- Focus / scope pill: constrain retrieval directly from the composer -->
              <div class="dropdown dropdown-top" data-testid="focus-pill">
                <button
                  type="button"
                  tabindex="0"
                  class="btn btn-xs rounded-full gap-1 border"
                  :class="hasFocusFilter || scope === 'all' ? 'border-primary/50 bg-primary/10 text-primary' : 'btn-ghost border-base-300 text-base-content/65'"
                  title="Focus which sources Ask searches"
                  aria-label="Focus sources"
                  aria-haspopup="menu"
                  @click="onFocusPillOpen"
                >
                  <Layers :size="11" aria-hidden="true" />
                  <span class="max-w-[8rem] truncate">{{ focusPillLabel }}</span>
                  <ChevronDown :size="10" aria-hidden="true" />
                </button>
                <div tabindex="0" class="dropdown-content z-[80] mb-1.5 w-64 rounded-box border border-base-300 bg-base-100 p-2 shadow-xl space-y-2 text-xs">
                  <div>
                    <div class="text-[10px] font-semibold uppercase tracking-wider text-base-content/50 px-1 mb-1">Scope</div>
                    <div class="join w-full">
                      <button
                        type="button"
                        class="btn btn-xs join-item flex-1"
                        :class="scope === 'current' ? 'btn-primary' : 'btn-ghost border border-base-300'"
                        @click="scope = 'current'"
                      >This collection</button>
                      <button
                        type="button"
                        class="btn btn-xs join-item flex-1"
                        :class="scope === 'all' ? 'btn-primary' : 'btn-ghost border border-base-300'"
                        @click="scope = 'all'"
                      >All collections</button>
                    </div>
                  </div>
                  <div>
                    <div class="text-[10px] font-semibold uppercase tracking-wider text-base-content/50 px-1 mb-1">Source type</div>
                    <div class="flex flex-wrap gap-1">
                      <button
                        v-for="opt in FOCUS_FORMAT_OPTIONS"
                        :key="opt.key"
                        type="button"
                        class="btn btn-xs h-6 min-h-0 px-2"
                        :class="focusFormat === opt.key ? 'btn-primary' : 'btn-ghost border border-base-300'"
                        :data-testid="`focus-format-${opt.key}`"
                        @click="focusFormat = opt.key"
                      >{{ opt.label }}</button>
                    </div>
                  </div>
                  <label class="flex items-center justify-between gap-2 px-1 pt-1 border-t border-base-300/60 cursor-pointer select-none">
                    <span>Include older versions</span>
                    <input
                      v-model="includeSuperseded"
                      type="checkbox"
                      class="toggle toggle-xs toggle-primary"
                      data-testid="focus-include-superseded"
                    />
                  </label>
                  <div class="pt-1 border-t border-base-300/60">
                    <div class="text-[10px] font-semibold uppercase tracking-wider text-base-content/50 px-1 mb-1">Default format (this collection)</div>
                    <div class="flex flex-wrap gap-1">
                      <button
                        v-for="st in SPACE_STYLE_OPTIONS"
                        :key="st.key"
                        type="button"
                        class="btn btn-xs h-6 min-h-0 px-2"
                        :class="defaultStyle === st.key ? 'btn-primary' : 'btn-ghost border border-base-300'"
                        :data-testid="`space-style-${st.key}`"
                        @click="defaultStyle = st.key"
                      >{{ st.label }}</button>
                    </div>
                  </div>
                  <div v-if="scope === 'current' && tasksWithSources.length" class="pt-1 border-t border-base-300/60">
                    <div class="text-[10px] font-semibold uppercase tracking-wider text-base-content/50 px-1 mb-1">Governing task</div>
                    <ul class="menu menu-xs p-0 max-h-32 overflow-y-auto">
                      <li v-for="task in tasksWithSources" :key="task.id">
                        <button
                          type="button"
                          class="text-xs truncate"
                          :data-testid="`focus-task-${task.id}`"
                          @click="applyTaskScope(task)"
                        >{{ task.name }}</button>
                      </li>
                    </ul>
                  </div>
                </div>
              </div>
              <span v-if="rerank" class="badge badge-xs badge-outline badge-primary hidden sm:inline-flex">Rerank</span>
            </div>

            <!-- Right: send, or stop while an answer is streaming -->
            <button
              v-if="loading"
              type="button"
              class="btn btn-circle btn-sm btn-neutral transition-all"
              @click="stopStreaming"
              title="Stop generating"
              aria-label="Stop generating"
            >
              <Square :size="12" fill="currentColor" aria-hidden="true" />
            </button>
            <!-- With no model, sending runs the question as a Find search, and
                 the button says so instead of looking broken. -->
            <button
              v-else-if="findsInstead"
              type="button"
              class="btn btn-sm btn-primary rounded-full gap-1 transition-all"
              :class="{ 'btn-disabled opacity-40': sendDisabled }"
              :disabled="sendDisabled"
              @click="sendMessage"
              :title="aiText('No AI model is connected: find the matching passages instead')"
              data-testid="chat-send"
            >
              <Search :size="14" aria-hidden="true" />
              Find passages
            </button>
            <button
              v-else
              type="button"
              class="btn btn-circle btn-sm btn-primary transition-all"
              :class="{ 'btn-disabled opacity-40': sendDisabled }"
              :disabled="sendDisabled"
              @click="sendMessage"
              title="Send message"
              aria-label="Send message"
              data-testid="chat-send"
            >
              <ArrowUp :size="16" aria-hidden="true" />
            </button>
          </div>
        </div>
        <p class="hidden sm:block text-[11px] text-base-content/30 mt-1.5 text-center">
          <span class="kbd-hint">Enter</span> {{ findsInstead ? 'to find passages' : 'to send' }} · <span class="kbd-hint">Shift</span> <span class="kbd-hint">Enter</span> for a new line · <span class="kbd-hint">/</span> for commands
        </p>
      </div>
      </div>

      <!-- Side-by-side Source Reader pane (desktop lg+) -->
      <div
        v-if="readerOpen && readerSources.length"
        class="hidden lg:flex flex-col w-80 xl:w-96 flex-shrink-0 min-h-0"
      >
        <SourceReaderPane
          :open="readerOpen"
          :sources="readerSources"
          :active-index="readerIndex"
          :collection-id="collectionStore.currentCollectionId"
          @select="readerIndex = $event"
          @close="closeReader"
        />
      </div>
      </div>

      <!-- Compact slide-over Source Reader on smaller screens (< lg) -->
      <div
        v-if="readerOpen && readerSources.length"
        class="lg:hidden fixed inset-0 z-[150] flex justify-end no-print"
        role="dialog"
        aria-modal="true"
        aria-label="Source reader"
        @click.self="closeReader"
      >
        <div class="absolute inset-0 bg-base-content/25" aria-hidden="true" @click="closeReader"></div>
        <div class="relative z-10 w-full max-w-sm h-full bg-base-100 shadow-2xl flex flex-col">
          <SourceReaderPane
            :open="readerOpen"
            :sources="readerSources"
            :active-index="readerIndex"
            :collection-id="collectionStore.currentCollectionId"
            @select="readerIndex = $event"
            @close="closeReader"
          />
        </div>
      </div>

      <!-- Spoken, not shown: when an answer starts and when it has landed. -->
      <div class="sr-only" role="status" aria-live="polite" data-testid="answer-announcement">{{ answerAnnouncement }}</div>
  </div>
</template>

<script setup>
import { ref, computed, onMounted, onBeforeUnmount, nextTick, watch, toRef } from 'vue'
import { aiText } from '../utils/terminology'
import http from '../utils/http'
import AnswerEvidence from './AnswerEvidence.vue'
import SourceReaderPane from './SourceReaderPane.vue'
import { answerWithReferences, buildEvidencePacket } from '../utils/answerEvidence'
import { answerWithCitations, citeSources, copyRich, styleLabel, useCitationStyle } from '../utils/citations.js'
import { countOf } from '../utils/format'
import { researchApi } from '../utils/researchApi.js'
import { depthLabel, normalizeDepth } from '../utils/answerDepth.js'
import { ThumbsUp, ThumbsDown, CornerDownRight, Feather, MessageSquare, ScrollText, FileText, ArrowUp, Trash2, Layers, Database, Plus, History, ChevronDown, SlidersHorizontal, Table2, Search, BookOpen, ListTree, Wrench, Copy, Check, RefreshCw, Zap, Download, Square, CircleAlert, X, Bot, Sparkles, Quote, BookmarkPlus } from 'lucide-vue-next'
import { useChatStore } from '../stores/chatStore'
import { useCollectionStore } from '../stores/collectionStore'
import { useBackgroundJobsStore } from '../stores/backgroundJobsStore'
import { useProviderStore } from '../stores/providerStore'
import { useStatsStore } from '../stores/statsStore'
import { useSelectionStore } from '../stores/selectionStore'
import { useSearchStore } from '../stores/searchStore'
import { useTasksStore } from '../stores/tasksStore'
import { useUiStore } from '../stores/uiStore'
import { validationMessage } from '../utils/http'
import { copyOrShow } from '../utils/clipboard'
import { addSampleSources, isSampleSet, SAMPLE_FILES, SAMPLE_QUESTIONS } from '../utils/sampleSources'
import { locationLabel } from '../utils/fileTypes'
import SlashCommandPicker from './SlashCommandPicker.vue'
import AISettingsDrawer from './AISettingsDrawer.vue'
import { runSlashCommand, isSlashCommand, isCompareCommand, buildComparePrompt } from '../utils/slashCommands'
import { MOD } from '../utils/shortcuts'
import { presentChatError } from '../utils/chatErrors'
import {
  getConfiguredProviderIds,
  buildProviderHeaders,
  getAPIProviderName,
  getProviderDisplayName,
  resolveProvider,
} from '../utils/aiProviders.js'
import { warmAnswerModel } from '../utils/warmModel'

defineProps({
  sourcesOpen: { type: Boolean, default: false },
})
const emit = defineEmits(['switch-tab', 'show-sources', 'add-sources'])

const chatStore = useChatStore()
const collectionStore = useCollectionStore()
const backgroundJobsStore = useBackgroundJobsStore()
const providerStore = useProviderStore()
const statsStore = useStatsStore()
const selectionStore = useSelectionStore()
const searchStore = useSearchStore()
const tasksStore = useTasksStore()
const ui = useUiStore()
// The sidebar selection scopes this conversation (see stores/selectionStore).
const selectionActive = computed(() => selectionStore.active)

// ── Side-by-side Source Reader pane (desktop lg+) ────────────────────────
const WIDE_VIEWPORT_QUERY = '(min-width: 1024px)'
const wideQuery = typeof window !== 'undefined' && window.matchMedia ? window.matchMedia(WIDE_VIEWPORT_QUERY) : null
const isWideViewport = ref(Boolean(wideQuery?.matches))
const onWideViewportChange = (e) => { isWideViewport.value = Boolean(e.matches) }

const readerOpen = ref(false)
const readerSources = ref([])
const readerIndex = ref(0)

const openSourceReader = ({ index = 0, sources = [] } = {}) => {
  if (!Array.isArray(sources) || !sources.length) return
  readerSources.value = sources
  readerIndex.value = Math.max(0, Math.min(index, sources.length - 1))
  readerOpen.value = true
}

const closeReader = () => {
  readerOpen.value = false
}

watch(() => collectionStore.currentCollectionId, () => {
  closeReader()
  readerSources.value = []
})

// ── Composer Focus / Per-Collection Space Defaults ───────────────────────
const SPACE_PREFS_KEY = 'clio_space_prefs_v1'
const FOCUS_FORMAT_OPTIONS = [
  { key: 'all', label: 'All types', formats: null },
  { key: 'pdf', label: 'PDFs & reports', formats: ['pdf'] },
  { key: 'tables', label: 'Tables', formats: ['csv', 'xlsx', 'xls', 'tsv'] },
  { key: 'notes', label: 'Notes & text', formats: ['md', 'txt', 'html', 'docx', 'rtf'] },
  { key: 'code', label: 'Code', formats: ['py', 'js', 'ts', 'go', 'rs', 'java', 'c', 'cpp', 'sh', 'sql'] },
]

const SPACE_STYLE_OPTIONS = [
  { key: 'default', label: 'Balanced' },
  { key: 'concise', label: 'Concise' },
  { key: 'table', label: 'Table' },
  { key: 'brief', label: 'Briefing' },
]

function readAllSpacePrefs() {
  try {
    const raw = localStorage.getItem(SPACE_PREFS_KEY)
    return raw ? JSON.parse(raw) : {}
  } catch {
    return {}
  }
}

function writeSpacePrefs(cid, prefs) {
  if (!cid) return
  try {
    const all = readAllSpacePrefs()
    if (prefs.focusFormat === 'all' && !prefs.includeSuperseded && prefs.defaultStyle === 'default') {
      delete all[cid]
    } else {
      all[cid] = prefs
    }
    localStorage.setItem(SPACE_PREFS_KEY, JSON.stringify(all))
  } catch { /* storage quota or private mode */ }
}

const focusFormat = ref('all')
const includeSuperseded = ref(false)
const defaultStyle = ref('default')
const lastSavedReport = ref(null)
let loadingSpacePrefs = false

const applySpacePrefsFor = (cid) => {
  loadingSpacePrefs = true
  try {
    const saved = cid ? readAllSpacePrefs()[cid] : null
    focusFormat.value = saved?.focusFormat || 'all'
    includeSuperseded.value = Boolean(saved?.includeSuperseded)
    defaultStyle.value = saved?.defaultStyle || 'default'
  } finally {
    loadingSpacePrefs = false
  }
}

watch(() => collectionStore.currentCollectionId, (cid) => {
  applySpacePrefsFor(cid)
  lastSavedReport.value = null
}, { immediate: true })

watch([focusFormat, includeSuperseded, defaultStyle], () => {
  if (loadingSpacePrefs) return
  writeSpacePrefs(collectionStore.currentCollectionId, {
    focusFormat: focusFormat.value,
    includeSuperseded: includeSuperseded.value,
    defaultStyle: defaultStyle.value,
  })
})

const collectionGuide = computed(() => (collectionStore.currentCollection?.guide || '').trim())

const activeFocusFilters = computed(() => {
  const filters = {}
  const opt = FOCUS_FORMAT_OPTIONS.find(o => o.key === focusFormat.value)
  if (opt?.formats) filters.source_formats = opt.formats
  if (includeSuperseded.value) filters.include_superseded = true
  return Object.keys(filters).length ? filters : null
})

const hasFocusFilter = computed(() =>
  focusFormat.value !== 'all' || includeSuperseded.value || defaultStyle.value !== 'default',
)

const focusPillLabel = computed(() => {
  const parts = []
  if (scope.value === 'all') parts.push('All collections')
  const opt = FOCUS_FORMAT_OPTIONS.find(o => o.key === focusFormat.value)
  if (opt && opt.key !== 'all') parts.push(opt.label)
  if (includeSuperseded.value) parts.push('+ older')
  if (defaultStyle.value !== 'default') parts.push(answerStyleLabel(defaultStyle.value))
  return parts.length ? parts.join(' · ') : 'Focus'
})

const focusSummaryText = computed(() => {
  const parts = []
  const opt = FOCUS_FORMAT_OPTIONS.find(o => o.key === focusFormat.value)
  if (opt && opt.key !== 'all') parts.push(opt.label)
  if (includeSuperseded.value) parts.push('including older versions')
  if (defaultStyle.value !== 'default') parts.push(`${answerStyleLabel(defaultStyle.value)} format`)
  return parts.join(' · ')
})

const clearFocusFilters = () => {
  focusFormat.value = 'all'
  includeSuperseded.value = false
  defaultStyle.value = 'default'
}

const tasksWithSources = computed(() =>
  (tasksStore.tasks || []).filter(t => Array.isArray(t.citations) && t.citations.length > 0),
)

const onFocusPillOpen = () => {
  const cid = collectionStore.currentCollectionId
  if (cid && scope.value === 'current') tasksStore.load(cid)
}

const applyTaskScope = (task) => {
  const ids = [...new Set((task?.citations || []).map(c => c.document_id).filter(Boolean))]
  if (!ids.length) return
  scope.value = 'current'
  selectionStore.selectMany(ids)
  ui.notify(`Scoped Ask to ${countOf(ids.length, 'source')} from "${task.name}".`, 'info')
}

// ── Live research steps timeline ─────────────────────────────────────────
const liveResearchSteps = (msg) =>
  (msg?.structuredResults || []).filter(sr => sr && sr.tool !== '_thinking')

const stepResultHint = (step) => {
  if (!step || step.pending) return ''
  if (step.error) return 'failed'
  const r = step.result
  if (!r) return ''
  if (typeof r.total_results === 'number') return countOf(r.total_results, 'passage')
  if (Array.isArray(r.results)) return countOf(r.results.length, 'passage')
  if (typeof r.total_pages === 'number') return countOf(r.total_pages, 'page')
  if (typeof r.row_count === 'number') return countOf(r.row_count, 'row')
  if (Array.isArray(r.rows)) return countOf(r.rows.length, 'row')
  if (Array.isArray(r.tables)) return countOf(r.tables.length, 'table')
  return ''
}

// ── Rewrite styles, in-provider model picker & provider swap ─────────────
const ANSWER_STYLES = [
  { key: 'default', label: 'Balanced' },
  { key: 'concise', label: 'Concise' },
  { key: 'table', label: 'Structured table' },
  { key: 'brief', label: 'Technical briefing' },
  { key: 'compare', label: 'Compare sources' },
]

const answerStyleLabel = (key) => ANSWER_STYLES.find(s => s.key === key)?.label || key
const styleOverride = ref('')
const providerOverride = ref('')
const modelOverride = ref('')
const reuseChunkIdsOverride = ref(null)

const rewriteModelsByProvider = ref({})
const rewriteModelsLoading = new Set()

const loadRewriteModels = async (msg) => {
  const pid = msg?.provider || selectedProvider.value
  if (!pid || rewriteModelsByProvider.value[pid] || rewriteModelsLoading.has(pid)) return
  rewriteModelsLoading.add(pid)
  try {
    const { data } = await http.post('/api/ai/models', {}, {
      headers: buildProviderHeaders(pid),
      quiet: true,
      timeout: 15000,
    })
    const records = Array.isArray(data?.records)
      ? data.records.filter(r => !r?.kinds?.length || r.kinds.includes('chat'))
      : (data?.models || []).map(id => ({ id, label: id }))
    rewriteModelsByProvider.value = {
      ...rewriteModelsByProvider.value,
      [pid]: records.slice(0, 8),
    }
  } catch {
    rewriteModelsByProvider.value = { ...rewriteModelsByProvider.value, [pid]: [] }
  } finally {
    rewriteModelsLoading.delete(pid)
  }
}

const rewriteModelsFor = (msg) => {
  const pid = msg?.provider || selectedProvider.value
  const list = rewriteModelsByProvider.value[pid] || []
  return list.length > 1 ? list : []
}

const otherProvidersFor = (msg) => {
  const current = msg?.provider || selectedProvider.value
  return configuredProviders.value.filter(pid => pid && pid !== current)
}

// ── Promote Ask thread to a saved Report (no model call) ─────────────────
const promotingReport = ref(false)

const openSavedReport = () => {
  lastSavedReport.value = null
  emit('switch-tab', 'artifacts')
}

const threadTurns = computed(() => {
  const turns = []
  const msgs = messages.value || []
  for (let i = 0; i < msgs.length; i += 1) {
    const m = msgs[i]
    if (m?.role !== 'assistant' || m.streaming || m.slashCommand || !m.content?.trim()) continue
    let question = ''
    for (let j = i - 1; j >= 0; j -= 1) {
      if (msgs[j]?.role === 'user' && msgs[j]?.content?.trim()) {
        question = msgs[j].content.trim()
        break
      }
    }
    if (!question) continue
    turns.push({
      question,
      answer: m.content.trim(),
      depth: m.depth || null,
      sources: (m.sources || []).map(s => ({
        document_id: s.document_id,
        filename: s.filename || '',
        page_number: Number.isFinite(s.page_number) ? s.page_number : 1,
        text_snippet: s.text_snippet || '',
        similarity_score: typeof s.similarity_score === 'number' ? Math.max(0, Math.min(1, s.similarity_score)) : 0,
        chunk_id: s.chunk_id || null,
        source_format: s.source_format || null,
        sensitivity: s.sensitivity || null,
      })),
    })
  }
  return turns
})

const hasAnswerTurns = computed(() => threadTurns.value.length > 0 && Boolean(collectionStore.currentCollectionId))

const promoteThreadToReport = async () => {
  const cid = collectionStore.currentCollectionId
  if (!cid || !threadTurns.value.length || promotingReport.value) return
  promotingReport.value = true
  try {
    const lastAnswered = [...messages.value].reverse().find(m => m.role === 'assistant' && !m.streaming && m.content)
    const { data } = await http.post(
      `/api/artifacts/from-thread?collection_id=${encodeURIComponent(cid)}`,
      {
        title: activeSessionTitle.value && activeSessionTitle.value !== 'New chat'
          ? activeSessionTitle.value
          : threadTurns.value[0].question.slice(0, 120),
        artifact_type: 'briefing',
        turns: threadTurns.value,
        provider: lastAnswered?.provider || selectedProvider.value || null,
        model: lastAnswered?.aiUsage?.synthesis?.model || null,
      },
    )
    lastSavedReport.value = { id: data?.id || '', title: data?.title || 'Report' }
    ui.notify(`Saved "${data?.title || 'Report'}" in Reports.`, 'success', { duration: 4500 })
  } catch (err) {
    ui.toastError(err, 'Could not save this chat as a report')
  } finally {
    promotingReport.value = false
  }
}

// documentCount is the real "is there anything indexed" signal — CSV/XLSX
// files live entirely in the structured SQL store and produce zero chunks,
// so a chunk count alone would falsely trigger the "no data" banner for
// users whose only sources are tabular. Read from statsStore (previously
// prop-drilled from App).
const documentCount = computed(() => statsStore.documents)

// A job is actively indexing into the current collection. With zero documents
// this softens the "no data" warning into an info banner; with documents it
// annotates that more are landing (retrieval already works mid-ingest).
const indexingActive = computed(() =>
  backgroundJobsStore.allJobs.some(j =>
    (j.status === 'running' || j.status === 'pending') &&
    j.collectionId === collectionStore.currentCollectionId
  )
)

// UI state. The answer in flight and its error live in the chat store, so
// they outlive this view when another tab opens (C2).
const loading = toRef(chatStore.ask, 'loading')

// A screen reader hears when an answer starts and when it has landed. The
// streamed text is not a live region: it would be read a word at a time.
const answerAnnouncement = ref('')
watch(loading, (busy, was) => {
  if (busy) answerAnnouncement.value = 'Working on your question'
  else if (was) {
    const last = messages.value[messages.value.length - 1]
    answerAnnouncement.value = chatStore.ask.error
      ? 'The answer could not be completed'
      : last?.interrupted ? 'The answer was interrupted' : 'Answer ready'
  }
})

// A one-second clock while an answer is in flight, so the status line can
// say how long the current step has taken ("Waiting for Anthropic… · 42 s").
// Silence with a timer reads as work; silence without one reads as a hang.
const clock = ref(Date.now())
let clockTimer = null
watch(loading, (busy) => {
  clearInterval(clockTimer)
  clockTimer = null
  if (busy) {
    clock.value = Date.now()
    clockTimer = setInterval(() => { clock.value = Date.now() }, 1000)
  }
}, { immediate: true })
const STATUS_TIMER_AFTER_S = 5
const streamStatusText = (msg, fallback) => {
  const status = msg.status
  if (!status?.text) return fallback
  const seconds = Math.floor((clock.value - status.since) / 1000)
  return seconds >= STATUS_TIMER_AFTER_S ? `${status.text} · ${seconds} s` : status.text
}
const error = toRef(chatStore.ask, 'error')
const errorDetail = toRef(chatStore.ask, 'errorDetail')
// The unsent question is kept per collection in the store (C2).
const inputMessage = computed({
  get: () => chatStore.getDraft(collectionStore.currentCollectionId),
  set: (text) => chatStore.setDraft(collectionStore.currentCollectionId, text),
})
const messagesEnd = ref(null)
const messagesContainer = ref(null)
const settingsDrawerOpen = ref(false)

// Chat options (persisted)
const topK = ref(parseInt(localStorage.getItem('chat_top_k') || '5'))
// 'auto' picks the keyword/meaning balance per question. New key: the old
// 'chat_search_mode' defaulted to a fixed blend, and a value stored under it
// may just be that default.
const searchMode = ref(localStorage.getItem('chat_match_mode') || 'auto')
const scope = ref(localStorage.getItem('chat_scope') || 'current')
const rerank = ref(localStorage.getItem('chat_rerank') === 'true')
// Answer-cache similarity floor. A stored value is the user's own choice;
// otherwise the slider seeds from the deployment default (GET /api/chat/cache)
// and null hides it when the cache is off.
const storedCacheThreshold = localStorage.getItem('chat_cache_threshold')
const cacheThreshold = ref(storedCacheThreshold != null ? Number(storedCacheThreshold) : 0.9)
let seedingCacheThreshold = false
const seedCacheThreshold = async () => {
  try {
    const { data } = await http.get('/api/chat/cache', { quiet: true })
    seedingCacheThreshold = true
    if (data.enabled === false) cacheThreshold.value = null
    else if (storedCacheThreshold == null && typeof data.threshold === 'number') cacheThreshold.value = data.threshold
    await nextTick()
  } catch {
    // the slider keeps its local value
  } finally {
    seedingCacheThreshold = false
  }
}
// Answer depth. Quick answers in one pass from the retrieved passages (large
// tables stay queryable); Deep search searches your sources and checks what it finds
// first. Quick is the default: time-to-answer is the product's metric, and
// "Go deeper" on any quick answer is one click. A choice saved before R9 is
// 'research', which is read as 'deep'.
const depth = ref(normalizeDepth(localStorage.getItem('chat_depth')) || 'quick')
// Set by "Go deeper" / "Regenerate" for the one turn they trigger.
const depthOverride = ref('')

// Provider state. Chat has no provider or model of its own: it follows the
// one choice made in the top bar (see aiProviders.js). The configured list is
// a ref because it can grow after mount, when server-stored team keys arrive.
const configuredProviders = ref(getConfiguredProviderIds())
const globalProvider = ref(resolveProvider())
const selectedProvider = computed(() => globalProvider.value)
const hasAnyProvider = computed(() => configuredProviders.value.length > 0)

// Re-read the provider state. Called on mount, after team keys arrive, and
// whenever the top-bar picker changes the global provider.
const refreshProviders = () => {
  configuredProviders.value = getConfiguredProviderIds()
  globalProvider.value = resolveProvider()
}

const sendDisabled = computed(() => {
  if (!inputMessage.value.trim() || loading.value) return true
  // Slash commands don't need a provider or indexed content —
  // they read collection metadata directly.
  if (isSlashCommand(inputMessage.value)) return false
  // No model is not a reason to refuse: sendMessage runs the question as a
  // Find search instead, from the button exactly as from Enter. Touch
  // keyboards rely on the button (Enter adds a line there), so a disabled
  // button left them no way to send at all.
  // Only a collection known to be empty: a count that could not be read is
  // not a reason to refuse a question.
  return statsStore.loaded && documentCount.value === 0
})

// Known to have no model (not merely still loading the server's list).
const findsInstead = computed(() => providerStore.serverLoaded && !hasAnyProvider.value)

// True while an SSE streaming message is in-flight (has been added to store but not finalized)
const hasStreamingMessage = computed(() =>
  messages.value.some(m => m.streaming === true)
)

const messages = computed(() => chatStore.getMessages(collectionStore.currentCollectionId))
const sessions = computed(() => chatStore.getSessions(collectionStore.currentCollectionId))
const activeSessionId = computed(() => chatStore.getActiveSessionId(collectionStore.currentCollectionId))
const activeSessionTitle = computed(() => {
  const s = sessions.value.find((x) => x.id === activeSessionId.value)
  return s?.title || 'New chat'
})
const lastAssistantIndex = computed(() => {
  for (let i = messages.value.length - 1; i >= 0; i--) {
    if (messages.value[i].role === 'assistant' && !messages.value[i].slashCommand) return i
  }
  return -1
})

// ── Session library: find, rename, export ────────────────────────────────
const sessionFilter = ref('')
const filteredSessions = computed(() => {
  const q = sessionFilter.value.trim().toLowerCase()
  if (!q) return sessions.value
  return sessions.value.filter((s) =>
    (s.title || '').toLowerCase().includes(q) ||
    (s.messages || []).some((m) => m.role === 'user' && String(m.content || '').toLowerCase().includes(q))
  )
})

const renaming = ref(false)
const renameDraft = ref('')
const renameInputRef = ref(null)
const startRename = () => {
  renameDraft.value = activeSessionTitle.value
  renaming.value = true
  nextTick(() => { renameInputRef.value?.focus(); renameInputRef.value?.select() })
}
const commitRename = () => {
  if (!renaming.value) return
  renaming.value = false
  const title = renameDraft.value.trim()
  if (title && title !== activeSessionTitle.value) {
    chatStore.renameSession(collectionStore.currentCollectionId, activeSessionId.value, title)
  }
}

const exportChat = () => {
  const collectionName = collectionStore.currentCollection?.name || collectionStore.currentCollectionId
  const lines = [`# ${activeSessionTitle.value}`, '', `Collection: ${collectionName}`, `Exported: ${new Date().toLocaleString()}`, '']
  for (const m of messages.value) {
    if (m.streaming) continue
    if (m.role === 'user') lines.push(`## ${m.content}`, '')
    else lines.push(answerWithReferences(m), '')
  }
  const slug = activeSessionTitle.value.toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, '').slice(0, 60) || 'chat'
  const blob = new Blob([lines.join('\n')], { type: 'text/markdown;charset=utf-8' })
  const link = document.createElement('a')
  link.href = URL.createObjectURL(blob)
  link.download = `${slug}.md`
  document.body.appendChild(link)
  link.click()
  link.remove()
  URL.revokeObjectURL(link.href)
}

const formatRelativeTime = (ts) => {
  if (!ts) return ''
  const diff = Date.now() - ts
  const sec = Math.floor(diff / 1000)
  if (sec < 60) return 'just now'
  const min = Math.floor(sec / 60)
  if (min < 60) return `${min}m ago`
  const hr = Math.floor(min / 60)
  if (hr < 24) return `${hr}h ago`
  const day = Math.floor(hr / 24)
  if (day < 7) return `${day}d ago`
  return new Date(ts).toLocaleDateString()
}

const startNewChat = () => {
  chatStore.newSession(collectionStore.currentCollectionId)
}

const switchSession = (sessionId) => {
  chatStore.selectSession(collectionStore.currentCollectionId, sessionId)
  // Close dropdown by blurring active element
  if (document.activeElement instanceof HTMLElement) document.activeElement.blur()
  scrollToBottom()
}

const deleteSession = async (sessionId) => {
  if (await ui.confirm({ title: 'Delete this chat?', message: 'It cannot be brought back.', confirmLabel: 'Delete', danger: true })) {
    chatStore.deleteSession(collectionStore.currentCollectionId, sessionId)
  }
}

// ── Starter questions ────────────────────────────────────────────────────
// Written from the collection's own passages by the fast model (cached
// server-side per corpus version). The generic list is the fallback when no
// model can be reached or the collection has nothing to sample.
// Empty collection: load the bundled fictional sample set so someone can see
// what Clio does before they have documents of their own.
const addingSamples = ref(false)
const trySamples = async () => {
  if (addingSamples.value) return
  addingSamples.value = true
  try {
    const result = await addSampleSources(collectionStore.currentCollectionId)
    ui.sourcesChanged()
    await statsStore.fetchStats()
    const added = result?.documents_processed ?? 4
    ui.notify(`Added ${added} sample sources. Try one of the suggested questions.`, 'success', { duration: 6000 })
  } catch (err) {
    ui.toastError(err, 'Could not add the sample sources')
  } finally {
    addingSamples.value = false
  }
}

const FALLBACK_SUGGESTIONS = [
  'Summarize the key points in these documents',
  'Compare the requirements in these sources and cite any conflicts.',
  'Which deadlines and responsibilities are stated? Cite each source.',
  'What is missing from these documents that I should verify?',
]
// The collection holds exactly the bundled sample set: use its hand-written
// questions instead of asking a model to write some. Checked only when the
// count matches, so an ordinary collection costs no extra request.
// loadStarters waits on the pending check so a sample collection never
// spends a model call on starters it will not show.
const isSampleCollection = ref(false)
let sampleCheck = Promise.resolve(false)
let sampleCheckKey = ''
watch(
  () => [collectionStore.currentCollectionId, documentCount.value],
  ([collectionId, count]) => {
    const key = `${collectionId}|${count}`
    sampleCheckKey = key
    if (count !== SAMPLE_FILES.length) {
      isSampleCollection.value = false
      sampleCheck = Promise.resolve(false)
      return
    }
    sampleCheck = isSampleSet(collectionId).catch(() => false).then((match) => {
      if (sampleCheckKey === key) isSampleCollection.value = match
      return match
    })
  },
  { immediate: true },
)

const starters = ref([])
const startersLoading = ref(false)
let startersKey = ''
const starterList = computed(() => {
  if (isSampleCollection.value) return SAMPLE_QUESTIONS
  return starters.value.length ? starters.value : FALLBACK_SUGGESTIONS
})
const startersKeyNow = () => [
  collectionStore.currentCollectionId,
  documentCount.value,
  selectionStore.active ? selectionStore.currentIds.join(',') : '',
  selectedProvider.value,
].join('|')

const loadStarters = async () => {
  if (!hasAnyProvider.value || documentCount.value === 0 || messages.value.length > 0) return
  if (await sampleCheck) return
  const key = startersKeyNow()
  if (key === startersKey) return
  startersKey = key
  startersLoading.value = true
  try {
    const { data } = await http.post(
      `/api/chat/starters?collection_id=${encodeURIComponent(collectionStore.currentCollectionId)}`,
      {
        provider: getAPIProviderName(selectedProvider.value),
        document_ids: selectionStore.active ? selectionStore.currentIds : null,
      },
      // A slow local model can take well over the 30s default to write these;
      // give it longer, and past that the generic suggestions stand in.
      { headers: buildProviderHeaders(selectedProvider.value), quiet: true, timeout: 90000 },
    )
    if (startersKeyNow() === key) starters.value = Array.isArray(data?.questions) ? data.questions : []
  } catch {
    // The generic suggestions stand in; nothing to surface.
    if (startersKeyNow() === key) starters.value = []
  } finally {
    if (startersKeyNow() === key) startersLoading.value = false
  }
}
watch(
  () => [startersKeyNow(), hasAnyProvider.value, messages.value.length === 0, isSampleCollection.value],
  ([key]) => {
    if (key !== startersKey) starters.value = []
    loadStarters()
  },
  { immediate: true },
)

// Expanded-details state for structured result cards: Set of "msgIdx:srIdx"
const openStructuredDetails = ref(new Set())
const structuredKey = (srIdx, msgIdx) => `${msgIdx}:${srIdx}`
const toggleStructuredDetail = (srIdx, msgIdx) => {
  const key = structuredKey(srIdx, msgIdx)
  const next = new Set(openStructuredDetails.value)
  if (next.has(key)) next.delete(key)
  else next.add(key)
  openStructuredDetails.value = next
}
const isStructuredOpen = (srIdx, msgIdx) =>
  openStructuredDetails.value.has(structuredKey(srIdx, msgIdx))

const isNumeric = (v) => typeof v === 'number' || (typeof v === 'string' && v !== '' && !isNaN(Number(v)))

// Map agent tool names to a renderer label, icon, and primary detail.
const TOOL_META = {
  deep_search:             { label: 'Searching in depth',   icon: Search,   color: 'text-info' },
  // Pre-R9 name of deep_search, still in saved conversations.
  research_documents:      { label: 'Searching in depth',   icon: Search,   color: 'text-info' },
  find_in_documents:       { label: 'Finding exact wording',  icon: Search,   color: 'text-info' },
  search_documents:        { label: 'Searching documents',  icon: Search,   color: 'text-info' },
  get_document_context:    { label: 'Reading document',     icon: BookOpen, color: 'text-info' },
  list_tables:             { label: 'Listing tables',       icon: ListTree, color: 'text-base-content/60' },
  get_table_schema:        { label: 'Inspecting schema',    icon: ListTree, color: 'text-base-content/60' },
  get_table_rows:          { label: 'Reading table rows',   icon: Table2,   color: 'text-success' },
  query_table:             { label: 'SQL query',            icon: Table2,   color: 'text-success' },
  aggregate_table:         { label: 'Aggregating table',    icon: Table2,   color: 'text-success' },
  list_collections:        { label: 'Listing collections',  icon: Database, color: 'text-base-content/60' },
  get_collection_info:     { label: 'Collection info',      icon: Database, color: 'text-base-content/60' },
}

const toolMeta = (name) => TOOL_META[name] || { label: name || 'tool', icon: Wrench, color: 'text-base-content/50' }
const toolIcon = (name) => toolMeta(name).icon
const toolIconClass = (name) => toolMeta(name).color
const toolLabel = (sr) => toolMeta(sr.tool).label
const toolDetail = (sr) => {
  const a = sr.args || {}
    return a.query || a.pattern || a.identifier || a.table || a.filename || a.document_id || ''
}

const formatCell = (v) => {
  if (v == null) return ''
  if (typeof v === 'number') {
    if (!isFinite(v)) return String(v)
    // Large numbers: group with commas and trim to 2 decimals for floats
    if (Number.isInteger(v)) return v.toLocaleString()
    return v.toLocaleString(undefined, { maximumFractionDigits: 4 })
  }
  if (typeof v === 'boolean') return v ? 'true' : 'false'
  if (Array.isArray(v)) return `[${v.length} item${v.length === 1 ? '' : 's'}]`
  if (typeof v === 'object') {
    // Avoid the default "[object Object]" by showing compact JSON, trimmed.
    try {
      const s = JSON.stringify(v)
      return s.length > 200 ? s.slice(0, 200) + '…' : s
    } catch {
      return '[object]'
    }
  }
  const s = String(v)
  return s.length > 200 ? s.slice(0, 200) + '…' : s
}

const providerDisplayName = getProviderDisplayName

const scrollToBottom = async () => {
  await nextTick()
  messagesEnd.value?.scrollIntoView({ behavior: 'smooth' })
}

// ── Streaming auto-scroll ────────────────────────────────────────────────
// A single throttled scroll driven by the deep watch on messages (below):
// per-event scrolling during streaming thrashed layout on every token.
// Auto-scroll is skipped when the user has scrolled up to read.
const NEAR_BOTTOM_PX = 100

const isNearBottom = () => {
  const el = messagesContainer.value
  if (!el) return true
  return el.scrollHeight - el.scrollTop - el.clientHeight <= NEAR_BOTTOM_PX
}

let autoScrollTimer = null
const throttledAutoScroll = () => {
  if (autoScrollTimer) return
  autoScrollTimer = setTimeout(async () => {
    autoScrollTimer = null
    if (!isNearBottom()) return
    await nextTick()
    messagesEnd.value?.scrollIntoView({ behavior: 'auto' })
  }, 100)
}

// ── Copy answer to clipboard ─────────────────────────────────────────────
const copiedMessageIndex = ref(null)
let copyResetTimer = null

const copyMessage = async (msg, index) => {
  if (!msg?.content) return
  // D6: copies on a plain-HTTP host too, or shows the text to copy by hand.
  if (await copyOrShow(answerWithReferences(msg), 'Answer')) {
    copiedMessageIndex.value = index
    if (copyResetTimer) clearTimeout(copyResetTimer)
    copyResetTimer = setTimeout(() => { copiedMessageIndex.value = null }, 1600)
  }
}

const downloadEvidencePacket = async (msg, index) => {
  if (!msg?.content) return
  let question = ''
  for (let i = index - 1; i >= 0; i -= 1) {
    if (messages.value[i]?.role === 'user') {
      question = messages.value[i].content || ''
      break
    }
  }
  const collectionName = collectionStore.currentCollection?.name || collectionStore.currentCollectionId || ''
  const markdown = await buildEvidencePacket({ question, message: msg, collection: collectionName })
  const slug = (question || activeSessionTitle.value || 'evidence')
    .toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, '').slice(0, 48) || 'evidence'
  const blob = new Blob([markdown], { type: 'text/markdown;charset=utf-8' })
  const link = document.createElement('a')
  link.href = URL.createObjectURL(blob)
  link.download = `clio-evidence-${slug}.md`
  document.body.appendChild(link)
  link.click()
  link.remove()
  URL.revokeObjectURL(link.href)
}

const citationStyle = useCitationStyle()
const citedMessageIndex = ref(null)
let citedResetTimer = null

// C6: files dropped on Ask go to the Sources panel, which adds them.
const onFilesOver = (event) => {
  if (Array.from(event.dataTransfer?.types || []).includes('Files')) event.preventDefault()
}
const onFilesDropped = (event) => {
  const files = Array.from(event.dataTransfer?.files || [])
  if (!files.length) return
  event.preventDefault()
  const detail = { files, handled: false }
  window.dispatchEvent(new CustomEvent('clio:files-dropped', { detail }))
  if (!detail.handled) ui.notify('Open the Sources panel, then drop the files on it to add them.', 'info')
}

const FEEDBACK_PROBLEMS = [
  { value: 'wrong_answer', label: 'Wrong answer' },
  { value: 'wrong_citation', label: 'Wrong citation' },
  { value: 'missing_source', label: 'A source is missing' },
]
const feedbackFor = ref(null)
const sendFeedback = async (msg, verdict, problem = null) => {
  try {
    // The question this answers: the user message just before it.
    const msgs = messages.value
    const at = msgs.findIndex(m => m.id === msg.id)
    const question = [...msgs.slice(0, at)].reverse().find(m => m.role === 'user')?.content || null
    await http.post('/api/chat/feedback', {
      verdict, problem, question,
      collection_id: collectionStore.currentCollectionId,
      scope: msg.scope === 'all' ? 'all' : 'current',
      provider: msg.provider || null,
      model: msg.aiUsage?.synthesis?.model || null,
      sources: (msg.sources || []).map(s => ({ document_id: s.document_id, filename: s.filename, page_number: s.page_number })),
    })
    chatStore.setFeedback(collectionStore.currentCollectionId, msg.id, problem || verdict)
    feedbackFor.value = null
  } catch (err) {
    ui.notify(`Your feedback was not saved: ${err?.message || 'the server did not answer'}.`, 'error')
  }
}

const copyWithCitations = async (msg, index) => {
  try {
    const cited = await citeSources(msg.sources || [], citationStyle.value, collectionStore.currentCollectionId, researchApi)
    const { text, html } = answerWithCitations(msg.content, cited)
    // False: it was shown for a manual copy instead, so nothing says "Copied".
    if (!(await copyRich(text, html))) return
    citedMessageIndex.value = index
    if (citedResetTimer) clearTimeout(citedResetTimer)
    citedResetTimer = setTimeout(() => { citedMessageIndex.value = null }, 1600)
  } catch (err) {
    ui.toastError(err, 'Could not build the citations')
  }
}

const savingStaticQaIndex = ref(null)
const savedStaticQaIds = ref(new Set())

const questionForAssistantIndex = (index) => {
  for (let i = index - 1; i >= 0; i -= 1) {
    if (messages.value[i]?.role === 'user' && messages.value[i]?.content?.trim()) {
      return messages.value[i].content.trim()
    }
  }
  return ''
}

const canSaveForStaticExport = (msg, index) => {
  if (!msg?.content || msg.streaming || msg.slashCommand) return false
  if (!collectionStore.currentCollectionId) return false
  if (!questionForAssistantIndex(index)) return false
  return Array.isArray(msg.sources) && msg.sources.some((s) => Boolean(s?.chunk_id))
}

const saveForStaticExport = async (msg, index) => {
  const cid = collectionStore.currentCollectionId
  const question = questionForAssistantIndex(index)
  if (!cid || !question || savingStaticQaIndex.value === index) return

  // Align [Source N] markers 1-to-1 with deduplicated chunk_id citations (max 12).
  const sources = msg.sources || []
  const chunkToNum = new Map()
  const citations = []
  const registerChunk = (chunkId) => {
    if (!chunkId) return null
    if (chunkToNum.has(chunkId)) return chunkToNum.get(chunkId)
    if (citations.length >= 12) return null
    citations.push(chunkId)
    const num = citations.length
    chunkToNum.set(chunkId, num)
    return num
  }

  let answer = String(msg.content || '').trim()
  answer = answer.replace(/\[Source\s+(\d+)\]/gi, (full, rawNum) => {
    const src = sources[Number(rawNum) - 1]
    const mapped = registerChunk(src?.chunk_id)
    return mapped ? `[Source ${mapped}]` : full
  })

  if (!citations.length) {
    for (const s of sources) {
      if (registerChunk(s?.chunk_id) && citations.length >= 3) break
    }
    if (citations.length && !/\[Source\s+\d+\]/i.test(answer)) {
      answer = `${answer} [Source 1]`
    }
  }
  if (!citations.length) return

  const payload = {
    question: question.slice(0, 300),
    answer: answer.slice(0, 4000),
    citations,
  }
  const followups = (msg.relatedQuestions || []).map((q) => String(q || '').trim()).filter(Boolean).slice(0, 4)
  if (followups.length) payload.followups = followups

  savingStaticQaIndex.value = index
  try {
    await http.post(`/api/collections/${encodeURIComponent(cid)}/export/static/answers`, payload)
    const next = new Set(savedStaticQaIds.value)
    next.add(msg.id || index)
    savedStaticQaIds.value = next
    ui.notify('Saved Q&A for static website export. Approve it under Export › For a website.', 'success', { duration: 5000 })
  } catch (err) {
    ui.toastError(err, 'Could not save Q&A for static export')
  } finally {
    savingStaticQaIndex.value = null
  }
}

// A starter or related question is asked the moment it is tapped.
const askQuestion = async (question) => {
  if (loading.value || !question) return
  inputMessage.value = question
  await sendMessage()
}

// Slash command picker state
const slashPickerOpen = ref(false)
const slashPickerRef = ref(null)
const chatInputRef = ref(null)

const toggleSlashPicker = () => {
  slashPickerOpen.value = !slashPickerOpen.value
  if (slashPickerOpen.value) {
    nextTick(() => chatInputRef.value?.focus())
  }
}

// Browsers without `field-sizing: content` (Firefox, older Safari) get the
// same grow-with-the-message behaviour from a measured height.
const autoGrow = () => {
  const ta = chatInputRef.value
  if (!ta || CSS.supports?.('field-sizing', 'content')) return
  ta.style.height = 'auto'
  ta.style.height = `${Math.min(ta.scrollHeight, 224)}px`
}
watch(inputMessage, () => nextTick(autoGrow))

// A local model unloads when idle: start loading it while the question is
// typed, not after it is sent (utils/warmModel.js).
const warmModel = () => warmAnswerModel(selectedProvider.value)

const onInputChange = () => {
  autoGrow()
  warmModel()
  // Open the picker as soon as the input starts with "/" so suggestions
  // appear while the user is typing; close it again if they erase the slash.
  slashPickerOpen.value = inputMessage.value.trimStart().startsWith('/')
}

const onInputBlur = () => {
  // Delay so click/mousedown on picker items still registers.
  setTimeout(() => {
    slashPickerOpen.value = false
  }, 150)
}

// Touch keyboards: Enter inserts a newline and the send button sends — the
// convention on phones, where an accidental send is costlier than a tap.
// Physical keyboards keep Enter-to-send.
const coarsePointer = window.matchMedia('(pointer: coarse)')

const onKeydown = (e) => {
  // Let the picker handle navigation keys first when it's open.
  if (slashPickerOpen.value && slashPickerRef.value?.handleKeydown(e)) return

  if (e.key === 'Enter' && !e.shiftKey) {
    if (coarsePointer.matches) return
    e.preventDefault()
    sendMessage()
  }
}

const onSlashSelect = (cmd) => {
  slashPickerOpen.value = false
  if (cmd === '/compare') {
    inputMessage.value = '/compare '
    nextTick(() => chatInputRef.value?.focus())
    return
  }
  // Auto-run on pick — the metadata commands take no arguments today.
  inputMessage.value = cmd
  sendMessage()
}

const runInlineSlashCommand = async (input) => {
  chatStore.addMessage(collectionStore.currentCollectionId, { role: 'user', content: input })
  await scrollToBottom()

  const result = await runSlashCommand(input, {
    collectionId: collectionStore.currentCollectionId,
    collection: collectionStore.currentCollection,
  })

  chatStore.addAssistantMessage(
    collectionStore.currentCollectionId,
    { role: 'assistant', content: result.content, slashCommand: result.cmd },
    [],
    null,
  )
  await scrollToBottom()
}

// Set by "Regenerate" / "Go deeper" / "Rewrite": the next send bypasses the
// semantic answer cache (and its result replaces the entry).
const forceFresh = ref(false)

// Ask the question behind an answer again — always fresh, optionally at a
// different depth ("Go deeper"), answer style, model, or provider ("Rewrite").
const rerunAnswer = async (index, {
  depth: nextDepth,
  style: nextStyle,
  provider: nextProvider,
  model: nextModel,
  reuseSources = false,
} = {}) => {
  if (loading.value) return
  const msgs = messages.value
  let userIdx = -1
  for (let i = index - 1; i >= 0; i--) {
    if (msgs[i].role === 'user') { userIdx = i; break }
  }
  if (userIdx === -1) return
  const priorChunkIds = reuseSources && scope.value === 'current'
    ? [...new Set((msgs[index]?.sources || []).map(s => s?.chunk_id).filter(Boolean))].slice(0, 25)
    : []
  // The old answer (and anything after it) stays until the new one has
  // arrived, so a failed regenerate loses nothing (C3).
  forceFresh.value = true
  depthOverride.value = nextDepth || ''
  styleOverride.value = nextStyle || ''
  providerOverride.value = nextProvider || ''
  modelOverride.value = nextModel || ''
  reuseChunkIdsOverride.value = priorChunkIds.length ? priorChunkIds : null
  try {
    await sendMessage({
      question: msgs[userIdx].content,
      history: msgs.slice(0, userIdx + 1),
      replaces: msgs.slice(userIdx + 1).map(m => m.id),
      rerun: {
        answerId: msgs[index].id,
        depth: nextDepth || '',
        style: nextStyle || '',
        provider: nextProvider || '',
        model: nextModel || '',
        reuseSources,
      },
    })
  } finally {
    forceFresh.value = false
    depthOverride.value = ''
    styleOverride.value = ''
    providerOverride.value = ''
    modelOverride.value = ''
    reuseChunkIdsOverride.value = null
  }
}

const rewriteWith = (index, opts = {}) => {
  // Close DaisyUI focus-based dropdown before re-running.
  if (document.activeElement instanceof HTMLElement) document.activeElement.blur()
  return rerunAnswer(index, opts)
}

// Retry what failed: the regenerate, or the last question, which stays in
// the thread with no answer under it.
const retryLast = async () => {
  const retry = chatStore.ask.retry
  if (!retry || loading.value) return
  const msgs = messages.value
  if (retry.rerun) {
    const i = msgs.findIndex(m => m.id === retry.rerun.answerId)
    if (i !== -1) {
      return rerunAnswer(i, {
        depth: retry.rerun.depth,
        style: retry.rerun.style,
        provider: retry.rerun.provider,
        model: retry.rerun.model,
        reuseSources: Boolean(retry.rerun.reuseSources),
      })
    }
  }
  const userIdx = msgs.map(m => m.id).lastIndexOf(retry.questionId)
  if (userIdx === -1) return
  await sendMessage({
    question: msgs[userIdx].content,
    history: msgs.slice(0, userIdx + 1),
    replaces: msgs.slice(userIdx + 1).map(m => m.id),
  })
}

// `again` resends a question already in the thread (regenerate, Retry):
// {question, history: the messages up to and including it, replaces: ids
// removed once the new answer has arrived, rerun: the answer regenerated}.
const sendMessage = async (resend = null) => {
  // A button's click handler passes its event here; only a resend counts.
  const again = typeof resend?.question === 'string' ? resend : null
  if (loading.value) return
  if (!again && !inputMessage.value.trim()) return

  const rawContent = again ? again.question : inputMessage.value.trim()
  const compareCmd = !again && isCompareCommand(rawContent)
  const userContent = compareCmd
    ? buildComparePrompt(rawContent, scope.value === 'current' && selectionStore.active ? selectionStore.count : 0)
    : rawContent

  if (!again) inputMessage.value = ''
  error.value = ''
  errorDetail.value = ''
  chatStore.ask.retry = null
  slashPickerOpen.value = false

  // Intercept zero-token slash commands before hitting the LLM — instant.
  if (isSlashCommand(rawContent)) {
    await runInlineSlashCommand(rawContent)
    return
  }

  // No model to answer with: run the question as a search instead, so it
  // still finds the passages rather than being dropped.
  if (!hasAnyProvider.value) {
    // The deployment's own model arrives with the server's provider list;
    // until then "none connected" is not known yet.
    if (!providerStore.serverLoaded) {
      inputMessage.value = rawContent
      error.value = aiText('Still checking which AI models are connected. Try again in a moment.')
      return
    }
    searchStore.setQuery(userContent)
    searchStore.runOnOpen = true
    ui.notify(aiText('No AI model is connected, so here are the matching passages instead.'), 'info')
    emit('switch-tab', 'search')
    return
  }

  const collectionId = collectionStore.currentCollectionId
  if (!again) chatStore.addMessage(collectionId, { role: 'user', content: userContent })
  const history = again ? again.history : messages.value.filter(m => !m.streaming)
  // What Retry resends if this fails: the question stays in the thread.
  const failed = { questionId: history[history.length - 1]?.id, rerun: again?.rerun || null }
  await scrollToBottom()

  loading.value = true

  // Add the in-flight placeholder message immediately so the UI shows it.
  // `stream` binds every later write to this session and this message:
  // the user may open another chat while the answer arrives.
  const stream = chatStore.addStreamingMessage(collectionId)
  await scrollToBottom()

  const activeProvider = providerOverride.value || selectedProvider.value
  const activeDepth = depthOverride.value || (compareCmd ? 'deep' : depth.value)
  const activeStyle = styleOverride.value || (compareCmd ? 'compare' : (defaultStyle.value !== 'default' ? defaultStyle.value : ''))

  try {
    const providerHeaders = { ...buildProviderHeaders(activeProvider) }
    if (modelOverride.value) providerHeaders['X-AI-Model'] = modelOverride.value
    // Pass only role+content to the API (strip UI-only fields like timestamps).
    const apiMessages = history.map(m => ({ role: m.role, content: m.content }))

    const payload = {
      messages: apiMessages,
      provider: getAPIProviderName(activeProvider),
      top_k: topK.value,
      mode: searchMode.value,
      scope: scope.value,
      rerank: rerank.value,
      use_cache: !forceFresh.value && !compareCmd,
      cache_threshold: typeof cacheThreshold.value === 'number' ? cacheThreshold.value : null,
      depth: activeDepth,
      related: true,
      // Selected sources bound the whole turn server-side (retrieval,
      // tool calls, tables, overview, cache). Ids belong to the current
      // collection, so they only travel with scope=current.
      document_ids: scope.value === 'current' && selectionStore.active ? selectionStore.currentIds : null,
    }
    if (activeFocusFilters.value) payload.filters = activeFocusFilters.value
    if (activeStyle && activeStyle !== 'default') payload.answer_style = activeStyle
    if (reuseChunkIdsOverride.value?.length) payload.reuse_chunk_ids = reuseChunkIdsOverride.value

    const controller = new AbortController()
    chatStore.setController(controller)
    const response = await fetch(
      `/api/chat/stream?collection_id=${collectionId}`,
      {
        method: 'POST',
        signal: controller.signal,
        headers: { 'Content-Type': 'application/json', ...providerHeaders },
        body: JSON.stringify(payload),
      }
    )

    if (!response.ok) {
      const errBody = await response.json().catch(() => ({}))
      // A refusal can carry a structured detail whose own `detail` is the sentence.
      if (errBody.detail && typeof errBody.detail === 'object') {
        errBody.detail = errBody.detail.detail || errBody.detail.message || ''
      }
      // 429 = rate limit or daily token budget (shared backend contract:
      // {"detail", "retry_after_seconds"}). This is a raw fetch, so the
      // axios interceptor never sees it — handle it here, in the thread.
      if (response.status === 429) {
        const secs = errBody.retry_after_seconds
        throw new Error(
          errBody.detail ||
          `Rate limit reached — try again in ${secs ? `${secs}s` : 'a moment'}.`
        )
      }
      // D3: a list of field errors, a sign-in that ended, or a proxy's HTML
      // error page each become a sentence, never "HTTP 502".
      if (Array.isArray(errBody.detail)) throw new Error(validationMessage(errBody.detail))
      if (response.status === 401) {
        ui.authRequired = true
        throw new Error('You are signed out. Sign in again to continue.')
      }
      if (!errBody.detail && [502, 503, 504].includes(response.status)) {
        throw new Error(response.status === 503
          ? 'The server is busy or still starting. Retrying is safe.'
          : 'The server or the model did not answer. Retrying is safe.')
      }
      throw new Error(errBody.detail || `The request failed (${response.status}).`)
    }

    const reader = response.body.getReader()
    const decoder = new TextDecoder()
    let buffer = ''

    while (true) {
      const { done, value } = await reader.read()
      if (done) break

      buffer += decoder.decode(value, { stream: true })
      // SSE lines end with \n\n — split and process complete events.
      const parts = buffer.split('\n\n')
      buffer = parts.pop() // last part may be incomplete

      for (const part of parts) {
        const line = part.trim()
        if (!line.startsWith('data:')) continue
        const raw = line.slice(5).trim()
        if (!raw || raw === '[DONE]') continue

        let event
        try { event = JSON.parse(raw) } catch { continue }

        // Scrolling during streaming is handled by the throttled deep watch
        // on messages — no per-event scroll calls here.
        if (event.type === 'tool_start') {
          chatStore.addStreamingToolCall(stream, event.tool, event.args || {})
        } else if (event.type === 'tool_end') {
          chatStore.resolveStreamingToolCall(stream, event.tool, event.result || {})
        } else if (event.type === 'status') {
          chatStore.setStreamingStatus(stream, event)
        } else if (event.type === 'thinking') {
          chatStore.addStreamingThinking(stream, event.text || '')
        } else if (event.type === 'text_delta') {
          chatStore.appendStreamingText(stream, event.delta || '')
        } else if (event.type === 'sources') {
          chatStore.setStreamingSources(stream, event.sources || [])
        } else if (event.type === 'related') {
          chatStore.setStreamingRelated(stream, event.questions || [])
        } else if (event.type === 'done') {
          chatStore.finalizeStreamingMessage(stream, {
            sources: event.sources || [],
            usage: event.usage || {},
            structuredResults: event.structured_results || [],
            cached: event.cached || false,
            cachedQuestion: event.cached_question || '',
            cachedSimilarity: typeof event.cached_similarity === 'number' ? event.cached_similarity : null,
            relatedQuestions: event.related_questions || [],
            answerChecks: event.answer_checks || [],
            uncitedClaims: event.uncited_claims || [],
            searched: event.searched || '',
            depth: event.depth || activeDepth,
            // Provider, scope and style stamp the answer for its provenance line.
            provider: activeProvider,
            scope: scope.value,
            answerStyle: activeStyle,
          })
          if (again?.replaces?.length) chatStore.removeMessages(stream, again.replaces)
        } else if (event.type === 'error') {
          keepPartialOrFail(stream, event.message, failed)
        }
      }
    }

    // The stream ended with neither an answer nor an error: the connection
    // was cut (a proxy or tunnel dropping it, a server restart). Left as it
    // was, the placeholder would say "Thinking…" forever.
    const unfinished = chatStore.getStreamingMessage(stream)
    if (unfinished?.streaming) {
      if (unfinished.content) {
        chatStore.finalizeStreamingMessage(stream, { depth: activeDepth, provider: activeProvider, scope: scope.value, answerStyle: activeStyle })
        setChatError('The connection closed before the answer finished, so it may be cut short. Ask again for the full answer.')
      } else {
        chatStore.removeStreamingMessage(stream)
        setChatError('The connection to the server closed before an answer arrived. A proxy or tunnel may have cut it off, or the server restarted. Try again.', failed)
      }
    }
  } catch (err) {
    if (err?.name === 'AbortError') {
      // The reader stopped: keep whatever prose arrived, drop an empty turn.
      const partial = chatStore.getStreamingMessage(stream)
      if (partial?.content) chatStore.finalizeStreamingMessage(stream, { depth: activeDepth, provider: activeProvider, scope: scope.value, answerStyle: activeStyle })
      else chatStore.removeStreamingMessage(stream)
    } else {
      keepPartialOrFail(stream, err.message, failed)
    }
  } finally {
    chatStore.setController(null)
    loading.value = false
  }
}

// Stop the in-flight answer. Aborting the fetch closes the SSE reader; the
// server notices the dropped connection and stops the provider call.
const stopStreaming = () => {
  chatStore.stopAsking()
}

const formatTokens = (n) => {
  if (!Number.isFinite(n)) return '0'
  if (n >= 10000) return `${(n / 1000).toFixed(0)}k`
  if (n >= 1000) return `${(n / 1000).toFixed(1)}k`
  return String(n)
}

// `retry`, when given, is what the Retry button beside the message resends.
const setChatError = (message, retry = null) => {
  const presented = presentChatError(message)
  error.value = presented.message
  errorDetail.value = presented.detail
  chatStore.ask.retry = retry
}

// A failure while an answer is being written (the provider's rate limit, a
// dropped connection). The paragraphs already on screen used to vanish with
// only the error left; a clean close and Stop both kept them. They are kept
// here too, with the reason, and no Retry: that would answer twice.
const keepPartialOrFail = (stream, message, retry) => {
  const partial = chatStore.getStreamingMessage(stream)
  if (!partial?.content) {
    chatStore.removeStreamingMessage(stream)
    setChatError(message, retry)
    return
  }
  chatStore.finalizeStreamingMessage(stream, { depth: depthOverride.value || depth.value, provider: providerOverride.value || selectedProvider.value, scope: scope.value })
  setChatError(message)
  error.value = `The answer stopped part-way: ${String(error.value || 'the connection failed').replace(/\.$/, '')}. ` +
    'What was written so far is kept above. Ask again for the full answer.'
}

const dismissError = () => {
  error.value = ''
  errorDetail.value = ''
  chatStore.ask.retry = null
}

const clearChat = async () => {
  if (await ui.confirm({ title: 'Clear this chat?', message: 'Its messages cannot be brought back.', confirmLabel: 'Clear', danger: true })) {
    closeReader()
    chatStore.clearMessages(collectionStore.currentCollectionId)
  }
}

// Persist options
watch(topK, (v) => localStorage.setItem('chat_top_k', String(v)))
watch(searchMode, (v) => localStorage.setItem('chat_match_mode', v))
watch(scope, (v) => localStorage.setItem('chat_scope', v))
watch(rerank, (v) => localStorage.setItem('chat_rerank', String(v)))
watch(cacheThreshold, (v) => {
  if (seedingCacheThreshold || typeof v !== 'number') return
  localStorage.setItem('chat_cache_threshold', String(v))
})
onMounted(seedCacheThreshold)
watch(depth, (v) => localStorage.setItem('chat_depth', v))

watch(messages, () => { throttledAutoScroll() }, { deep: true })

const handlePrefill = (e) => {
  const prompt = e?.detail?.prompt
  if (!prompt) return
  inputMessage.value = prompt
  nextTick(() => {
    const ta = document.querySelector('textarea[placeholder*="message" i], textarea')
    if (ta) ta.focus()
  })
}

// Re-resolve providers whenever any surface changes provider config —
// providerStore.version bumps on every write (replaces the old window
// 'clio:provider-changed' event).
watch(() => providerStore.version, refreshProviders)

onMounted(async () => {
  scrollToBottom()
  window.addEventListener('clio:prefill-chat', handlePrefill)
  wideQuery?.addEventListener?.('change', onWideViewportChange)

  // Pick up providers whose key lives on the server (team deployments):
  // they become selectable without the user ever entering a key.
  await providerStore.loadServerProviders()
  refreshProviders()
})

onBeforeUnmount(() => {
  // The answer keeps arriving into the chat store while another tab is open
  // (C2); only Stop ends it.
  window.removeEventListener('clio:prefill-chat', handlePrefill)
  wideQuery?.removeEventListener?.('change', onWideViewportChange)
  clearInterval(clockTimer)
  if (autoScrollTimer) {
    clearTimeout(autoScrollTimer)
    autoScrollTimer = null
  }
})
</script>
