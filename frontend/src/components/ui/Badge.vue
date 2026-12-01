<script setup>
import { cn } from '@/lib/utils';
const props = defineProps({ tone: { type: String, default: 'neutral' } });
const tones = {
  neutral: 'border-slate-200 bg-slate-100 text-slate-600',
  brand: 'border-blue-200 bg-blue-50 text-brand',
  success: 'border-emerald-200 bg-emerald-50 text-emerald-700',
  danger: 'border-red-200 bg-red-50 text-red-700',
  warning: 'border-amber-200 bg-amber-50 text-amber-700',
};
</script>

<template>
  <span :class="cn('inline-flex items-center rounded-full border px-2 py-0.5 text-xs font-medium', tones[props.tone] || tones.neutral)">
    <slot />
  </span>
</template>
