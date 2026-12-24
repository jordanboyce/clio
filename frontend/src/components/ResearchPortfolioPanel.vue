<template>
  <div class="space-y-4" data-testid="research-portfolio-panel">
    <!-- Top control bar: active taxonomy, quick KPIs, synthesis & .clio-pack actions -->
    <div class="rounded-box border border-base-300 bg-base-100 p-3.5 space-y-3">
      <div class="flex flex-wrap items-start justify-between gap-3">
        <div class="min-w-0 space-y-1">
          <div class="flex flex-wrap items-center gap-2">
            <h2 class="text-base font-semibold leading-tight">Research Portfolio &amp; Milestones</h2>
            <span v-if="taxonomy" class="badge badge-outline badge-sm font-mono" data-testid="portfolio-taxonomy-badge">
              {{ taxonomy.name }}
            </span>
          </div>
          <p class="text-xs text-base-content/65">
            Author dual-tier milestones, lock ROI metrics and persona briefs to verified citation spans, and compile ceiling-gated <code>.clio-pack</code> bundles.
          </p>
        </div>
        <div class="flex flex-wrap items-center gap-1.5">
          <button
            v-if="canWrite"
            type="button"
            class="btn btn-xs btn-primary gap-1"
            data-testid="portfolio-new-milestone"
            @click="openMilestoneModal()"
          >
            <Plus :size="13" aria-hidden="true" />New milestone
          </button>
          <button
            v-if="canWrite"
            type="button"
            class="btn btn-xs btn-ghost border border-base-300 gap-1"
            :disabled="busyAction === 'graph'"
            data-testid="portfolio-build-graph"
            @click="runBuildGraph"
          >
            <span v-if="busyAction === 'graph'" class="loading loading-spinner loading-xs" />
            <GitBranch v-else :size="13" aria-hidden="true" />Build graph
          </button>
          <button
            v-if="canWrite"
            type="button"
            class="btn btn-xs btn-ghost border border-base-300 gap-1"
            :disabled="busyAction === 'matrix'"
            data-testid="portfolio-build-matrix"
            @click="runBuildMatrix"
          >
            <span v-if="busyAction === 'matrix'" class="loading loading-spinner loading-xs" />
            <Grid3x3 v-else :size="13" aria-hidden="true" />Build matrix
          </button>
          <button
            v-if="collectionStore.currentCollection"
            type="button"
            class="btn btn-xs btn-outline btn-primary gap-1"
            data-testid="portfolio-export-pack"
            @click="ui.openExport(collectionStore.currentCollection, { mode: 'pack' })"
          >
            <Package :size="13" aria-hidden="true" />Export .clio-pack
          </button>
        </div>
      </div>

      <!-- KPI strip -->
      <div class="grid grid-cols-2 sm:grid-cols-5 gap-2 text-xs">
        <div class="rounded-box bg-base-200/55 px-2.5 py-1.5">
          <div class="text-base-content/55">Milestones</div>
          <div class="font-semibold text-sm tabular-nums" data-testid="kpi-milestones">{{ milestones.length }}</div>
        </div>
        <div class="rounded-box bg-base-200/55 px-2.5 py-1.5">
          <div class="text-base-content/55">Verified briefs</div>
          <div class="font-semibold text-sm tabular-nums" data-testid="kpi-verified-briefs">{{ verifiedBriefCount }}</div>
        </div>
        <div class="rounded-box bg-base-200/55 px-2.5 py-1.5">
          <div class="text-base-content/55">Evolution edges</div>
          <div class="font-semibold text-sm tabular-nums">{{ graphEdges.length }}</div>
        </div>
        <div class="rounded-box bg-base-200/55 px-2.5 py-1.5">
          <div class="text-base-content/55">Pathway gaps</div>
          <div class="font-semibold text-sm tabular-nums text-warning">{{ researchGapCount }}</div>
        </div>
        <div class="rounded-box bg-base-200/55 px-2.5 py-1.5">
          <div class="text-base-content/55">Public sources</div>
          <div class="font-semibold text-sm tabular-nums text-success">{{ publicDocCount }} / {{ documents.length }}</div>
        </div>
      </div>

      <!-- Sub-navigation tabs -->
      <div class="flex flex-wrap items-center justify-between gap-2 pt-1 border-t border-base-300/60">
        <div role="tablist" aria-label="Portfolio views" class="tabs tabs-border tabs-sm">
          <button
            role="tab"
            type="button"
            class="tab"
            :class="{ 'tab-active': subTab === 'milestones' }"
            :aria-selected="subTab === 'milestones'"
            data-testid="subtab-milestones"
            @click="subTab = 'milestones'"
          >Milestones ({{ milestones.length }})</button>
          <button
            role="tab"
            type="button"
            class="tab"
            :class="{ 'tab-active': subTab === 'graph' }"
            :aria-selected="subTab === 'graph'"
            data-testid="subtab-graph"
            @click="subTab = 'graph'"
          >Evolution Graph ({{ graphEdges.length }})</button>
          <button
            role="tab"
            type="button"
            class="tab"
            :class="{ 'tab-active': subTab === 'matrix' }"
            :aria-selected="subTab === 'matrix'"
            data-testid="subtab-matrix"
            @click="subTab = 'matrix'"
          >Capability Matrix ({{ capabilityMatrix.length }})</button>
          <button
            role="tab"
            type="button"
            class="tab"
            :class="{ 'tab-active': subTab === 'tiers' }"
            :aria-selected="subTab === 'tiers'"
            data-testid="subtab-tiers"
            @click="subTab = 'tiers'"
          >Source Access Tiers ({{ documents.length }})</button>
        </div>

        <!-- Instant Persona Toggle (Zero-LLM preview matching Portal UX) -->
        <div v-if="subTab === 'milestones' && personas.length" class="flex items-center gap-1.5 text-xs">
          <span class="text-base-content/60">Persona lens:</span>
          <div class="join" role="group" aria-label="Persona brief lens" data-testid="persona-toggle">
            <button
              v-for="p in personas"
              :key="p.id"
              type="button"
              class="btn btn-xs join-item font-normal"
              :class="activePersona === p.id ? 'btn-primary' : 'btn-ghost border border-base-300'"
              :aria-pressed="activePersona === p.id"
              :data-testid="`persona-btn-${p.id}`"
              @click="activePersona = p.id"
            >{{ p.short_label || p.label }}</button>
          </div>
        </div>
      </div>
    </div>

    <div v-if="loading" class="py-10 text-center">
      <span class="loading loading-spinner loading-md" />
    </div>
    <div v-else-if="loadError" role="alert" class="alert alert-error text-sm">
      <span>{{ loadError }}</span>
      <button type="button" class="btn btn-xs btn-ghost" @click="loadOverview">Retry</button>
    </div>

    <!-- ── Sub-tab 1: Milestones & Transformation Matrix ── -->
    <div v-else-if="subTab === 'milestones'" class="space-y-3" data-testid="portfolio-milestones-view">
      <!-- Matrix filters -->
      <div class="flex flex-wrap items-center gap-2 text-xs">
        <select v-model="filterFunction" class="select select-bordered select-xs" aria-label="Filter by plant function">
          <option value="">All plant functions</option>
          <option v-for="fn in plantFunctions" :key="fn" :value="fn">{{ fn }}</option>
        </select>
        <select v-model="filterPillar" class="select select-bordered select-xs" aria-label="Filter by research pillar">
          <option value="">All research pillars</option>
          <option v-for="p in researchPillars" :key="p.id" :value="p.id">{{ p.label }}</option>
        </select>
        <select v-model="filterHorizon" class="select select-bordered select-xs" aria-label="Filter by horizon">
          <option value="">All horizons</option>
          <option v-for="h in horizons" :key="h.id" :value="h.id">{{ h.label }}</option>
        </select>
        <select v-model="filterStatus" class="select select-bordered select-xs" aria-label="Filter by status">
          <option value="">All statuses</option>
          <option v-for="st in statuses" :key="st" :value="st">{{ st }}</option>
        </select>
        <button
          v-if="filterFunction || filterPillar || filterHorizon || filterStatus"
          type="button"
          class="btn btn-xs btn-ghost"
          @click="clearFilters"
        >Clear filters</button>
      </div>

      <div v-if="!filteredMilestones.length" class="rounded-box border border-dashed border-base-300 bg-base-100/60 p-8 text-center space-y-2">
        <p class="text-sm text-base-content/70">
          {{ milestones.length ? 'No milestones match the active matrix filters.' : 'No research milestones authored in this collection yet.' }}
        </p>
        <button
          v-if="canWrite && !milestones.length"
          type="button"
          class="btn btn-sm btn-primary gap-1"
          @click="openMilestoneModal()"
        >
          <Plus :size="14" aria-hidden="true" />Author your first milestone
        </button>
      </div>

      <div v-else class="grid gap-3">
        <article
          v-for="ms in filteredMilestones"
          :key="ms.milestone_id"
          class="rounded-box border border-base-300 bg-base-100 p-3.5 space-y-2.5"
          :data-testid="`milestone-card-${ms.milestone_id}`"
        >
          <div class="flex flex-wrap items-start justify-between gap-2">
            <div class="min-w-0 space-y-1">
              <div class="flex flex-wrap items-center gap-1.5">
                <span v-if="ms.report_number" class="badge badge-neutral badge-xs font-mono">{{ ms.report_number }}</span>
                <span class="badge badge-xs" :class="tierBadgeClass(ms.access_tier)">{{ ms.access_tier }}</span>
                <span class="badge badge-outline badge-xs">{{ ms.status }}</span>
                <span v-if="ms.trl_level" class="badge badge-ghost badge-xs font-mono">TRL {{ ms.trl_level }}</span>
                <span v-if="ms.fiscal_year" class="badge badge-ghost badge-xs font-mono">FY{{ ms.fiscal_year }}</span>
                <span v-if="ms.consortium_available" class="badge badge-secondary badge-outline badge-xs">Consortium Full Report</span>
              </div>
              <h3 class="font-semibold text-sm leading-snug">{{ ms.title }}</h3>
              <p class="text-xs text-base-content/60">
                <span>{{ ms.plant_function || 'Unassigned function' }}</span>
                · <span>{{ ms.research_pillar || 'Unassigned pillar' }}</span>
                · <span>{{ horizonLabel(ms.transformation_horizon) }}</span>
                <span v-if="ms.utility_partners?.length"> · Partners: {{ ms.utility_partners.join(', ') }}</span>
              </p>
            </div>
            <div v-if="canWrite" class="flex flex-wrap items-center gap-1">
              <button
                type="button"
                class="btn btn-xs btn-ghost border border-base-300"
                @click="openMilestoneModal(ms)"
              >Edit</button>
              <button
                v-if="ms.public_summary && !ms.public_summary_approved"
                type="button"
                class="btn btn-xs btn-success btn-outline"
                :disabled="busyAction === `approve-${ms.milestone_id}`"
                :data-testid="`approve-public-${ms.milestone_id}`"
                @click="approvePublic(ms)"
              >Approve public summary</button>
              <button
                type="button"
                class="btn btn-xs btn-ghost border border-base-300"
                :disabled="busyAction === `synth-${ms.milestone_id}`"
                :data-testid="`synthesize-briefs-${ms.milestone_id}`"
                @click="runSynthesizeBriefs(ms)"
              >
                <span v-if="busyAction === `synth-${ms.milestone_id}`" class="loading loading-spinner loading-xs" />
                Synthesize briefs
              </button>
              <button
                type="button"
                class="btn btn-xs btn-ghost border border-base-300"
                :data-testid="`add-metric-btn-${ms.milestone_id}`"
                @click="toggleMetricForm(ms.milestone_id)"
              >+ Metric</button>
            </div>
          </div>

          <!-- Dual-tier governance summary -->
          <div class="grid sm:grid-cols-2 gap-2 text-xs">
            <div class="rounded-box bg-base-200/45 p-2.5 space-y-1">
              <div class="flex items-center justify-between gap-2">
                <span class="font-medium text-base-content/80">Public Summary</span>
                <span
                  v-if="ms.public_summary_approved"
                  class="badge badge-success badge-xs"
                  :data-testid="`public-approved-badge-${ms.milestone_id}`"
                >Approved</span>
                <span v-else class="badge badge-warning badge-outline badge-xs">Unapproved</span>
              </div>
              <p class="text-base-content/75 leading-relaxed">
                {{ ms.public_summary || 'No public summary authored yet.' }}
              </p>
            </div>
            <div class="rounded-box border border-warning/30 bg-warning/5 p-2.5 space-y-1">
              <div class="flex items-center justify-between gap-2">
                <span class="font-medium text-base-content/80">Internal Tracking (Stripped at PUBLIC_RELEASED)</span>
                <span class="font-mono text-[11px] text-base-content/60">
                  {{ ms.internal_document_ids?.length || 0 }} internal source{{ (ms.internal_document_ids?.length || 0) === 1 ? '' : 's' }}
                </span>
              </div>
              <p class="text-base-content/70 leading-relaxed">
                {{ ms.internal_notes || 'No internal lab notes.' }}
              </p>
            </div>
          </div>

          <!-- Active Persona Brief Card -->
          <div v-if="briefForPersona(ms, activePersona)" class="rounded-box border border-primary/25 bg-primary/5 p-2.5 space-y-1.5" :data-testid="`persona-brief-${ms.milestone_id}`">
            <div class="flex flex-wrap items-center justify-between gap-2">
              <div class="flex flex-wrap items-center gap-1.5 text-xs">
                <span class="font-semibold">{{ briefForPersona(ms, activePersona).headline }}</span>
                <span
                  class="badge badge-xs"
                  :class="briefForPersona(ms, activePersona).verification_status === 'ENGINEER_VERIFIED' ? 'badge-success' : 'badge-warning'"
                >
                  {{ briefForPersona(ms, activePersona).verification_status }}
                </span>
              </div>
              <button
                v-if="canWrite && briefForPersona(ms, activePersona).verification_status !== 'ENGINEER_VERIFIED'"
                type="button"
                class="btn btn-xs btn-success btn-outline"
                :disabled="busyAction === `verify-${briefForPersona(ms, activePersona).brief_id}`"
                :data-testid="`verify-brief-${briefForPersona(ms, activePersona).brief_id}`"
                @click="runVerifyBrief(briefForPersona(ms, activePersona))"
              >Verify brief</button>
            </div>
            <ul v-if="briefForPersona(ms, activePersona).claims?.length" class="space-y-1 text-xs">
              <li
                v-for="claim in briefForPersona(ms, activePersona).claims"
                :key="claim.claim_id"
                class="flex flex-wrap items-baseline gap-1.5"
              >
                <span class="badge badge-xs" :class="trustBadgeMeta(claim.trust_badge).cls">
                  {{ trustBadgeMeta(claim.trust_badge).label }}
                </span>
                <span class="text-base-content/85">{{ claim.text }}</span>
                <span
                  v-for="sid in (claim.citation_span_ids || [])"
                  :key="sid"
                  class="font-mono text-[10px] px-1 rounded bg-base-200 text-base-content/70"
                >{{ sid }}</span>
              </li>
            </ul>
            <p v-else class="text-xs text-base-content/70">{{ briefForPersona(ms, activePersona).summary_markdown }}</p>
          </div>

          <!-- Citation-locked Value Metrics -->
          <div v-if="ms.value_metrics?.length" class="flex flex-wrap gap-2">
            <div
              v-for="met in ms.value_metrics"
              :key="met.metric_id"
              class="rounded-box border border-base-300 bg-base-200/40 px-2.5 py-1.5 text-xs flex items-center gap-2"
            >
              <div>
                <div class="font-semibold">{{ met.value_display }}</div>
                <div class="text-[11px] text-base-content/65">{{ met.label }} · <span class="font-mono">{{ met.citation_span_id }}</span></div>
              </div>
              <span class="badge badge-xs" :class="tierBadgeClass(met.access_tier)">{{ met.access_tier }}</span>
            </div>
          </div>

          <!-- Inline Add Citation-Locked Value Metric Form -->
          <form
            v-if="metricFormFor === ms.milestone_id"
            class="rounded-box border border-base-300 bg-base-200/35 p-3 space-y-2 text-xs"
            @submit.prevent="submitMetric(ms)"
          >
            <div class="font-medium">Add Citation-Locked Value Metric</div>
            <div class="grid sm:grid-cols-3 gap-2">
              <select v-model="metricDraft.metric_category" class="select select-bordered select-xs">
                <option v-for="c in METRIC_CATEGORIES" :key="c.id" :value="c.id">{{ c.label }}</option>
              </select>
              <input v-model="metricDraft.label" required placeholder="Label (e.g. Annual O&M Savings)" class="input input-bordered input-xs" />
              <input v-model="metricDraft.value_display" required placeholder="Display value (e.g. $1.8M/yr)" class="input input-bordered input-xs" />
            </div>
            <div class="grid sm:grid-cols-2 gap-2">
              <select v-model="metricDraft.citation_span_id" required class="select select-bordered select-xs font-mono">
                <option value="" disabled>Select verified citation_span_id…</option>
                <option v-for="sp in citationSpans" :key="sp.citation_id" :value="sp.citation_id">
                  {{ sp.citation_id }} (p.{{ sp.page_number }}) — {{ sp.snippet }}
                </option>
              </select>
              <input v-model="metricDraft.baseline_context" placeholder="Baseline context (optional)" class="input input-bordered input-xs" />
            </div>
            <div class="flex justify-end gap-1.5">
              <button type="button" class="btn btn-xs btn-ghost" @click="metricFormFor = null">Cancel</button>
              <button type="submit" class="btn btn-xs btn-primary" :disabled="!metricDraft.citation_span_id || busyAction === 'metric'">
                Save metric
              </button>
            </div>
          </form>
        </article>
      </div>
    </div>

    <!-- ── Sub-tab 2: Cross-Report Evolution Graph ── -->
    <div v-else-if="subTab === 'graph'" class="space-y-2.5" data-testid="portfolio-graph-view">
      <div v-if="!graphEdges.length" class="rounded-box border border-dashed border-base-300 bg-base-100/60 p-8 text-center text-sm text-base-content/65">
        No milestone dependency or evolution edges yet. Click <strong>Build graph</strong> above to extract cross-report threads.
      </div>
      <div v-else class="overflow-x-auto rounded-box border border-base-300 bg-base-100">
        <table class="table table-xs">
          <thead>
            <tr>
              <th>From Milestone</th>
              <th>Relationship</th>
              <th>To Milestone</th>
              <th>Rationale &amp; Citations</th>
              <th>Tier / Status</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="edge in graphEdges" :key="edge.edge_id">
              <td class="font-medium">{{ milestoneTitle(edge.source_milestone_id) }}</td>
              <td><span class="badge badge-outline badge-xs font-mono">{{ edge.edge_type }}</span></td>
              <td class="font-medium">{{ milestoneTitle(edge.target_milestone_id) }}</td>
              <td class="max-w-md">
                <div>{{ edge.rationale }}</div>
                <div v-if="edge.citation_span_ids?.length" class="flex flex-wrap gap-1 mt-1">
                  <span v-for="sid in edge.citation_span_ids" :key="sid" class="font-mono text-[10px] px-1 rounded bg-base-200">{{ sid }}</span>
                </div>
              </td>
              <td>
                <div class="flex flex-wrap gap-1">
                  <span class="badge badge-xs" :class="tierBadgeClass(edge.access_tier)">{{ edge.access_tier }}</span>
                  <span class="badge badge-ghost badge-xs">{{ edge.verification_status }}</span>
                </div>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>

    <!-- ── Sub-tab 3: Industry "Who's Doing What" Capability Matrix ── -->
    <div v-else-if="subTab === 'matrix'" class="space-y-2.5" data-testid="portfolio-matrix-view">
      <div v-if="!capabilityMatrix.length" class="rounded-box border border-dashed border-base-300 bg-base-100/60 p-8 text-center text-sm text-base-content/65">
        No capability matrix entries yet. Click <strong>Build matrix</strong> above to map plant problems to milestones and detect open pathway gaps.
      </div>
      <div v-else class="overflow-x-auto rounded-box border border-base-300 bg-base-100">
        <table class="table table-xs">
          <thead>
            <tr>
              <th>Plant Problem</th>
              <th>Function / Pillar</th>
              <th>Milestone &amp; Pilot Sites</th>
              <th>Maturity</th>
              <th>Open Gaps</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="entry in capabilityMatrix" :key="entry.entry_id">
              <td class="font-medium">{{ entry.plant_problem }}</td>
              <td class="text-base-content/70">
                <div>{{ entry.plant_function || '—' }}</div>
                <div class="text-[11px]">{{ entry.research_pillar || '—' }}</div>
              </td>
              <td>
                <div v-if="entry.milestone_id" class="font-medium">{{ milestoneTitle(entry.milestone_id) }}</div>
                <div v-else class="text-warning font-medium">No published milestone yet</div>
                <div v-if="entry.pilot_sites?.length" class="text-[11px] text-base-content/65">
                  Pilots: {{ entry.pilot_sites.join(', ') }}
                </div>
              </td>
              <td>
                <span
                  class="badge badge-xs font-mono"
                  :class="entry.maturity_stage === 'RESEARCH_GAP' ? 'badge-warning' : (entry.maturity_stage === 'UTILITY_PILOTED' ? 'badge-success' : 'badge-info')"
                >
                  {{ entry.maturity_stage }}
                </span>
                <span v-if="entry.trl_level" class="ml-1 text-[11px] font-mono">TRL {{ entry.trl_level }}</span>
              </td>
              <td class="max-w-xs">
                <ul v-if="entry.open_gaps?.length" class="list-disc pl-4 space-y-0.5 text-[11px] text-base-content/75">
                  <li v-for="(g, i) in entry.open_gaps" :key="i">{{ g }}</li>
                </ul>
                <span v-else class="text-success text-[11px]">None</span>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>

    <!-- ── Sub-tab 4: Source 5-Tier Access Governance ── -->
    <div v-else-if="subTab === 'tiers'" class="space-y-2.5" data-testid="portfolio-tiers-view">
      <div class="overflow-x-auto rounded-box border border-base-300 bg-base-100">
        <table class="table table-xs">
          <thead>
            <tr>
              <th>Source</th>
              <th>Passages</th>
              <th>Effective Ceiling Tier</th>
              <th v-if="canWrite">Explicit Tier Override</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="doc in documents" :key="doc.document_id">
              <td class="font-medium">
                {{ doc.filename }}
                <span v-if="doc.superseded_by" class="badge badge-warning badge-outline badge-xs ml-1">Superseded</span>
              </td>
              <td class="tabular-nums">{{ doc.num_chunks }}</td>
              <td>
                <span class="badge badge-xs" :class="tierBadgeClass(doc.effective_access_tier)">
                  {{ doc.effective_access_tier }}
                </span>
              </td>
              <td v-if="canWrite">
                <select
                  class="select select-bordered select-xs"
                  :value="doc.access_tier || ''"
                  :disabled="busyAction === `tier-${doc.document_id}`"
                  :aria-label="`Access tier for ${doc.filename}`"
                  :data-testid="`doc-tier-select-${doc.document_id}`"
                  @change="updateDocTier(doc, $event.target.value)"
                >
                  <option value="">Inherit ({{ doc.sensitivity || 'LAB_INTERNAL' }})</option>
                  <option v-for="t in ACCESS_TIERS" :key="t.id" :value="t.id">{{ t.id }}</option>
                </select>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
    </div>

    <!-- ── Dual-Tier ResearchMilestone Composer Modal ── -->
    <dialog :ref="msModal.dialogRef" class="modal" aria-labelledby="ms-modal-title" @close="msModal.onClosed">
      <div class="modal-box max-w-2xl space-y-3">
        <h3 id="ms-modal-title" class="font-semibold text-base">
          {{ editingMilestoneId ? 'Edit Research Milestone' : 'New Dual-Tier Research Milestone' }}
        </h3>
        <form class="space-y-3 text-xs" @submit.prevent="submitMilestone">
          <div class="grid sm:grid-cols-2 gap-2.5">
            <label class="form-control">
              <span class="label-text text-xs mb-1">Title *</span>
              <input v-model="msForm.title" required class="input input-bordered input-sm" placeholder="Automated Operator Rounds Pilot" data-testid="ms-input-title" />
            </label>
            <label class="form-control">
              <span class="label-text text-xs mb-1">Report Number</span>
              <input v-model="msForm.report_number" class="input input-bordered input-sm font-mono" placeholder="INL/RPT-25-78110" data-testid="ms-input-report" />
            </label>
          </div>

          <div class="grid sm:grid-cols-4 gap-2">
            <label class="form-control">
              <span class="label-text text-xs mb-1">Fiscal Year</span>
              <input v-model.number="msForm.fiscal_year" type="number" min="2010" max="2050" class="input input-bordered input-xs" />
            </label>
            <label class="form-control">
              <span class="label-text text-xs mb-1">Status</span>
              <select v-model="msForm.status" class="select select-bordered select-xs">
                <option v-for="st in statuses" :key="st" :value="st">{{ st }}</option>
              </select>
            </label>
            <label class="form-control">
              <span class="label-text text-xs mb-1">TRL (1–9)</span>
              <input v-model.number="msForm.trl_level" type="number" min="1" max="9" class="input input-bordered input-xs" />
            </label>
            <label class="form-control">
              <span class="label-text text-xs mb-1">Access Tier</span>
              <select v-model="msForm.access_tier" class="select select-bordered select-xs" data-testid="ms-input-tier">
                <option v-for="t in ACCESS_TIERS" :key="t.id" :value="t.id">{{ t.id }}</option>
              </select>
            </label>
          </div>

          <div class="grid sm:grid-cols-3 gap-2">
            <label class="form-control">
              <span class="label-text text-xs mb-1">Research Pillar</span>
              <select v-model="msForm.research_pillar" class="select select-bordered select-xs">
                <option value="">None</option>
                <option v-for="p in researchPillars" :key="p.id" :value="p.id">{{ p.label }}</option>
              </select>
            </label>
            <label class="form-control">
              <span class="label-text text-xs mb-1">Plant Function</span>
              <select v-model="msForm.plant_function" class="select select-bordered select-xs">
                <option value="">None</option>
                <option v-for="fn in plantFunctions" :key="fn" :value="fn">{{ fn }}</option>
              </select>
            </label>
            <label class="form-control">
              <span class="label-text text-xs mb-1">Transformation Horizon</span>
              <select v-model="msForm.transformation_horizon" class="select select-bordered select-xs">
                <option value="">None</option>
                <option v-for="h in horizons" :key="h.id" :value="h.id">{{ h.label }}</option>
              </select>
            </label>
          </div>

          <div class="grid sm:grid-cols-2 gap-2">
            <label class="form-control">
              <span class="label-text text-xs mb-1">Utility Partners (comma-separated)</span>
              <input v-model="msForm.utility_partners_text" class="input input-bordered input-xs" placeholder="Constellation Energy, Duke Energy" />
            </label>
            <label class="form-control">
              <span class="label-text text-xs mb-1">PI / Authors (comma-separated)</span>
              <input v-model="msForm.pi_authors_text" class="input input-bordered input-xs" placeholder="Dr. Jane Rivera" />
            </label>
          </div>

          <label class="form-control">
            <span class="label-text text-xs mb-1">Public Summary (requires explicit approval before PUBLIC_RELEASED export)</span>
            <textarea v-model="msForm.public_summary" rows="2" class="textarea textarea-bordered textarea-xs" data-testid="ms-input-public-summary" />
          </label>

          <label class="form-control">
            <span class="label-text text-xs mb-1">Internal Lab Notes (physically stripped on PUBLIC_RELEASED export)</span>
            <textarea v-model="msForm.internal_notes" rows="2" class="textarea textarea-bordered textarea-xs" />
          </label>

          <label class="flex items-center gap-2 cursor-pointer">
            <input v-model="msForm.consortium_available" type="checkbox" class="checkbox checkbox-xs" />
            <span>Show "Full Report Available to Utility Consortium Members" card when internal sources are withheld</span>
          </label>

          <div class="modal-action">
            <button type="button" class="btn btn-sm btn-ghost" @click="msModal.close()">Cancel</button>
            <button type="submit" class="btn btn-sm btn-primary" :disabled="busyAction === 'save-ms'" data-testid="ms-submit">
              <span v-if="busyAction === 'save-ms'" class="loading loading-spinner loading-xs" />
              Save milestone
            </button>
          </div>
        </form>
      </div>
      <form method="dialog" class="modal-backdrop"><button aria-label="Close">close</button></form>
    </dialog>
  </div>
</template>

<script setup>
import { computed, ref, watch } from 'vue'
import { GitBranch, Grid3x3, Package, Plus } from 'lucide-vue-next'
import { ACCESS_TIERS, METRIC_CATEGORIES, portfolioApi, tierBadgeClass, trustBadgeMeta } from '../utils/portfolioApi'
import { useModal } from '../composables/useModal'
import { useCollectionStore } from '../stores/collectionStore'
import { useUiStore } from '../stores/uiStore'

const props = defineProps({
  collectionId: { type: String, required: true },
  canWrite: { type: Boolean, default: false },
})

const collectionStore = useCollectionStore()
const ui = useUiStore()
const msModal = useModal()

const loading = ref(false)
const loadError = ref('')
const busyAction = ref('')
const subTab = ref('milestones')

const taxonomy = ref(null)
const milestones = ref([])
const graphEdges = ref([])
const capabilityMatrix = ref([])
const documents = ref([])
const citationSpans = ref([])

const activePersona = ref('UTILITY_EXECUTIVE')
const filterFunction = ref('')
const filterPillar = ref('')
const filterHorizon = ref('')
const filterStatus = ref('')

const editingMilestoneId = ref(null)
const msForm = ref(emptyMilestoneForm())
const metricFormFor = ref(null)
const metricDraft = ref(emptyMetricDraft())

function emptyMilestoneForm() {
  return {
    title: '',
    report_number: '',
    fiscal_year: new Date().getFullYear(),
    status: 'PUBLISHED',
    transformation_horizon: 'NEAR_TERM',
    research_pillar: '',
    plant_function: '',
    trl_level: 6,
    access_tier: 'PUBLIC_RELEASED',
    utility_partners_text: '',
    pi_authors_text: '',
    public_summary: '',
    internal_notes: '',
    consortium_available: false,
  }
}

function emptyMetricDraft() {
  return {
    metric_category: 'OM_COST_REDUCTION',
    label: '',
    value_display: '',
    citation_span_id: '',
    baseline_context: '',
  }
}

const researchPillars = computed(() => taxonomy.value?.research_pillars || [])
const plantFunctions = computed(() => taxonomy.value?.plant_functions || [])
const horizons = computed(() => taxonomy.value?.transformation_horizons || [])
const statuses = computed(() => taxonomy.value?.milestone_statuses || ['PLANNED', 'IN_PROGRESS', 'PILOTED', 'PUBLISHED'])
const personas = computed(() => taxonomy.value?.personas || [])

const verifiedBriefCount = computed(() =>
  milestones.value.reduce(
    (sum, m) => sum + (m.persona_briefs || []).filter((b) => b.verification_status === 'ENGINEER_VERIFIED').length,
    0,
  ),
)
const researchGapCount = computed(() =>
  capabilityMatrix.value.filter((e) => e.maturity_stage === 'RESEARCH_GAP').length,
)
const publicDocCount = computed(() =>
  documents.value.filter((d) => d.effective_access_tier === 'PUBLIC_RELEASED').length,
)

const filteredMilestones = computed(() => milestones.value.filter((m) => {
  if (filterFunction.value && m.plant_function !== filterFunction.value) return false
  if (filterPillar.value && m.research_pillar !== filterPillar.value) return false
  if (filterHorizon.value && m.transformation_horizon !== filterHorizon.value) return false
  if (filterStatus.value && m.status !== filterStatus.value) return false
  return true
}))

function clearFilters() {
  filterFunction.value = ''
  filterPillar.value = ''
  filterHorizon.value = ''
  filterStatus.value = ''
}

function horizonLabel(id) {
  if (!id) return 'Unassigned horizon'
  const hit = horizons.value.find((h) => h.id === id)
  return hit ? hit.label : id
}

function milestoneTitle(id) {
  const hit = milestones.value.find((m) => m.milestone_id === id)
  return hit ? `${hit.report_number ? `[${hit.report_number}] ` : ''}${hit.title}` : id
}

function briefForPersona(ms, personaId) {
  return (ms.persona_briefs || []).find((b) => b.persona === personaId) || null
}

let reqSeq = 0
async function loadOverview() {
  if (!props.collectionId) return
  const mine = ++reqSeq
  loading.value = true
  loadError.value = ''
  try {
    const data = await portfolioApi.overview(props.collectionId)
    if (mine !== reqSeq) return
    taxonomy.value = data.taxonomy || null
    milestones.value = data.milestones || []
    graphEdges.value = data.graph_edges || []
    capabilityMatrix.value = data.capability_matrix || []
    documents.value = data.documents || []
    citationSpans.value = data.citation_spans || []
    if (personas.value.length && !personas.value.some((p) => p.id === activePersona.value)) {
      activePersona.value = personas.value[0].id
    }
  } catch (err) {
    if (mine !== reqSeq) return
    loadError.value = err?.message || 'Could not load Research Portfolio data.'
  } finally {
    if (mine === reqSeq) loading.value = false
  }
}

function openMilestoneModal(existing = null) {
  if (existing) {
    editingMilestoneId.value = existing.milestone_id
    msForm.value = {
      title: existing.title || '',
      report_number: existing.report_number || '',
      fiscal_year: existing.fiscal_year || new Date().getFullYear(),
      status: existing.status || 'PUBLISHED',
      transformation_horizon: existing.transformation_horizon || '',
      research_pillar: existing.research_pillar || '',
      plant_function: existing.plant_function || '',
      trl_level: existing.trl_level || 6,
      access_tier: existing.access_tier || 'LAB_INTERNAL',
      utility_partners_text: (existing.utility_partners || []).join(', '),
      pi_authors_text: (existing.pi_authors || []).join(', '),
      public_summary: existing.public_summary || '',
      internal_notes: existing.internal_notes || '',
      consortium_available: Boolean(existing.consortium_available),
    }
  } else {
    editingMilestoneId.value = null
    msForm.value = emptyMilestoneForm()
  }
  msModal.open()
}

async function submitMilestone() {
  busyAction.value = 'save-ms'
  try {
    const f = msForm.value
    await portfolioApi.upsertMilestone(props.collectionId, {
      milestone_id: editingMilestoneId.value || undefined,
      title: f.title,
      report_number: f.report_number || null,
      fiscal_year: f.fiscal_year || null,
      status: f.status,
      transformation_horizon: f.transformation_horizon || null,
      research_pillar: f.research_pillar || null,
      plant_function: f.plant_function || null,
      trl_level: f.trl_level || null,
      access_tier: f.access_tier,
      utility_partners: f.utility_partners_text.split(',').map((s) => s.trim()).filter(Boolean),
      pi_authors: f.pi_authors_text.split(',').map((s) => s.trim()).filter(Boolean),
      public_summary: f.public_summary,
      internal_notes: f.internal_notes,
      consortium_available: f.consortium_available,
    })
    msModal.close()
    ui.notify('Milestone saved.', 'success')
    await loadOverview()
  } catch (err) {
    ui.toastError(err, 'Could not save milestone')
  } finally {
    busyAction.value = ''
  }
}

async function approvePublic(ms) {
  busyAction.value = `approve-${ms.milestone_id}`
  try {
    await portfolioApi.approvePublicSummary(props.collectionId, ms.milestone_id)
    ui.notify('Public summary approved for PUBLIC_RELEASED export.', 'success')
    await loadOverview()
  } catch (err) {
    ui.toastError(err, 'Could not approve public summary')
  } finally {
    busyAction.value = ''
  }
}

async function runSynthesizeBriefs(ms) {
  busyAction.value = `synth-${ms.milestone_id}`
  try {
    await portfolioApi.synthesizeBriefs(props.collectionId, ms.milestone_id)
    ui.notify('Persona briefs synthesized (awaiting human verification).', 'success')
    await loadOverview()
  } catch (err) {
    ui.toastError(err, 'Could not synthesize persona briefs')
  } finally {
    busyAction.value = ''
  }
}

async function runVerifyBrief(brief) {
  busyAction.value = `verify-${brief.brief_id}`
  try {
    await portfolioApi.verifyBrief(props.collectionId, brief.brief_id, 'ENGINEER_VERIFIED')
    ui.notify('Persona brief marked ENGINEER_VERIFIED.', 'success')
    await loadOverview()
  } catch (err) {
    ui.toastError(err, 'Could not verify persona brief')
  } finally {
    busyAction.value = ''
  }
}

function toggleMetricForm(milestoneId) {
  metricFormFor.value = metricFormFor.value === milestoneId ? null : milestoneId
  metricDraft.value = emptyMetricDraft()
}

async function submitMetric(ms) {
  busyAction.value = 'metric'
  try {
    await portfolioApi.addValueMetric(props.collectionId, ms.milestone_id, {
      ...metricDraft.value,
      access_tier: ms.access_tier,
      verification_status: 'ENGINEER_VERIFIED',
    })
    metricFormFor.value = null
    ui.notify('Citation-locked value metric added.', 'success')
    await loadOverview()
  } catch (err) {
    ui.toastError(err, 'Could not add value metric')
  } finally {
    busyAction.value = ''
  }
}

async function runBuildGraph() {
  busyAction.value = 'graph'
  try {
    const out = await portfolioApi.buildGraph(props.collectionId)
    ui.notify(`Built evolution graph (${out.count} edges).`, 'success')
    await loadOverview()
  } catch (err) {
    ui.toastError(err, 'Could not build evolution graph')
  } finally {
    busyAction.value = ''
  }
}

async function runBuildMatrix() {
  busyAction.value = 'matrix'
  try {
    const out = await portfolioApi.buildCapabilityMatrix(props.collectionId)
    ui.notify(`Built capability matrix (${out.count} entries).`, 'success')
    await loadOverview()
  } catch (err) {
    ui.toastError(err, 'Could not build capability matrix')
  } finally {
    busyAction.value = ''
  }
}

async function updateDocTier(doc, newTier) {
  busyAction.value = `tier-${doc.document_id}`
  try {
    await portfolioApi.setDocumentAccessTier(props.collectionId, doc.document_id, newTier || null)
    ui.notify(`Updated access tier for ${doc.filename}.`, 'success')
    await loadOverview()
  } catch (err) {
    ui.toastError(err, 'Could not update document access tier')
  } finally {
    busyAction.value = ''
  }
}

watch(() => props.collectionId, () => { loadOverview() }, { immediate: true })
</script>
