<script setup>
import { cn } from '@/lib/utils';
defineProps({ modelValue: { type: [String, Number], default: '' } });
defineEmits(['update:modelValue']);
</script>

<template>
  <select
    :value="modelValue"
    @change="$emit('update:modelValue', $event.target.value)"
    v-bind="$attrs"
    :class="cn('h-9 rounded-md border border-slate-200 bg-white px-3 text-sm text-slate-700 outline-none focus:border-brand focus:ring-2 focus:ring-brand/10', $attrs.class)"
  >
    <slot />
  </select>
</template>
