<script setup>
import { cn } from '@/lib/utils';
defineProps({ modelValue: { type: String, default: '' } });
defineEmits(['update:modelValue', 'keydown']);
</script>

<template>
  <textarea
    :value="modelValue"
    @input="$emit('update:modelValue', $event.target.value)"
    @keydown="$emit('keydown', $event)"
    v-bind="$attrs"
    :class="cn('w-full resize-none rounded-md border border-slate-200 bg-white px-3 py-2 text-sm leading-6 text-slate-800 outline-none placeholder:text-slate-400 focus:border-brand focus:ring-2 focus:ring-brand/10', $attrs.class)"
  />
</template>
