<script setup>
import { computed } from 'vue';
import { Badge } from '@/components/ui';

/**
 * 任务状态徽标：首页、执行列表、看板共用，避免各页重复写颜色映射。
 * <TaskStatus :status="run.status" :progress="run.progress" show-progress />
 */
const props = defineProps({
  status: { type: String, default: '' },
  progress: { type: Number, default: 0 },
  showProgress: { type: Boolean, default: false },
});

const TEXT = {
  success: '成功',
  failed: '失败',
  running: '执行中',
  queued: '排队中',
  timeout: '超时',
  canceled: '已取消',
};

const TONE = {
  success: 'success',
  failed: 'danger',
  running: 'brand',
  queued: 'warning',
  timeout: 'warning',
  canceled: 'neutral',
};

const active = computed(() => ['queued', 'running'].includes(props.status));
const label = computed(() => TEXT[props.status] || props.status || '未知');
const tone = computed(() => TONE[props.status] || 'neutral');
const percent = computed(() => Math.min(100, Math.max(0, Number(props.progress) || 0)));
</script>

<template>
  <div class="inline-flex flex-col gap-1.5">
    <Badge :tone="tone">{{ label }}</Badge>
    <div v-if="showProgress && active" class="h-1.5 w-28 overflow-hidden rounded-full bg-slate-100">
      <div class="h-full rounded-full bg-blue-500 transition-all" :style="{ width: `${percent}%` }" />
    </div>
  </div>
</template>
