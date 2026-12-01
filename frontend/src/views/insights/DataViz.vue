<script setup>
import { computed, onMounted, onUnmounted, ref } from 'vue';
import { BarChart3, Database, Download, Info, Link2, Search, Send, Sparkles } from 'lucide-vue-next';
import MiniChart from '@/components/MiniChart.vue';
import { Badge, Button, Select, Textarea } from '@/components/ui';
import { api, download } from '@/api';

const QUICK = [
  '对比上个月和这个月巨量引擎的消耗，画个柱状图',
  '最近7天慧经营订单趋势',
  '巨量引擎消耗按计划排名',
];
const THINK_STEPS = ['正在理解业务意图…', '生成只读 SQL 查询…', '正在拉取数据…', '正在渲染可视化图表…'];

const tables = ref([]);
const selectedId = ref(null);
const queryText = ref(QUICK[0]);
const result = ref(null);
const browse = ref(null);
const lineage = ref(null);
const dateStart = ref('');
const dateEnd = ref('');
const keyword = ref('');
const busy = ref(false);
const thinkStep = ref(0);
let thinkTimer = null;
const saved = ref([]);
const view = ref('analysis');
const browserRef = ref(null);

const selected = computed(() => tables.value.find((item) => String(item.pipeline_id) === String(selectedId.value)) || null);

function hasNumeric(columns = []) {
  return columns.some((col) => {
    const name = (col.column || '').toLowerCase();
    if (['id', 'ad_id', 'anchor_id'].includes(name)) return false;
    // 后端采样后标记：文本列里存的其实是数字（入库时统一建成了 nvarchar）
    if (col.numeric_like) return true;
    const dtype = (col.type || '').toLowerCase();
    if (['int', 'float', 'decimal', 'numeric', 'money', 'real', 'double'].some((word) => dtype.includes(word))) return true;
    return ['消耗', '金额', '订单', '数量', '库存', '条数'].some((word) => (col.cn || '').includes(word) || name.includes(word));
  });
}

const canAnalyze = computed(() => !selected.value || hasNumeric(selected.value.columns));

onMounted(async () => {
  try {
    tables.value = await api.insightsTables();
    if (tables.value.length) {
      selectedId.value = tables.value[0].pipeline_id;
      await loadBrowse();
    }
  } catch {
    /* 页面保持空态 */
  }
});

onUnmounted(() => stopThink());

function stopThink() {
  if (thinkTimer) clearInterval(thinkTimer);
  thinkTimer = null;
}

function startThink() {
  stopThink();
  thinkStep.value = 0;
  thinkTimer = setInterval(() => {
    if (thinkStep.value < THINK_STEPS.length - 1) thinkStep.value += 1;
  }, 700);
}

async function loadBrowse() {
  if (!selected.value) return;
  try {
    browse.value = await api.insightRows(selected.value.table, {
      pipeline_id: selected.value.pipeline_id,
      date_start: dateStart.value,
      date_end: dateEnd.value,
      keyword: keyword.value,
      limit: 100,
    });
  } catch {
    browse.value = null;
  }
}

async function loadLineage() {
  if (!selected.value) return;
  lineage.value = await api.insightLineage(selected.value.table, selected.value.pipeline_id);
}

async function analyze(text) {
  queryText.value = (text || queryText.value || '').trim();
  if (!queryText.value || busy.value || !canAnalyze.value) return;
  busy.value = true;
  result.value = null;
  startThink();
  try {
    const resp = await api.insightQuery(queryText.value, selectedId.value);
    // 接口返回 {reply, card}，图表渲染用的是 card 本身
    const card = resp && resp.card ? resp.card : null;
    result.value = card ? { ...card, reply: (resp && resp.reply) || '' } : null;
  } finally {
    stopThink();
    busy.value = false;
  }
}

async function onTableChange() {
  result.value = null;
  browse.value = null;
  lineage.value = null;
  await loadBrowse();
}

function drilldown() {
  dateStart.value = result.value?.semantic?.date_start || '';
  dateEnd.value = result.value?.semantic?.date_end || '';
  keyword.value = '';
  loadBrowse();
  browserRef.value?.scrollIntoView({ behavior: 'smooth', block: 'start' });
}

function saveChart() {
  if (!result.value) return;
  saved.value.unshift({ title: result.value.title, result: result.value, at: new Date().toLocaleString('zh-CN', { hour12: false }) });
  saved.value = saved.value.slice(0, 12);
}

function exportData() {
  if (!selected.value) return;
  const params = new URLSearchParams({ pipeline_id: selected.value.pipeline_id });
  if (dateStart.value) params.set('start', dateStart.value);
  if (dateEnd.value) params.set('end', dateEnd.value);
  download(`/api/export/result?${params}`, `${selected.value.table}_数据.xlsx`).catch(() => {});
}
</script>

<template>
  <div class="mx-auto max-w-6xl space-y-5">
    <div class="sp-card">
      <div class="flex items-center gap-2 border-b border-slate-200 px-5 py-4">
        <Sparkles :size="16" class="text-slate-500" />
        <h3 class="text-sm font-semibold text-slate-800">自然语言分析</h3>
        <div class="ml-auto flex gap-2">
          <Button variant="ghost" size="sm" @click="view = 'analysis'">分析</Button>
          <Button variant="ghost" size="sm" @click="view = 'saved'">我的看板 · {{ saved.length }}</Button>
        </div>
      </div>

      <div v-if="view === 'analysis'" class="p-5">
        <div class="mb-4 flex flex-wrap gap-2">
          <button v-for="item in QUICK" :key="item" class="rounded-full bg-slate-100 px-4 py-2 text-sm text-slate-600 transition-colors hover:bg-slate-200" @click="analyze(item)">{{ item }}</button>
        </div>

        <div class="rounded-xl border border-slate-200 bg-white p-3 shadow-sm focus-within:border-brand focus-within:ring-2 focus-within:ring-brand/10">
          <div class="mb-2 flex items-center gap-2">
            <span class="shrink-0 text-xs text-slate-400">数据表</span>
            <Select v-model="selectedId" class="h-8 max-w-[280px] text-xs" @update:modelValue="onTableChange">
              <option v-for="table in tables" :key="table.pipeline_id" :value="table.pipeline_id">{{ table.name }} · {{ table.table }}</option>
            </Select>
          </div>
          <Textarea
            v-model="queryText"
            rows="2"
            class="min-h-[64px] resize-none border-0 px-1 py-2 text-sm shadow-none focus:ring-0"
            placeholder="输入你的业务问题…"
            @keydown="(e) => { if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); analyze(); } }"
          />
          <div class="mt-2 flex items-center justify-between">
            <span class="text-[11px] text-slate-400">Enter 发送 · Shift + Enter 换行</span>
            <Button size="sm" :disabled="busy || !canAnalyze" @click="analyze()"><Send :size="14" /> 开始分析</Button>
          </div>
        </div>
        <p v-if="!canAnalyze" class="mt-2 flex items-center gap-1.5 text-xs text-blue-600">
          <Info :size="13" /> 当前表仅有文本字段，无法生成统计图表，可切换到包含数值的表
        </p>

        <div v-if="busy" class="mt-5 rounded-xl border border-slate-200 bg-white p-5">
          <div class="flex items-center gap-2 text-sm text-slate-800"><Sparkles :size="15" class="text-brand" />{{ THINK_STEPS[thinkStep] }}</div>
          <div class="mt-3 h-1.5 overflow-hidden rounded-full bg-slate-100"><div class="h-full rounded-full bg-blue-500 transition-all" :style="{ width: `${((thinkStep + 1) / THINK_STEPS.length) * 100}%` }" /></div>
        </div>

        <div v-else-if="result" class="mt-5 overflow-hidden rounded-xl border border-slate-200 bg-white">
          <div class="flex items-center gap-2 border-b border-slate-200 px-5 py-4">
            <div>
              <h3 class="text-sm font-semibold text-slate-800">{{ result.title }}</h3>
              <p class="text-xs text-slate-500">{{ result.summary || result.reply }}</p>
            </div>
            <div class="ml-auto flex gap-2">
              <Button variant="outline" size="sm" @click="drilldown">下钻查明细</Button>
              <Button size="sm" @click="saveChart">保存为看板</Button>
            </div>
          </div>
          <div class="px-5"><MiniChart :result="result" /></div>
          <div class="flex flex-wrap gap-4 border-t border-slate-100 bg-slate-50 px-5 py-3 text-xs text-slate-500">
            <span class="flex items-center gap-1.5">业务指标 <code class="sp-value">{{ result.semantic?.metric_cn }}</code></span>
            <span class="flex items-center gap-1.5">分析维度 <code class="sp-value">{{ result.semantic?.dimension_cn }}</code></span>
            <span class="flex items-center gap-1.5">时间范围 <code class="sp-value">{{ result.semantic?.date_start || '全部' }} ~ {{ result.semantic?.date_end || '全部' }}</code></span>
          </div>
          <details class="border-t border-slate-200"><summary class="cursor-pointer px-5 py-2 text-xs text-slate-500">查看生成的 SQL（只读）</summary><pre class="overflow-x-auto px-5 pb-3 font-mono text-[11px] text-slate-600">{{ result.sql }}</pre></details>
        </div>

        <div v-else class="mt-5 flex min-h-[320px] flex-col items-center justify-center gap-3 rounded-xl border border-slate-100 bg-slate-50 text-center">
          <div class="grid h-20 w-20 place-items-center rounded-full bg-blue-50 text-brand shadow-[0_0_0_8px_rgba(37,99,235,.05)]"><Sparkles :size="36" /></div>
          <p class="text-sm font-medium text-slate-700">输入你的业务问题，AI 将为您实时生成可视化图表。</p>
          <span class="text-xs text-slate-400">基于平台统一指标库生成 · 结果可一键保存为看板</span>
        </div>
      </div>

      <div v-else class="p-5">
        <div v-if="!saved.length" class="flex min-h-[260px] flex-col items-center justify-center gap-3 text-center text-slate-400">
          <BarChart3 :size="32" /><p class="text-sm">还没有保存的图表，分析后点击「保存为看板」即可沉淀。</p>
        </div>
        <div v-else class="grid gap-4 sm:grid-cols-2">
          <div v-for="(item, i) in saved" :key="i" class="overflow-hidden rounded-lg border border-slate-200">
            <div class="flex items-center gap-2 border-b border-slate-100 px-3 py-2 text-sm font-semibold text-slate-800">{{ item.title }}<Button variant="ghost" size="sm" class="ml-auto" @click="saved.splice(i, 1)">移除</Button></div>
            <MiniChart :result="item.result" small />
          </div>
        </div>
      </div>
    </div>

    <div ref="browserRef" class="sp-card">
      <div class="flex flex-wrap items-center gap-2 border-b border-slate-200 px-5 py-4">
        <h3 class="flex items-center gap-2 text-sm font-semibold text-slate-800"><Database :size="16" /> 数据浏览器</h3>
        <div class="ml-auto flex flex-wrap items-center gap-2">
          <input v-model="dateStart" type="date" class="h-9 rounded-md border border-slate-200 px-3 text-xs" />
          <span class="text-xs text-slate-400">至</span>
          <input v-model="dateEnd" type="date" class="h-9 rounded-md border border-slate-200 px-3 text-xs" />
          <input v-model="keyword" placeholder="按关键词筛选" class="h-9 w-44 rounded-md border border-slate-200 px-3 text-xs" />
          <Button size="sm" @click="loadBrowse"><Search :size="12" /> 查询</Button>
          <Button variant="outline" size="sm" @click="exportData"><Download :size="12" /> 导出 Excel</Button>
          <Button variant="outline" size="sm" @click="loadLineage"><Link2 :size="12" /> 血缘</Button>
        </div>
      </div>
      <div v-if="browse" class="overflow-x-auto">
        <table class="sp-table w-full">
          <thead><tr><th v-for="col in browse.columns.slice(0, 12)" :key="col.column">{{ col.cn }}</th></tr></thead>
          <tbody>
            <tr v-for="(row, i) in browse.rows.slice(0, 100)" :key="i">
              <td v-for="col in browse.columns.slice(0, 12)" :key="col.column" class="max-w-[240px] truncate">{{ row[col.column] ?? '-' }}</td>
            </tr>
          </tbody>
        </table>
        <div class="px-5 py-3 text-xs text-slate-500">显示 {{ browse.rows.length }} / {{ browse.rowcount }} 行</div>
      </div>
      <div v-else class="py-12 text-center text-sm text-slate-400">选择数据表后自动展示数据，也可以设置条件后点「查询」</div>
    </div>

    <div v-if="lineage" class="sp-card">
      <div class="flex items-center gap-2 border-b border-slate-200 px-5 py-4">
        <Link2 :size="16" class="text-slate-500" /><h3 class="text-sm font-semibold text-slate-800">数据血缘 · {{ lineage.table }}</h3>
        <Badge class="ml-auto">{{ lineage.items.length }} 次入库</Badge>
      </div>
      <div class="p-5">
        <svg viewBox="0 0 760 92" class="h-24 w-full">
          <g v-for="(node, i) in [
            { title: '数据源接口', value: lineage.items[0]?.source_type || 'HTTP API' },
            { title: '采集任务', value: lineage.pipeline },
            { title: '执行节点', value: lineage.items[0]?.worker_name || '本机节点' },
            { title: '业务数据表', value: lineage.table },
          ]" :key="i">
            <rect :x="i * 193" y="18" width="166" height="54" rx="6" fill="#fff" stroke="#e2e8f0" />
            <text :x="i * 193 + 83" y="39" text-anchor="middle" font-size="11" fill="#64748b">{{ node.title }}</text>
            <text :x="i * 193 + 83" y="57" text-anchor="middle" font-size="12" font-weight="600" fill="#0f172a">{{ String(node.value).slice(0, 16) }}</text>
            <line v-if="i < 3" :x1="i * 193 + 166" y1="45" :x2="i * 193 + 193" y2="45" stroke="#2563eb" stroke-width="1.5" />
          </g>
        </svg>
      </div>
    </div>
  </div>
</template>
