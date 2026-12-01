<script setup>
import { onMounted, ref } from 'vue';
import { Activity, CheckCircle2, Clock3, Database } from 'lucide-vue-next';
import { api } from '@/api';
import { Card } from '@/components/ui';

const data = ref(null);
const error = ref('');

onMounted(async () => {
  try {
    data.value = await api.dashboard();
  } catch (err) {
    error.value = err.message;
  }
});

const cards = [
  { label: '运行中任务', key: 'running_count', icon: Activity },
  { label: '排队任务', key: 'queued', icon: Clock3 },
  { label: '脚本总数', key: 'script_count', icon: CheckCircle2 },
  { label: '累计运行', key: 'all_time_total', icon: Database },
];
</script>

<template>
  <div class="mx-auto max-w-6xl space-y-5">
    <p v-if="error" class="rounded-lg border border-red-200 bg-red-50 px-4 py-2 text-sm text-red-700">{{ error }}</p>
    <div class="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
      <Card v-for="item in cards" :key="item.key">
        <div class="flex items-center gap-2 text-xs text-slate-400">
          <component :is="item.icon" :size="15" class="text-slate-400" />
          {{ item.label }}
        </div>
        <div class="mt-2 text-3xl font-semibold text-slate-800">
          {{ data ? (data.overview?.[item.key] ?? 0) : '—' }}
        </div>
      </Card>
    </div>

    <Card body-class="p-0">
      <template #head><h3 class="sp-title">平台运行状态</h3></template>
      <div v-if="data" class="grid sm:grid-cols-2">
        <div class="divide-y divide-slate-100 sm:border-r sm:border-slate-100">
          <div class="flex items-center justify-between px-5 py-3">
            <span class="text-xs text-slate-500">应用名称</span>
            <code class="sp-value">{{ data.system.app_name }}</code>
          </div>
          <div class="flex items-center justify-between px-5 py-3">
            <span class="text-xs text-slate-500">版本</span>
            <code class="sp-value">{{ data.system.version }}</code>
          </div>
          <div class="flex items-center justify-between px-5 py-3">
            <span class="text-xs text-slate-500">数据库</span>
            <code class="sp-value">{{ data.system.database }}</code>
          </div>
        </div>
        <div class="divide-y divide-slate-100">
          <div class="flex items-center justify-between px-5 py-3">
            <span class="text-xs text-slate-500">调度器</span>
            <code class="sp-value">{{ data.system.scheduler }}</code>
          </div>
          <div class="flex items-center justify-between px-5 py-3">
            <span class="text-xs text-slate-500">执行节点</span>
            <code class="sp-value">{{ (data.system.workers || []).length }}</code>
          </div>
          <div class="flex items-center justify-between px-5 py-3">
            <span class="text-xs text-slate-500">更新时间</span>
            <code class="sp-value">{{ data.server_time }}</code>
          </div>
        </div>
      </div>
      <div v-else class="py-10 text-center text-sm text-slate-400">加载中…</div>
    </Card>
  </div>
</template>
