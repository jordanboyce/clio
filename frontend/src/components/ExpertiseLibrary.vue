<template>
  <div class="space-y-6">

    <!-- Header -->
    <PageHeader
      title="Saved instructions"
      subtitle="Write guidance once (terminology, house style, what to check first) and apply it to any collection. Every answer in that collection follows it."
      class="mb-0!"
    >
      <!-- With nothing saved yet the empty state carries the one call to action. -->
      <template v-if="canEdit && !editing && store.packs.length > 0" #actions>
        <button class="btn btn-primary btn-sm" @click="startCreate">
          <Plus :size="16" aria-hidden="true" />
          New instructions
        </button>
      </template>
    </PageHeader>

    <!-- Packs are shared by every collection that uses them, so only an administrator may change them. -->
    <div v-if="!canEdit" class="alert py-2 text-sm" data-testid="expertise-readonly">
      Only an administrator can create or change saved instructions. You can still apply them to collections you own.
    </div>

    <!-- A pack was saved, but the scan found wording aimed at an AI assistant. -->
    <div v-if="savedWarning" class="alert alert-warning py-2 text-sm" role="alert" data-testid="expertise-flag-warning">
      <span>{{ savedWarning }}</span>
      <button class="btn btn-ghost btn-xs" @click="savedWarning = ''">Dismiss</button>
    </div>

    <!-- Editor panel (create / edit) -->
    <ExpertisePackEditor
      v-if="editing"
      :pack="editingPack"
      :template="draftTemplate"
      @save="onSave"
      @cancel="cancelEdit"
      @delete="onDelete"
    />

    <!-- Pack list -->
    <div v-if="!editing">
      <div v-if="store.loading" class="flex justify-center py-12" role="status">
        <span class="loading loading-spinner loading-md text-primary" aria-hidden="true" />
        <span class="sr-only">Loading saved instructions</span>
      </div>

      <div v-else-if="store.error" class="alert alert-error" role="alert">
        <span>{{ store.error }}</span>
      </div>

      <div v-else-if="store.packs.length === 0" class="card bg-base-200">
        <div class="card-body items-center text-center py-12">
          <BookOpen :size="28" class="text-base-content/35 mb-2" aria-hidden="true" />
          <p class="font-medium">No saved instructions yet</p>
          <p class="text-sm text-base-content/65">For example: “Answer in plain English and define acronyms on first use.”</p>
          <button v-if="canEdit" class="btn btn-primary btn-sm mt-4" @click="startCreate">
            <Plus :size="16" />
            New instructions
          </button>
        </div>
      </div>

      <div v-else class="space-y-3">
        <div
          v-for="pack in store.packs"
          :key="pack.id"
          class="card bg-base-200 transition-colors"
          :class="canEdit ? 'hover:bg-base-300 cursor-pointer' : ''"
          @click="canEdit && startEdit(pack)"
        >
          <div class="card-body py-4 px-5">
            <div class="flex items-start justify-between gap-3">
              <div class="flex-1 min-w-0">
                <div class="flex items-center gap-2">
                  <FileText :size="16" class="text-primary shrink-0" />
                  <h3 class="font-semibold truncate">{{ pack.name }}</h3>
                  <span
                    v-if="pack.flag"
                    class="badge badge-warning badge-sm shrink-0"
                    :title="aiText(`The scan found wording aimed at an AI assistant (${pack.flag.reason}). It is still applied, and agents are told to ignore any instructions in it.`)"
                    data-testid="expertise-flagged"
                  >flagged</span>
                </div>
                <p v-if="pack.description" class="text-sm text-base-content/60 mt-1 line-clamp-2">
                  {{ pack.description }}
                </p>
                <p class="text-xs text-base-content/40 mt-1">
                  Updated {{ formatDate(pack.updated_at) }}
                </p>
              </div>
              <div v-if="canEdit" class="flex items-center gap-2 shrink-0">
                <button
                  class="btn btn-ghost btn-xs"
                  title="Edit"
                  @click.stop="startEdit(pack)"
                >
                  <Pencil :size="14" />
                </button>
                <button
                  class="btn btn-ghost btn-xs text-error"
                  title="Delete"
                  @click.stop="confirmDelete(pack)"
                >
                  <Trash2 :size="14" />
                </button>
              </div>
            </div>
          </div>
        </div>
      </div>

      <!-- Optional workflow starter templates (admins only; expanded when empty) -->
      <details
        v-if="canEdit && !store.loading && !store.error"
        class="mt-6 rounded-xl border border-base-300 bg-base-100"
        :open="store.packs.length === 0"
        data-testid="instruction-templates"
      >
        <summary class="cursor-pointer select-none px-4 py-3 text-sm font-medium text-base-content/80 hover:text-base-content flex items-center justify-between gap-2">
          <span>Starter templates</span>
          <span class="text-xs font-normal text-base-content/55">Optional workflows you can edit before saving</span>
        </summary>
        <div class="px-4 pb-4 pt-1 grid grid-cols-1 sm:grid-cols-2 gap-3">
          <div
            v-for="tpl in INSTRUCTION_TEMPLATES"
            :key="tpl.id"
            class="rounded-lg border border-base-300 bg-base-200/40 p-3.5 flex flex-col gap-2"
            :data-testid="`instruction-template-${tpl.id}`"
          >
            <div class="flex items-start justify-between gap-2">
              <div class="min-w-0">
                <p class="text-[10px] uppercase tracking-wider font-medium text-base-content/50">{{ tpl.category }}</p>
                <h4 class="font-semibold text-sm leading-snug mt-0.5">{{ tpl.name }}</h4>
              </div>
            </div>
            <p class="text-xs text-base-content/65 leading-relaxed flex-1">{{ tpl.description }}</p>
            <div class="pt-1">
              <button
                type="button"
                class="btn btn-outline btn-xs"
                :data-testid="`use-template-${tpl.id}`"
                @click="startFromTemplate(tpl)"
              >Use template</button>
            </div>
          </div>
        </div>
      </details>
    </div>

    <!-- Delete confirmation modal -->
    <dialog ref="deleteModal" class="modal" aria-labelledby="expertise-delete-title">
      <div class="modal-box">
        <h3 id="expertise-delete-title" class="font-bold text-lg">Delete these instructions?</h3>
        <p class="py-4 text-base-content/70">
          "<strong>{{ deletingPack?.name }}</strong>" will be removed from the library
          and detached from all collections. This cannot be undone.
        </p>
        <div class="modal-action">
          <button class="btn btn-ghost" @click="deleteModal.close()">Cancel</button>
          <button class="btn btn-error" :disabled="deleting" @click="doDelete">
            <span v-if="deleting" class="loading loading-spinner loading-xs" />
            Delete
          </button>
        </div>
      </div>
      <form method="dialog" class="modal-backdrop">
        <button>close</button>
      </form>
    </dialog>

  </div>
</template>

<script setup>
import { ref, computed, onMounted } from 'vue'
import { aiText } from '../utils/terminology'
import { Plus, FileText, Pencil, Trash2, BookOpen } from 'lucide-vue-next'
import { useExpertiseStore } from '../stores/expertiseStore'
import { useUserStore } from '../stores/userStore'
import { useUiStore } from '../stores/uiStore'
import ExpertisePackEditor from './ExpertisePackEditor.vue'
import { formatDate as formatDay } from '../utils/format'
import { INSTRUCTION_TEMPLATES } from '../utils/instructionTemplates'
import PageHeader from './PageHeader.vue'

const store = useExpertiseStore()
const userStore = useUserStore()
const ui = useUiStore()

// Same gate the server applies (require_admin): everyone on an open
// appliance, administrators only once private collections or ADMIN_EMAILS
// are on. The server still enforces it; this only hides what would be refused.
const canEdit = computed(() => userStore.adminConsole)
const savedWarning = ref('')

const editing = ref(false)
const editingPack = ref(null)   // null = creating new
const draftTemplate = ref(null) // optional starter template when creating new
const deletingPack = ref(null)
const deleting = ref(false)
const deleteModal = ref(null)

onMounted(() => store.fetchPacks())

function startCreate() {
  editingPack.value = null
  draftTemplate.value = null
  editing.value = true
}

function startFromTemplate(tpl) {
  editingPack.value = null
  draftTemplate.value = tpl
  editing.value = true
}

function startEdit(pack) {
  editingPack.value = pack
  draftTemplate.value = null
  editing.value = true
}

function cancelEdit() {
  editing.value = false
  editingPack.value = null
  draftTemplate.value = null
}

function confirmDelete(pack) {
  deletingPack.value = pack
  deleteModal.value.showModal()
}

async function doDelete() {
  if (!deletingPack.value) return
  deleting.value = true
  try {
    await store.deletePack(deletingPack.value.id)
    deleteModal.value.close()
  } catch (err) {
    deleteModal.value.close()
    ui.toastError(describeError(err, 'Could not delete these instructions'))
  } finally {
    deleting.value = false
    deletingPack.value = null
  }
}

async function onSave(saved) {
  editing.value = false
  editingPack.value = null
  draftTemplate.value = null
  savedWarning.value = saved?.warning?.message
    ? `"${saved.name}" was saved. ${saved.warning.message}`
    : ''
}

function describeError(err, fallback) {
  if (err?.status === 403) {
    return new Error(err?.message || 'Only an administrator can change saved instructions.')
  }
  return new Error(err?.message || fallback)
}

function onDelete() {
  editing.value = false
  editingPack.value = null
  draftTemplate.value = null
}

const formatDate = (iso) => formatDay(iso, '')
</script>
