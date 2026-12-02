<template>
  <!-- One header for every view: the same title size, the same quiet line
       under it, actions on the right. `divider` rules it off from a page of
       settings; working views (Find, Library) go without. The h1 is where
       the skip link lands, so it takes focus without being a tab stop. -->
  <header
    class="flex items-end justify-between gap-x-6 gap-y-3 flex-wrap"
    :class="divider ? 'pb-5 mb-6 border-b border-base-300/60' : 'mb-4'"
  >
    <div class="min-w-0">
      <h1 class="text-[22px] leading-tight font-semibold tracking-tight" tabindex="-1" data-main-focus>{{ title }}</h1>
      <p v-if="subtitle || $slots.default" class="mt-1.5 text-[13px] leading-snug text-base-content/65 max-w-3xl">
        <slot>{{ subtitle }}</slot>
      </p>
    </div>
    <div v-if="$slots.actions" class="flex items-center gap-2 flex-wrap w-full sm:w-auto no-print">
      <slot name="actions" />
    </div>
  </header>
</template>

<script setup>
defineProps({
  title: { type: String, required: true },
  subtitle: { type: String, default: '' },
  divider: { type: Boolean, default: false },
})
</script>
