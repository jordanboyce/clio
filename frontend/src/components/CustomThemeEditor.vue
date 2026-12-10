<template>
  <div
    class="mt-4 rounded-xl border border-base-300 bg-base-200/40 p-4 sm:p-5"
    data-testid="custom-theme-editor"
  >
    <!-- Header -->
    <div class="flex items-center justify-between gap-3 mb-4">
      <div>
        <div class="text-sm font-medium">
          {{ isEditing ? 'Edit custom theme' : 'Create custom theme' }}
        </div>
        <p class="text-xs text-base-content/55 mt-0.5">
          Pick or enter 5 colors. Subtle panels, borders, and button text contrast are derived automatically.
        </p>
      </div>
      <button
        type="button"
        class="btn btn-ghost btn-xs btn-square text-base-content/60"
        aria-label="Close theme editor"
        @click="onCancel"
      >
        <X :size="14" />
      </button>
    </div>

    <!-- Name + Light/Dark mode -->
    <div class="grid gap-3 sm:grid-cols-[1fr_auto] items-end mb-4">
      <div>
        <label for="custom-theme-name" class="block text-xs font-medium text-base-content/75 mb-1">
          Theme name
        </label>
        <input
          id="custom-theme-name"
          v-model="name"
          type="text"
          maxlength="48"
          :placeholder="mode === 'dark' ? 'e.g. INL Dark' : 'e.g. INL Light'"
          class="input input-bordered input-sm w-full bg-base-100"
          data-testid="custom-theme-name"
        />
      </div>

      <div>
        <span class="block text-xs font-medium text-base-content/75 mb-1">Appearance</span>
        <div
          role="radiogroup"
          aria-label="Theme appearance"
          class="inline-flex rounded-lg border border-base-300 bg-base-100 p-0.5"
        >
          <button
            type="button"
            role="radio"
            :aria-checked="mode === 'light'"
            class="inline-flex items-center gap-1.5 rounded-md px-2.5 py-1 text-xs font-medium transition-colors"
            :class="mode === 'light'
              ? 'bg-neutral text-neutral-content'
              : 'text-base-content/70 hover:text-base-content'"
            data-testid="custom-theme-mode-light"
            @click="setMode('light')"
          >
            <SunMedium :size="13" aria-hidden="true" />
            Light
          </button>
          <button
            type="button"
            role="radio"
            :aria-checked="mode === 'dark'"
            class="inline-flex items-center gap-1.5 rounded-md px-2.5 py-1 text-xs font-medium transition-colors"
            :class="mode === 'dark'
              ? 'bg-neutral text-neutral-content'
              : 'text-base-content/70 hover:text-base-content'"
            data-testid="custom-theme-mode-dark"
            @click="setMode('dark')"
          >
            <Moon :size="13" aria-hidden="true" />
            Dark
          </button>
        </div>
      </div>
    </div>

    <!-- 5 Color inputs: native color picker + hex/rgb/hsl text input -->
    <div class="grid gap-2.5 sm:grid-cols-2 lg:grid-cols-3 mb-4">
      <div
        v-for="slot in COLOR_SLOTS"
        :key="slot.key"
        class="rounded-lg border bg-base-100 px-3 py-2.5 transition-colors"
        :class="invalidSlots[slot.key] ? 'border-error' : 'border-base-300'"
      >
        <div class="flex items-center justify-between gap-2 mb-1.5">
          <label :for="`custom-color-text-${slot.key}`" class="text-xs font-medium leading-tight">
            {{ slot.label }}
          </label>
          <span class="text-[11px] text-base-content/45">{{ slot.hint }}</span>
        </div>

        <div class="flex items-center gap-2">
          <label
            class="relative flex-shrink-0 w-8 h-7 rounded-md border border-base-content/20 overflow-hidden cursor-pointer shadow-xs"
            :style="{ backgroundColor: colors[slot.key] }"
            :title="`Pick ${slot.label.toLowerCase()} color`"
          >
            <input
              type="color"
              :value="colors[slot.key]"
              :aria-label="`${slot.label} color picker`"
              :data-testid="`color-picker-${slot.key}`"
              class="absolute inset-0 opacity-0 w-full h-full cursor-pointer"
              @input="onPickerInput(slot.key, $event.target.value)"
            />
          </label>
          <input
            :id="`custom-color-text-${slot.key}`"
            :value="rawInputs[slot.key]"
            type="text"
            spellcheck="false"
            autocomplete="off"
            placeholder="#005195"
            :aria-invalid="invalidSlots[slot.key] ? 'true' : undefined"
            :data-testid="`color-input-${slot.key}`"
            class="input input-bordered input-xs font-mono w-full bg-base-100"
            :class="{ 'input-error': invalidSlots[slot.key] }"
            @input="onTextInput(slot.key, $event.target.value)"
            @blur="onTextBlur(slot.key)"
          />
        </div>
        <p v-if="invalidSlots[slot.key]" class="text-[11px] text-error mt-1">
          Enter hex (#005195), rgb(), or hsl()
        </p>
      </div>
    </div>

    <!-- Live mini preview + contrast check -->
    <div class="mb-4">
      <div class="flex flex-wrap items-center justify-between gap-2 mb-2">
        <div class="flex items-center gap-2 text-xs">
          <span class="font-medium text-base-content/75">Preview</span>
          <span
            class="inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-[11px] font-medium"
            :class="textContrast >= 4.5
              ? 'bg-success/15 text-success'
              : 'bg-warning/20 text-warning'"
            data-testid="custom-theme-contrast"
          >
            <AlertTriangle v-if="textContrast < 4.5" :size="11" aria-hidden="true" />
            Text contrast {{ textContrast.toFixed(1) }}:1 · {{ textGrade }}
          </span>
        </div>

        <label class="inline-flex items-center gap-1.5 text-xs text-base-content/65 cursor-pointer select-none">
          <input
            v-model="livePreview"
            type="checkbox"
            class="checkbox checkbox-xs"
            data-testid="custom-theme-live-preview"
          />
          Preview on page
        </label>
      </div>

      <!-- Self-contained preview card rendered with the draft's derived tokens -->
      <div
        class="rounded-lg border overflow-hidden shadow-xs"
        :style="[previewTokens, { borderColor: previewTokens['--color-base-300'] }]"
        :data-theme-mode="mode"
        data-testid="custom-theme-preview-card"
      >
        <!-- Woven headband preview -->
        <div
          class="h-[3px] w-full"
          :style="{
            background: `linear-gradient(90deg, ${colors.primary} 0%, ${colors.secondary} 50%, ${colors.accent} 85%, transparent 100%)`,
          }"
        />
        <div class="grid grid-cols-[92px_1fr]" :style="{ backgroundColor: previewTokens['--color-base-100'], color: previewTokens['--color-base-content'] }">
          <!-- Mini sidebar -->
          <div
            class="p-2.5 border-r space-y-1.5"
            :style="{
              backgroundColor: previewTokens['--color-base-200'],
              borderColor: previewTokens['--color-base-300'],
            }"
          >
            <div class="text-[10px] uppercase tracking-wider opacity-55 font-semibold">Sources</div>
            <div
              class="rounded px-1.5 py-1 text-[11px] font-medium truncate"
              :style="{
                backgroundColor: `color-mix(in oklch, ${colors.primary} 14%, transparent)`,
                color: colors.primary,
              }"
            >
              Reactor Note
            </div>
            <div class="px-1.5 py-0.5 text-[11px] opacity-70 truncate">Safety Guide</div>
          </div>

          <!-- Mini reading room -->
          <div class="p-3 space-y-2">
            <div class="text-sm font-medium clio-display leading-snug">
              {{ name.trim() || (mode === 'dark' ? 'Custom Dark' : 'Custom Light') }}
            </div>
            <p class="text-xs leading-relaxed opacity-85">
              Grounded answers cite your
              <span
                class="rounded px-1 py-0.5"
                :style="{
                  backgroundColor: `color-mix(in oklch, ${mode === 'dark' ? colors.primary : colors.secondary} 22%, transparent)`,
                }"
              >exact passage</span>
              with page provenance.
            </p>
            <div class="flex flex-wrap items-center gap-1.5 pt-0.5">
              <span
                class="inline-flex items-center rounded-md px-2 py-0.5 text-[11px] font-medium"
                :style="{
                  backgroundColor: previewTokens['--color-primary'],
                  color: previewTokens['--color-primary-content'],
                }"
              >
                Primary
              </span>
              <span
                class="inline-flex items-center rounded-md px-2 py-0.5 text-[11px] font-medium"
                :style="{
                  backgroundColor: previewTokens['--color-secondary'],
                  color: previewTokens['--color-secondary-content'],
                }"
              >
                Secondary
              </span>
              <span
                class="inline-flex items-center rounded-md px-2 py-0.5 text-[11px] font-medium"
                :style="{
                  backgroundColor: previewTokens['--color-accent'],
                  color: previewTokens['--color-accent-content'],
                }"
              >
                Accent
              </span>
            </div>
          </div>
        </div>
      </div>

      <p v-if="primaryContrast < 3" class="text-[11px] text-warning mt-1.5">
        Primary color has low contrast against the background ({{ primaryContrast.toFixed(1) }}:1); links and active tabs may be faint.
      </p>
    </div>

    <!-- Actions -->
    <div class="flex flex-wrap items-center justify-between gap-2 pt-3 border-t border-base-300/70">
      <div class="flex flex-wrap items-center gap-1.5">
        <button
          type="button"
          class="btn btn-ghost btn-xs text-base-content/65"
          @click="resetDefaults"
        >
          <RotateCcw :size="12" aria-hidden="true" />
          Reset colors
        </button>
        <button
          type="button"
          class="btn btn-ghost btn-xs text-base-content/65"
          @click="emitCopy"
        >
          <Copy :size="12" aria-hidden="true" />
          Copy JSON
        </button>
        <button
          v-if="isEditing"
          type="button"
          class="btn btn-ghost btn-xs text-error"
          data-testid="custom-theme-delete"
          @click="emit('delete', initial.id)"
        >
          <Trash2 :size="12" aria-hidden="true" />
          Delete
        </button>
      </div>

      <div class="flex items-center gap-2">
        <button
          type="button"
          class="btn btn-ghost btn-sm font-normal"
          @click="onCancel"
        >
          Cancel
        </button>
        <button
          type="button"
          class="btn btn-primary btn-sm"
          :disabled="hasInvalidColor"
          data-testid="custom-theme-save"
          @click="onSave"
        >
          Save &amp; apply
        </button>
      </div>
    </div>
  </div>
</template>

<script setup>
import { ref, reactive, computed, watch, onBeforeUnmount } from 'vue'
import { SunMedium, Moon, X, AlertTriangle, RotateCcw, Copy, Trash2 } from 'lucide-vue-next'
import {
  COLOR_SLOTS,
  DEFAULT_PALETTES,
  parseColorToHex,
  contrastRatio,
  contrastGrade,
  deriveThemeTokens,
  normalizeColors,
  normalizeMode,
  previewDraftTheme,
  clearDraftThemePreview,
} from '../utils/themes'

const props = defineProps({
  initial: {
    type: Object,
    required: true,
  },
  isEditing: {
    type: Boolean,
    default: false,
  },
})

const emit = defineEmits(['save', 'cancel', 'delete', 'copy'])

const mode = ref(normalizeMode(props.initial?.mode))
const name = ref(props.initial?.name || '')
const pairId = ref(props.initial?.pairId || '')
const colors = reactive({ ...normalizeColors(props.initial?.colors, mode.value) })
const rawInputs = reactive({ ...colors })
const invalidSlots = reactive({
  base: false,
  text: false,
  primary: false,
  secondary: false,
  accent: false,
})
const livePreview = ref(true)

function loadFromInitial(init) {
  const nextMode = normalizeMode(init?.mode)
  mode.value = nextMode
  name.value = init?.name || ''
  pairId.value = init?.pairId || ''
  const norm = normalizeColors(init?.colors, nextMode)
  for (const slot of COLOR_SLOTS) {
    colors[slot.key] = norm[slot.key]
    rawInputs[slot.key] = norm[slot.key]
    invalidSlots[slot.key] = false
  }
}

watch(() => props.initial, (next) => {
  if (next) loadFromInitial(next)
})

const previewTokens = computed(() => deriveThemeTokens({ mode: mode.value, colors }))
const textContrast = computed(() => contrastRatio(colors.text, colors.base))
const textGrade = computed(() => contrastGrade(textContrast.value))
const primaryContrast = computed(() => contrastRatio(colors.primary, colors.base))
const hasInvalidColor = computed(() => Object.values(invalidSlots).some(Boolean))

function syncLivePreview() {
  if (livePreview.value) {
    previewDraftTheme({ mode: mode.value, colors })
  } else {
    clearDraftThemePreview()
  }
}

watch([mode, () => ({ ...colors }), livePreview], syncLivePreview, { immediate: true, deep: true })

onBeforeUnmount(() => {
  clearDraftThemePreview()
})

function setMode(nextMode) {
  const prevMode = mode.value
  if (prevMode === nextMode) return
  mode.value = nextMode

  // When switching Light <-> Dark on a brand-new theme whose surface/ink are
  // still at the previous mode's defaults, swap them to the new mode's defaults
  // so the preview immediately matches the chosen appearance.
  if (!props.isEditing) {
    const prevDefaults = DEFAULT_PALETTES[prevMode]
    const nextDefaults = DEFAULT_PALETTES[nextMode]
    for (const key of ['base', 'text']) {
      if (colors[key] === prevDefaults[key]) {
        colors[key] = nextDefaults[key]
        rawInputs[key] = nextDefaults[key]
        invalidSlots[key] = false
      }
    }
  }
}

function onPickerInput(key, hex) {
  const parsed = parseColorToHex(hex)
  if (!parsed) return
  colors[key] = parsed
  rawInputs[key] = parsed
  invalidSlots[key] = false
}

function onTextInput(key, value) {
  rawInputs[key] = value
  const parsed = parseColorToHex(value)
  if (parsed) {
    colors[key] = parsed
    invalidSlots[key] = false
  } else {
    invalidSlots[key] = true
  }
}

function onTextBlur(key) {
  const parsed = parseColorToHex(rawInputs[key])
  if (parsed) {
    colors[key] = parsed
    rawInputs[key] = parsed
    invalidSlots[key] = false
  }
}

function resetDefaults() {
  const defaults = DEFAULT_PALETTES[mode.value]
  for (const slot of COLOR_SLOTS) {
    colors[slot.key] = defaults[slot.key]
    rawInputs[slot.key] = defaults[slot.key]
    invalidSlots[slot.key] = false
  }
}

function emitCopy() {
  emit('copy', {
    name: name.value.trim() || (mode.value === 'dark' ? 'Custom Dark' : 'Custom Light'),
    mode: mode.value,
    colors: { ...colors },
  })
}

function onCancel() {
  clearDraftThemePreview()
  emit('cancel')
}

function onSave() {
  if (hasInvalidColor.value) return
  emit('save', {
    id: props.isEditing ? props.initial?.id : '',
    name: name.value.trim() || (mode.value === 'dark' ? 'Custom Dark' : 'Custom Light'),
    mode: mode.value,
    pairId: pairId.value,
    colors: { ...colors },
  })
}
</script>
