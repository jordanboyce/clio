<template>
  <div class="space-y-6">

    <PageHeader
      title="Tasks & skills"
      subtitle="What this collection is for: the tasks its material supports and the skills they draw on, each citing the sources that govern or teach it. They travel with the collection — a copy or bundle keeps every one whose sources come along."
      class="mb-0!"
    >
      <template #actions>
        <button
          v-if="canEdit"
          class="btn btn-primary btn-sm"
          @click="startSkillForm()"
        >
          <Plus :size="16" aria-hidden="true" />
          New skill
        </button>
      </template>
    </PageHeader>

    <div v-if="store.loading" class="flex justify-center py-12" role="status">
      <span class="loading loading-spinner loading-md text-primary" aria-hidden="true" />
      <span class="sr-only">Loading tasks and skills</span>
    </div>
    <div v-else-if="store.error" class="alert alert-error" role="alert">
      <span>{{ store.error }}</span>
    </div>

    <template v-else>
      <!-- ══ Skills ══ -->
      <section aria-labelledby="tasks-skills-heading">
        <div class="flex items-center justify-between gap-3 mb-3">
          <h2 id="tasks-skills-heading" class="text-sm font-semibold uppercase tracking-wider text-base-content/60">
            Skills
          </h2>
          <span class="text-xs text-base-content/45">{{ store.skills.length }} in this collection</span>
        </div>
        <div v-if="store.skills.length === 0" class="text-sm text-base-content/55 mb-2">
          No skills named yet. A skill is a capability the material teaches — “rigging”, “torque control” — citing the
          sources that define it.
        </div>
        <div v-else class="flex flex-wrap gap-2">
          <div
            v-for="skill in store.skills"
            :key="skill.id"
            class="card bg-base-200 px-4 py-2.5 flex items-center gap-2"
            data-testid="task-skill"
          >
            <span class="font-medium text-sm">{{ skill.name }}</span>
            <span v-if="skill.documents.length" class="text-xs text-base-content/50">
              {{ skill.documents.length }} source{{ skill.documents.length === 1 ? '' : 's' }}
            </span>
            <button
              v-if="canEdit"
              class="btn btn-ghost btn-xs"
              :aria-label="`Edit skill ${skill.name}`"
              @click="startSkillForm(skill)"
            ><Pencil :size="13" /></button>
            <button
              v-if="canEdit"
              class="btn btn-ghost btn-xs text-error"
              :aria-label="`Delete skill ${skill.name}`"
              title="Tasks that use it keep working without it"
              @click="deleteSkill(skill)"
            ><Trash2 :size="13" /></button>
          </div>
        </div>
      </section>

      <!-- ══ Tasks ══ -->
      <section aria-labelledby="tasks-tasks-heading">
        <div class="flex items-center justify-between gap-3 mb-3">
          <h2 id="tasks-tasks-heading" class="text-sm font-semibold uppercase tracking-wider text-base-content/60">
            Tasks
          </h2>
          <button v-if="canEdit" class="btn btn-ghost btn-xs" @click="startTaskForm()">
            <Plus :size="13" aria-hidden="true" />
            New task
          </button>
        </div>
        <div v-if="store.tasks.length === 0" class="card bg-base-200">
          <div class="card-body items-center text-center py-10">
            <ListChecks :size="26" class="text-base-content/35 mb-2" aria-hidden="true" />
            <p class="font-medium">No tasks yet</p>
            <p class="text-sm text-base-content/65">
              A task is a unit of work this collection supports — an outage evolution, a craft procedure — citing the
              sources that govern it.
            </p>
            <button v-if="canEdit" class="btn btn-primary btn-sm mt-4" @click="startTaskForm()">
              <Plus :size="16" aria-hidden="true" />
              New task
            </button>
          </div>
        </div>
        <div v-else class="space-y-2.5">
          <div v-for="task in store.tasks" :key="task.id" class="card bg-base-200" data-testid="task-card">
            <div class="card-body py-4 px-5">
              <div class="flex items-start justify-between gap-3">
                <div class="flex-1 min-w-0">
                  <h3 class="font-semibold truncate">{{ task.name }}</h3>
                  <p v-if="task.description" class="text-sm text-base-content/65 mt-1">{{ task.description }}</p>
                  <div class="flex flex-wrap gap-1.5 mt-2">
                    <span
                      v-for="skill in task.skills"
                      :key="skill.id"
                      class="badge badge-sm badge-neutral/80 font-normal"
                      :title="skill.name ? undefined : 'This skill was removed'"
                    >{{ skill.name || 'removed skill' }}</span>
                    <span
                      v-for="doc in task.documents"
                      :key="doc.document_id"
                      class="badge badge-sm badge-ghost font-normal border border-base-300"
                      :title="`Cited source: ${doc.filename}`"
                    >{{ doc.filename }}</span>
                  </div>
                </div>
                <div v-if="canEdit" class="flex items-center gap-1 shrink-0">
                  <button class="btn btn-ghost btn-xs" :aria-label="`Edit task ${task.name}`" @click="startTaskForm(task)">
                    <Pencil :size="14" />
                  </button>
                  <button class="btn btn-ghost btn-xs text-error" :aria-label="`Delete task ${task.name}`" @click="deleteTask(task)">
                    <Trash2 :size="14" />
                  </button>
                </div>
              </div>
            </div>
          </div>
        </div>
      </section>
    </template>

    <!-- ══ Skill form ══ -->
    <dialog v-if="skillForm.open" class="modal modal-open" aria-labelledby="task-skill-title" @close="skillForm.open = false">
      <div class="modal-box max-w-md">
        <h3 id="task-skill-title" class="font-bold text-lg">{{ skillForm.id ? 'Edit skill' : 'New skill' }}</h3>
        <div class="space-y-3 mt-4">
          <label class="block">
            <span class="text-sm font-medium">Name</span>
            <input v-model="skillForm.name" class="input input-bordered input-sm w-full mt-1" placeholder="Torque control" />
          </label>
          <label class="block">
            <span class="text-sm font-medium">What it covers</span>
            <textarea v-model="skillForm.description" rows="2" class="textarea textarea-bordered textarea-sm w-full mt-1"
              placeholder="What someone with this skill can do, and how it is judged"></textarea>
          </label>
          <p class="text-xs font-medium">Sources that teach or define it</p>
          <SourcePicker v-model="skillForm.documents" :documents="documents" :loading="docsLoading" />
        </div>
        <p v-if="formError" class="text-error text-sm mt-3" role="alert">{{ formError }}</p>
        <div class="modal-action">
          <button class="btn btn-ghost btn-sm" @click="skillForm.open = false">Cancel</button>
          <button class="btn btn-primary btn-sm" :disabled="saving" @click="saveSkill">
            <span v-if="saving" class="loading loading-spinner loading-xs" aria-hidden="true" />
            Save
          </button>
        </div>
      </div>
      <form method="dialog" class="modal-backdrop"><button aria-label="Close">close</button></form>
    </dialog>

    <!-- ══ Task form ══ -->
    <dialog v-if="taskForm.open" class="modal modal-open" aria-labelledby="task-form-title" @close="taskForm.open = false">
      <div class="modal-box max-w-md">
        <h3 id="task-form-title" class="font-bold text-lg">{{ taskForm.id ? 'Edit task' : 'New task' }}</h3>
        <div class="space-y-3 mt-4">
          <label class="block">
            <span class="text-sm font-medium">Name</span>
            <input v-model="taskForm.name" class="input input-bordered input-sm w-full mt-1" placeholder="Replace pump seal" />
          </label>
          <label class="block">
            <span class="text-sm font-medium">What it involves</span>
            <textarea v-model="taskForm.description" rows="2" class="textarea textarea-bordered textarea-sm w-full mt-1"
              placeholder="The unit of work, in a sentence"></textarea>
          </label>
          <div>
            <p class="text-xs font-medium mb-1">Skills it draws on</p>
            <div class="flex flex-wrap gap-1.5">
              <button
                v-for="skill in store.skills"
                :key="skill.id"
                type="button"
                class="badge badge-sm cursor-pointer"
                :class="taskForm.skills.includes(skill.id) ? 'badge-neutral' : 'badge-ghost border border-base-300'"
                :aria-pressed="taskForm.skills.includes(skill.id)"
                @click="toggleSkill(skill.id)"
              >{{ skill.name }}</button>
            </div>
          </div>
          <p class="text-xs font-medium">Sources that govern it</p>
          <SourcePicker v-model="taskForm.documents" :documents="documents" :loading="docsLoading" />
        </div>
        <p v-if="formError" class="text-error text-sm mt-3" role="alert">{{ formError }}</p>
        <div class="modal-action">
          <button class="btn btn-ghost btn-sm" @click="taskForm.open = false">Cancel</button>
          <button class="btn btn-primary btn-sm" :disabled="saving" @click="saveTask">
            <span v-if="saving" class="loading loading-spinner loading-xs" aria-hidden="true" />
            Save
          </button>
        </div>
      </div>
      <form method="dialog" class="modal-backdrop"><button aria-label="Close">close</button></form>
    </dialog>
  </div>
</template>

<script setup>
import { computed, onMounted, ref, watch } from 'vue'
import { ListChecks, Pencil, Plus, Trash2 } from 'lucide-vue-next'
import http from '../utils/http'
import PageHeader from './PageHeader.vue'
import SourcePicker from './SourcePicker.vue'
import { useCollectionStore } from '../stores/collectionStore'
import { useTasksStore } from '../stores/tasksStore'

const collectionStore = useCollectionStore()
const store = useTasksStore()

const canEdit = computed(() => collectionStore.canEditCurrent)
const collectionId = computed(() => collectionStore.currentCollectionId)

// The documents a task or skill can cite: the collection's own sources.
const documents = ref([])
const docsLoading = ref(false)
async function loadDocuments() {
  if (!collectionId.value) return
  docsLoading.value = true
  try {
    const { data } = await http.get('/documents', {
      params: { collection_id: collectionId.value, limit: 200 },
    })
    documents.value = (data.documents || []).map(d => ({ document_id: d.document_id, filename: d.filename }))
  } catch { /* the picker shows what it could read */ } finally {
    docsLoading.value = false
  }
}

const skillForm = ref({ open: false, id: null, name: '', description: '', documents: [] })
const taskForm = ref({ open: false, id: null, name: '', description: '', documents: [], skills: [] })
const formError = ref('')
const saving = ref(false)

function startSkillForm(skill = null) {
  formError.value = ''
  skillForm.value = skill
    ? { open: true, id: skill.id, name: skill.name, description: skill.description || '',
        documents: skill.documents.map(d => d.document_id) }
    : { open: true, id: null, name: '', description: '', documents: [] }
}

function startTaskForm(task = null) {
  formError.value = ''
  taskForm.value = task
    ? { open: true, id: task.id, name: task.name, description: task.description || '',
        documents: task.documents.map(d => d.document_id), skills: (task.skills || []).map(s => s.id) }
    : { open: true, id: null, name: '', description: '', documents: [], skills: [] }
}

function toggleSkill(id) {
  const list = taskForm.value.skills
  taskForm.value.skills = list.includes(id) ? list.filter(s => s !== id) : [...list, id]
}

function cited(ids) {
  return documents.value.filter(d => ids.includes(d.document_id))
}

async function saveSkill() {
  const form = skillForm.value
  if (!form.name.trim()) { formError.value = 'A skill needs a name.'; return }
  saving.value = true
  formError.value = ''
  try {
    const body = { name: form.name.trim(), description: form.description.trim(), documents: cited(form.documents) }
    if (form.id) await store.updateSkill(collectionId.value, form.id, body)
    else await store.createSkill(collectionId.value, body)
    form.open = false
  } catch (err) {
    formError.value = err?.response?.data?.detail || err?.message || 'The skill was not saved.'
  } finally {
    saving.value = false
  }
}

async function saveTask() {
  const form = taskForm.value
  if (!form.name.trim()) { formError.value = 'A task needs a name.'; return }
  saving.value = true
  formError.value = ''
  try {
    const body = { name: form.name.trim(), description: form.description.trim(),
                   documents: cited(form.documents), skills: form.skills }
    if (form.id) await store.updateTask(collectionId.value, form.id, body)
    else await store.createTask(collectionId.value, body)
    form.open = false
  } catch (err) {
    formError.value = err?.response?.data?.detail || err?.message || 'The task was not saved.'
  } finally {
    saving.value = false
  }
}

async function deleteSkill(skill) {
  if (!window.confirm(`Delete the skill “${skill.name}”? Tasks that use it keep working without it.`)) return
  try {
    await store.deleteSkill(collectionId.value, skill.id)
  } catch (err) {
    formError.value = err?.message || 'The skill was not deleted.'
  }
}

async function deleteTask(task) {
  if (!window.confirm(`Delete the task “${task.name}”?`)) return
  try {
    await store.deleteTask(collectionId.value, task.id)
  } catch (err) {
    formError.value = err?.message || 'The task was not deleted.'
  }
}

watch(collectionId, () => { store.load(collectionId.value); loadDocuments() })
onMounted(() => {
  store.load(collectionId.value)
  loadDocuments()
})
</script>
