<script setup>
import { computed } from 'vue';
import { BarChart3, Download, FileText, Play, Terminal } from 'lucide-vue-next';
import { Badge, Button } from '@/components/ui';
import { cn } from '@/lib/utils';

const props = defineProps({ card: { type: Object, required: true } });
const emit = defineEmits(['run', 'download', 'quick']);

const statusTone = {
  success: 'neutral', failed: 'danger', running: 'brand', queued: 'warning', timeout: 'warning', canceled: 'neutral',
};

const chartRows = computed(() => (props.card.rows || []).slice(0, 12));
const chartMax = computed(() => Math.max(1, ...chartRows.value.map((row) => Number(row.value) || 0)));
const isDone = computed(() => !['queued', 'running'].includes(props.card.status));

function stageText() {
  const name = props.card.title || '取数任务';
  const progress = props.card.progress || 0;
  if (props.card.status === 'queued') return `正在为您调度「${name}」，排队中…`;
  if (props.card.status === 'running') return `正在抓取「${name}」，进度 ${progress}%…`;
  if (props.card.status === 'success') return `「${name}」执行完成`;
  if (props.card.status === 'failed') return `「${name}」执行失败，请查看日志`;
  return `「${name}」${props.card.status || '准备中'}`;
}

function exportParams() {
  const s = props.card.semantic || {};
  const params = new URLSearchParams();
  if (s.pipeline_id) params.set('pipeline_id', s.pipeline_id);
  if (s.date_start) params.set('start', s.date_start);
  if (s.date_end) params.set('end', s.date_end);
  return params.toString();
}
</script>

<template>
  <div class="mt-3 w-full overflow-hidden rounded-lg border border-slate-200 bg-white text-left">
    <!-- 任务列表 -->
    <template v-if="card.type === 'list'">
      <div class="flex items-center gap-2 border-b border-slate-200 px-4 py-3">
        <FileText :size="15" class="text-slate-500" />
        <span class="text-sm font-semibold text-slate-800">{{ card.title }}</span>
        <Badge class="ml-auto">{{ (card.items || []).length }} 项</Badge>
      </div>
      <div v-for="item in card.items" :key="item.id" class="flex items-center gap-3 border-b border-slate-100 px-4 py-2.5 last:border-0 hover:bg-slate-50">
        <code class="rounded bg-slate-100 px-2 py-1 font-mono text-xs text-slate-600">#{{ item.id }}</code>
        <span class="min-w-0 flex-1 truncate text-sm text-slate-800">{{ item.name }}</span>
        <Badge :tone="statusTone[item.status] || 'neutral'">{{ item.status_label }}</Badge>
        <Button size="sm" @click="emit('run', item)"><Play :size="12" /> 运行</Button>
      </div>
    </template>

    <!-- 运行卡片 -->
    <template v-else-if="card.type === 'run'">
      <div class="flex items-center gap-2 border-b border-slate-200 px-4 py-3">
        <Terminal :size="15" class="text-slate-500" />
        <span class="text-sm font-semibold text-slate-800">{{ card.title }}</span>
        <Badge :tone="statusTone[card.status] || 'neutral'" class="ml-auto">{{ card.status }}</Badge>
      </div>
      <div class="border-b border-slate-200 px-4 py-3">
        <div class="flex justify-between text-xs text-slate-600">
          <span>{{ stageText() }}</span><b class="font-mono">{{ card.progress || 0 }}%</b>
        </div>
        <div class="mt-2 h-1.5 overflow-hidden rounded-full bg-slate-100">
          <div class="h-full rounded-full bg-blue-500 transition-all" :style="{ width: `${card.progress || 0}%` }" />
        </div>
        <pre v-if="card.log_tail" class="mt-3 overflow-auto whitespace-pre-wrap break-all rounded bg-slate-50 p-2 font-mono text-[11px] text-slate-500">{{ card.log_tail }}</pre>
      </div>
      <div class="flex justify-end gap-2 border-t border-slate-100 bg-slate-50 px-4 py-2">
        <Button v-if="isDone && card.exports?.result" variant="outline" size="sm" @click="emit('download', card.exports.result, `run_${card.run_id}_结果.xlsx`)">
          <Download :size="12" /> 导出 Excel
        </Button>
      </div>
    </template>

    <!-- 图表卡片 -->
    <template v-else-if="card.type === 'chart'">
      <div class="flex items-center gap-2 border-b border-slate-200 px-4 py-3">
        <BarChart3 :size="15" class="text-slate-500" />
        <span class="text-sm font-semibold text-slate-800">{{ card.title }}</span>
        <span class="ml-auto text-xs text-slate-500">{{ card.summary }}</span>
      </div>
      <div class="px-4 py-3">
        <svg viewBox="0 0 640 180" class="h-44 w-full">
          <line x1="28" y1="152" x2="612" y2="152" stroke="#e2e8f0" />
          <g v-for="(row, i) in chartRows" :key="i">
            <rect :x="28 + i * (584 / Math.max(chartRows.length, 1)) + 6" :y="152 - Math.max((Number(row.value) || 0) / chartMax * 124, 1)" :width="Math.max(584 / Math.max(chartRows.length, 1) - 12, 4)" :height="Math.max((Number(row.value) || 0) / chartMax * 124, 1)" rx="3" fill="#2563eb" />
            <text :x="28 + i * (584 / Math.max(chartRows.length, 1)) + 584 / Math.max(chartRows.length, 1) / 2" y="172" text-anchor="middle" font-size="10" fill="#64748b">{{ String(row.dim).slice(-5) }}</text>
          </g>
        </svg>
      </div>
      <div class="flex flex-wrap gap-4 border-t border-slate-200 bg-slate-50 px-4 py-2 text-xs text-slate-500">
        <span class="flex items-center gap-1.5">业务指标 <code class="sp-value">{{ card.semantic?.metric_cn }}</code></span>
        <span class="flex items-center gap-1.5">分析维度 <code class="sp-value">{{ card.semantic?.dimension_cn }}</code></span>
      </div>
      <div class="flex justify-end border-t border-slate-200 px-4 py-2">
        <Button v-if="card.semantic?.pipeline_id" variant="outline" size="sm" @click="emit('download', `/api/export/result?${exportParams()}`, `${card.semantic?.table || 'data'}_结果.xlsx`)">
          <Download :size="12" /> 导出数据
        </Button>
      </div>
    </template>

    <!-- 明细表格 -->
    <template v-else-if="card.type === 'table'">
      <div class="flex items-center gap-2 border-b border-slate-200 px-4 py-3">
        <FileText :size="15" class="text-slate-500" />
        <span class="text-sm font-semibold text-slate-800">{{ card.title }}</span>
        <span class="ml-auto text-xs text-slate-500">{{ card.summary }}</span>
      </div>
      <div class="max-h-80 overflow-auto">
        <table class="sp-table w-full">
          <thead><tr><th v-for="col in card.columns" :key="col.key">{{ col.label }}</th></tr></thead>
          <tbody>
            <tr v-for="(row, i) in card.rows" :key="i">
              <td v-for="col in card.columns" :key="col.key" class="max-w-[220px] truncate">{{ row[col.key] ?? '-' }}</td>
            </tr>
          </tbody>
        </table>
      </div>
    </template>

    <!-- 日报 -->
    <template v-else-if="card.type === 'digest'">
      <div class="flex items-center gap-2 border-b border-slate-200 px-4 py-3">
        <FileText :size="15" class="text-slate-500" />
        <span class="text-sm font-semibold text-slate-800">{{ card.title }}</span>
        <span class="ml-auto text-xs text-slate-500">{{ card.summary }}</span>
      </div>
      <div class="space-y-1.5 px-4 py-3">
        <div v-for="(item, i) in card.items" :key="i" class="flex items-start gap-2 text-sm leading-7 text-slate-700">
          <span class="mt-2.5 h-1.5 w-1.5 shrink-0 rounded-full bg-brand" />{{ item }}
        </div>
      </div>
    </template>

    <!-- BI 跳转 -->
    <template v-else-if="card.type === 'link'">
      <div class="border-b border-slate-200 px-4 py-3 text-sm font-semibold text-slate-800">{{ card.title }}</div>
      <div class="px-4 py-3 text-xs text-slate-500">关联指标：{{ card.metric }}</div>
      <div class="flex justify-end border-t border-slate-100 bg-slate-50 px-4 py-2">
        <Button size="sm" @click="emit('quick', '有哪些取数任务')">{{ card.label }}</Button>
      </div>
    </template>

    <!-- 推荐指令 -->
    <template v-else-if="card.type === 'suggest'">
      <div class="border-b border-slate-200 px-4 py-3 text-sm font-semibold text-slate-800">{{ card.title }}</div>
      <div class="flex flex-wrap gap-2 p-4">
        <button v-for="item in card.items" :key="item.text" class="rounded-full border border-slate-300 px-4 py-1.5 text-xs text-slate-600 hover:border-brand hover:text-brand" @click="emit('quick', item.text)">
          {{ item.text }}
        </button>
      </div>
    </template>
  </div>
</template>
