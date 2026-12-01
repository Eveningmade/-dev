<script setup>
import { cn } from '@/lib/utils';
defineProps({ bodyClass: { type: String, default: '' } });
</script>

<template>
  <div class="sp-card">
    <div v-if="$slots.head" :class="cn('flex items-center gap-2 border-b border-slate-200 px-5 py-4', $attrs.headClass)">
      <slot name="head" />
    </div>
    <div :class="cn('p-5', bodyClass)"><slot /></div>
  </div>
</template>
