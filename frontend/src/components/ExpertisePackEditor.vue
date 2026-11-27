<template>
  <div class="card bg-base-200">
    <div class="card-body space-y-4">

      <!-- Editor header -->
      <div class="flex items-center justify-between gap-2">
        <h3 class="card-title text-base">
          {{ isNew ? 'New instructions' : 'Edit instructions' }}
        </h3>
        <button class="btn btn-ghost btn-sm" @click="$emit('cancel')">
          <X :size="16" />
        </button>
      </div>

      <!-- Name -->
      <div class="form-control">
        <label class="label pb-1">
          <span class="label-text font-medium">Name <span class="text-error">*</span></span>
        </label>
        <input
          v-model="form.name"
          type="text"
          placeholder="e.g. Conservative Income Policy"
          class="input input-bordered w-full"
          :class="{ 'input-error': errors.name }"
          @input="errors.name = ''"
        />
        <label v-if="errors.name" class="label pt-1">
          <span class="label-text-alt text-error">{{ errors.name }}</span>
        </label>
      </div>

      <!-- Description -->
      <div class="form-control">
        <label class="label pb-1">
          <span class="label-text font-medium">Description</span>
          <span class="label-text-alt text-base-content/50">optional — shown in the library list</span>
        </label>
        <input
          v-model="form.description"
          type="text"
          placeholder="One line on when to use these instructions"
          class="input input-bordered w-full"
        />
      </div>

      <!-- Body -->
      <div class="form-control">
        <label class="label pb-1">
          <span class="label-text font-medium">Guidance body <span class="text-error">*</span></span>
          <span class="label-text-alt text-base-content/50">Markdown — given to the AI as background, labelled as written by an admin</span>
        </label>
        <textarea
          v-model="form.body"
          class="textarea textarea-bordered font-mono text-sm leading-relaxed w-full resize-y"
          :class="{ 'textarea-error': errors.body }"
          rows="14"
          placeholder="Write domain guidance, terminology, or analysis frameworks here.

Example:
## Literature Review Method
- Prefer primary sources over summaries; cite page numbers
- 'RCT' = randomized controlled trial; flag studies with n < 30
- When findings conflict, present both and note the stronger evidence
- Always distinguish correlation from causation in conclusions"
          @input="errors.body = ''"
        />
        <label v-if="errors.body" class="label pt-1">
          <span class="label-text-alt text-error">{{ errors.body }}</span>
        </label>
      </div>

      <!-- Character count hint -->
      <p class="text-xs text-base-content/40 -mt-2">
        {{ form.body.length.toLocaleString() }} characters
        <span v-if="form.body.length > 8000" class="text-warning ml-1">
          · shorter instructions leave more room for your sources
        </span>
      </p>

      <!-- Actions -->
      <div class="flex items-center justify-between pt-2">
        <div>
          <button
            v-if="!isNew"
            class="btn btn-ghost btn-sm text-error"
            :disabled="saving"
            @click="handleDelete"
          >
            <Trash2 :size="14" />
            Delete
          </button>
        </div>
        <div class="flex gap-2">
          <button class="btn btn-ghost btn-sm" :disabled="saving" @click="$emit('cancel')">
            Cancel
          </button>
          <button class="btn btn-primary btn-sm" :disabled="saving" @click="handleSave">
            <span v-if="saving" class="loading loading-spinner loading-xs" />
            <Save v-else :size="14" />
            {{ isNew ? 'Create Pack' : 'Save Changes' }}
          </button>
        </div>
      </div>

      <!-- Inline error -->
      <div v-if="saveError" class="alert alert-error py-2 text-sm">
        {{ saveError }}
      </div>

    </div>
  </div>
</template>

<script setup>
import { ref, computed, watch } from 'vue'
import { X, Save, Trash2 } from 'lucide-vue-next'
import { useExpertiseStore } from '../stores/expertiseStore'
import { useUiStore } from '../stores/uiStore'

const props = defineProps({
  pack: {
    type: Object,
    default: null,   // null = creating new
  },
})

const emit = defineEmits(['save', 'cancel', 'delete'])

const store = useExpertiseStore()

const isNew = computed(() => !props.pack)

const form = ref({
  name: props.pack?.name ?? '',
  description: props.pack?.description ?? '',
  body: props.pack?.body ?? '',
})

const errors = ref({ name: '', body: '' })
const saving = ref(false)
const saveError = ref('')

// Keep form in sync if parent swaps the pack prop
watch(() => props.pack, (p) => {
  form.value = {
    name: p?.name ?? '',
    description: p?.description ?? '',
    body: p?.body ?? '',
  }
  errors.value = { name: '', body: '' }
  saveError.value = ''
})

// 403 means the server's admin gate refused: say so plainly rather than
// showing a bare "Request failed with status code 403".
function failureMessage(err, fallback) {
  if (err?.status === 403) {
    return err?.message || 'Only an administrator can change saved instructions.'
  }
  return err?.message || fallback
}

function validate() {
  let ok = true
  if (!form.value.name.trim()) {
    errors.value.name = 'Name is required'
    ok = false
  }
  if (!form.value.body.trim()) {
    errors.value.body = 'Guidance body is required'
    ok = false
  }
  return ok
}

async function handleSave() {
  if (!validate()) return
  saving.value = true
  saveError.value = ''
  try {
    const payload = {
      name: form.value.name.trim(),
      description: form.value.description.trim() || null,
      body: form.value.body.trim(),
    }
    const saved = isNew.value
      ? await store.createPack(payload)
      : await store.updatePack(props.pack.id, payload)
    emit('save', saved)
  } catch (err) {
    saveError.value = failureMessage(err, 'Save failed')
  } finally {
    saving.value = false
  }
}

async function handleDelete() {
  if (!props.pack) return
  // The list's own delete asks first; this button, beside Cancel and Save, did not.
  const sure = await useUiStore().confirm({
    title: `Delete "${props.pack.name || 'these instructions'}"?`,
    message: 'They are removed from every collection they are applied to. This cannot be undone.',
    confirmLabel: 'Delete',
    danger: true,
  })
  if (!sure) return
  saving.value = true
  saveError.value = ''
  try {
    await store.deletePack(props.pack.id)
    emit('delete')
  } catch (err) {
    saveError.value = failureMessage(err, 'Delete failed')
  } finally {
    saving.value = false
  }
}
</script>
