<script setup>
import { computed, onMounted, onUnmounted, ref } from 'vue';
import { Clock3, ListChecks, RefreshCw, RotateCw, Search, Terminal, X } from 'lucide-vue-next';
import { Badge, Button, Input, Select } from '@/components/ui';
import TaskStatus from '@/components/business/TaskStatus.vue';
import { api } from '@/api';
import { usePagination } from '@/composables/usePagination';

const STATUS_OPTIONS = [
  { value: '', label: '全部状态' },
  { value: 'running', label: '执行中' },
  { value: 'queued', label: '排队中' },
  { value: 'success', label: '成功' },
  { value: 'failed', label: '失败' },
  { value: 'timeout', label: '超时' },
  { value: 'canceled', label: '已取消' },
];

const KIND_OPTIONS = [
  { value: '', label: '全部类型' },
  { value: 'run', label: '业务运行' },
  { value: 'pipeline', label: '接口取数' },
  { value: 'login', label: '登录任务' },
  { value: 'check', label: '登录态检测' },
];

const STATUS_TEXT = {
  success: '成功', failed: '失败', running: '执行中',
  queued: '排队中', timeout: '超时', canceled: '已取消',
};
const STATUS_TONE = {
  success: 'success', failed: 'danger', running: 'brand',
  queued: 'warning', timeout: 'warning', canceled: 'neutral',
};
const KIND_TEXT = { run: '业务运行', pipeline: '接口取数', login: '登录任务', check: '登录态检测' };
const TRIGGER_TEXT = { manual: '手动', schedule: '定时', api: '接口', retry: '重跑', preview: '预览', auto: '自动' };

const filters = ref({ keyword: '', status: '', kind: '' });
const detail = ref(null);
const detailLog = ref('');
const detailBusy = ref(false);
let timer = null;

/** 把筛选条件转成接口参数 */
function currentParams() {
  const params = {};
  if (filters.value.keyword.trim()) params.keyword = filters.value.keyword.trim();
  if (filters.value.status) params.status = filters.value.status;
  if (filters.value.kind) params.kind = filters.value.kind;
  return params;
}

const { page, size, total, items, loading, error, totalPages, load, search, go } = usePagination(
  (params) => api.runs(params)
);

const hasActive = computed(() => items.value.some((run) => isActive(run)));

function isActive(run) {
  return ['queued', 'running'].includes(run.status);
}

function fmtTime(value) {
  if (!value) return '-';
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return String(value).slice(0, 19).replace('T', ' ');
  const pad = (n) => String(n).padStart(2, '0');
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(date.getHours())}:${pad(date.getMinutes())}:${pad(date.getSeconds())}`;
}

function fmtDuration(ms) {
  if (!ms) return '-';
  if (ms < 1000) return `${ms} ms`;
  const seconds = ms / 1000;
  if (seconds < 60) return `${seconds.toFixed(1)} s`;
  return `${Math.floor(seconds / 60)} m ${Math.round(seconds % 60)} s`;
}

function runTitle(run) {
  return run.kind === 'pipeline' && run.pipeline_name ? run.pipeline_name : run.script_name || `任务 #${run.id}`;
}

function runSub(run) {
  if (run.kind === 'pipeline') return '取数管道' + (run.trigger_type === 'preview' ? ' · 预览' : '');
  if (run.kind === 'run') return `${run.script_code || ''} v${run.script_version || 1}`;
  return run.platform_name || run.credential_name || '登录通道';
}

function summary(run) {
  if (run.error) return run.error.split('\n').pop().slice(0, 56);
  if (isActive(run)) return `进度 ${run.progress || 0}%`;
  if (run.status === 'success') return '已完成';
  return '-';
}

function refresh() {
  return load({ params: currentParams() });
}

function applyFilters() {
  return search(currentParams());
}

function resetFilters() {
  filters.value = { keyword: '', status: '', kind: '' };
  return search({});
}

function changePage(next) {
  return go(next);
}

async function openDetail(run) {
  detail.value = run;
  detailLog.value = '加载日志…';
  try {
    const data = await api.runLogs(run.id);
    detailLog.value = data.text || '暂无日志输出';
  } catch (err) {
    detailLog.value = '日志加载失败：' + err.message;
  }
}

function closeDetail() {
  detail.value = null;
  detailLog.value = '';
}

async function retry(run) {
  detailBusy.value = true;
  try {
    const created = await api.retryRun(run.id);
    closeDetail();
    await search(currentParams());
    error.value = `已创建重跑任务 #${created.id}`;
  } catch (err) {
    error.value = err.message;
  } finally {
    detailBusy.value = false;
  }
}

async function cancel(run) {
  if (!window.confirm('确定取消该任务？正在执行的进程会被强制结束。')) return;
  detailBusy.value = true;
  try {
    await api.cancelRun(run.id);
    closeDetail();
    await load({ silent: true, params: currentParams() });
  } catch (err) {
    error.value = err.message;
  } finally {
    detailBusy.value = false;
  }
}

onMounted(() => {
  load({ params: currentParams() });
  timer = setInterval(() => {
    if (!detail.value && hasActive.value) load({ silent: true, params: currentParams() });
  }, 6000);
});

onUnmounted(() => {
  if (timer) clearInterval(timer);
});
</script>

<template>
  <div class="mx-auto max-w-6xl space-y-4">
    <p v-if="error" class="rounded-lg border border-red-200 bg-red-50 px-4 py-2 text-sm text-red-700">{{ error }}</p>

    <div class="sp-card">
      <div class="flex flex-wrap items-center gap-2 px-4 py-3">
        <Input
          v-model="filters.keyword"
          class="h-9 w-56"
          placeholder="搜索任务名 / 触发人"
          @keydown.enter="applyFilters"
        />
        <Select v-model="filters.status" class="h-9 w-32 text-xs">
          <option v-for="item in STATUS_OPTIONS" :key="item.value" :value="item.value">{{ item.label }}</option>
        </Select>
        <Select v-model="filters.kind" class="h-9 w-32 text-xs">
          <option v-for="item in KIND_OPTIONS" :key="item.value" :value="item.value">{{ item.label }}</option>
        </Select>
        <Button size="sm" class="h-9" @click="applyFilters"><Search :size="14" /> 查询</Button>
        <Button variant="outline" size="sm" class="h-9" @click="resetFilters">重置</Button>
        <div class="ml-auto flex items-center gap-2">
          <span class="text-xs text-slate-400">共 {{ total }} 条</span>
          <Button variant="ghost" size="sm" @click="refresh"><RefreshCw :size="14" /> 刷新</Button>
        </div>
      </div>
    </div>

    <div class="sp-card">
      <div class="flex items-center gap-2 border-b border-slate-200 px-4 py-3">
        <ListChecks :size="15" class="text-slate-500" />
        <h3 class="text-sm font-semibold text-slate-800">执行列表</h3>
        <span v-if="hasActive" class="flex items-center gap-1 text-[11px] text-slate-500">
          <span class="h-1.5 w-1.5 rounded-full bg-blue-500" />有任务正在执行
        </span>
        <span class="ml-auto text-xs text-slate-400">第 {{ page }} / {{ totalPages }} 页</span>
      </div>

      <div class="overflow-x-auto">
        <table class="sp-table w-full">
          <thead>
            <tr>
              <th class="w-20">编号</th>
              <th class="w-24">类型</th>
              <th>任务</th>
              <th class="w-40">状态</th>
              <th>结果</th>
              <th class="w-28">触发</th>
              <th class="w-24">耗时</th>
              <th class="w-44">开始时间</th>
              <th class="w-32">操作</th>
            </tr>
          </thead>
          <tbody>
            <tr v-for="run in items" :key="run.id">
              <td>
                <code class="rounded bg-slate-100 px-2 py-1 font-mono text-xs text-slate-600">#{{ run.id }}</code>
              </td>
              <td>
                <Badge :tone="run.kind === 'login' ? 'brand' : run.kind === 'pipeline' ? 'success' : 'neutral'">
                  {{ KIND_TEXT[run.kind] || run.kind }}
                </Badge>
              </td>
              <td>
                <div class="text-sm font-semibold text-slate-800">{{ runTitle(run) }}</div>
                <div class="mt-0.5 font-mono text-[11px] text-slate-400">{{ runSub(run) }}</div>
              </td>
              <td>
                <TaskStatus :status="run.status" :progress="run.progress" show-progress />
              </td>
              <td>
                <span class="line-clamp-2 text-xs" :class="run.error ? 'text-red-600' : 'text-slate-500'">{{ summary(run) }}</span>
              </td>
              <td>
                <div class="text-xs text-slate-600">{{ TRIGGER_TEXT[run.trigger_type] || run.trigger_type || '-' }}</div>
                <div class="text-[11px] text-slate-400">{{ run.triggered_by || '-' }}</div>
              </td>
              <td>
                <code class="rounded bg-slate-100 px-2 py-1 font-mono text-xs text-slate-600">{{ fmtDuration(run.duration_ms) }}</code>
              </td>
              <td>
                <code class="rounded bg-slate-100 px-2 py-1 font-mono text-[11px] text-slate-600">{{ fmtTime(run.started_at || run.queued_at) }}</code>
              </td>
              <td>
                <div class="flex items-center gap-1">
                  <Button size="sm" @click="openDetail(run)"><Terminal :size="12" /> 详情</Button>
                  <Button v-if="isActive(run)" variant="danger" size="sm" @click="cancel(run)">取消</Button>
                  <Button v-else variant="ghost" size="sm" @click="retry(run)"><RotateCw :size="12" /></Button>
                </div>
              </td>
            </tr>
            <tr v-if="!items.length">
              <td colspan="9">
                <div class="flex flex-col items-center gap-2 py-14 text-center text-sm text-slate-400">
                  <Clock3 :size="22" />
                  {{ loading ? '加载中…' : '没有符合条件的任务记录' }}
                </div>
              </td>
            </tr>
          </tbody>
        </table>
      </div>

      <div class="flex items-center justify-between px-4 py-3 text-xs text-slate-500">
        <span>共 {{ total }} 条 · 每页 {{ size }} 条</span>
        <div class="flex items-center gap-2">
          <Button variant="outline" size="sm" :disabled="page <= 1" @click="changePage(page - 1)">上一页</Button>
          <Button variant="outline" size="sm" :disabled="page >= totalPages" @click="changePage(page + 1)">下一页</Button>
        </div>
      </div>
    </div>

    <div v-if="detail" class="fixed inset-0 z-50 flex items-center justify-center bg-slate-900/40 p-4" @click.self="closeDetail">
      <div class="flex max-h-[86vh] w-full max-w-3xl flex-col overflow-hidden rounded-xl bg-white shadow-xl">
        <div class="flex items-center gap-2 border-b border-slate-200 px-5 py-4">
          <Terminal :size="15" class="text-slate-500" />
          <h3 class="text-sm font-semibold text-slate-800">{{ runTitle(detail) }}</h3>
          <Badge :tone="STATUS_TONE[detail.status] || 'neutral'" class="ml-1">{{ STATUS_TEXT[detail.status] || detail.status }}</Badge>
          <button class="ml-auto rounded-md p-1.5 text-slate-400 hover:bg-slate-100 hover:text-slate-600" @click="closeDetail">
            <X :size="15" />
          </button>
        </div>

        <div class="min-h-0 flex-1 space-y-4 overflow-y-auto px-5 py-4">
          <div class="grid gap-3 sm:grid-cols-2">
            <div class="flex items-center justify-between text-sm">
              <span class="text-slate-500">任务编号</span>
              <code class="rounded bg-slate-100 px-2 py-1 font-mono text-xs text-slate-600">#{{ detail.id }}</code>
            </div>
            <div class="flex items-center justify-between text-sm">
              <span class="text-slate-500">耗时</span>
              <code class="rounded bg-slate-100 px-2 py-1 font-mono text-xs text-slate-600">{{ fmtDuration(detail.duration_ms) }}</code>
            </div>
            <div class="flex items-center justify-between text-sm">
              <span class="text-slate-500">触发方式</span>
              <span class="text-slate-800">{{ TRIGGER_TEXT[detail.trigger_type] || detail.trigger_type || '-' }} · {{ detail.triggered_by || '-' }}</span>
            </div>
            <div class="flex items-center justify-between text-sm">
              <span class="text-slate-500">执行节点</span>
              <span class="text-slate-800">{{ detail.worker_name || '-' }}</span>
            </div>
            <div class="flex items-center justify-between text-sm">
              <span class="text-slate-500">开始时间</span>
              <code class="rounded bg-slate-100 px-2 py-1 font-mono text-[11px] text-slate-600">{{ fmtTime(detail.started_at || detail.queued_at) }}</code>
            </div>
            <div class="flex items-center justify-between text-sm">
              <span class="text-slate-500">结束时间</span>
              <code class="rounded bg-slate-100 px-2 py-1 font-mono text-[11px] text-slate-600">{{ fmtTime(detail.finished_at) }}</code>
            </div>
          </div>

          <div v-if="isActive(detail)" class="space-y-1.5">
            <div class="flex items-center justify-between text-xs text-slate-500">
              <span>执行进度</span><span class="font-mono text-slate-600">{{ detail.progress || 0 }}%</span>
            </div>
            <div class="h-1.5 overflow-hidden rounded-full bg-slate-100">
              <div class="h-full rounded-full bg-blue-500 transition-all" :style="{ width: `${detail.progress || 0}%` }" />
            </div>
          </div>

          <div v-if="detail.error" class="rounded-lg border border-red-200 bg-red-50 px-3 py-2 text-xs text-red-700">{{ detail.error }}</div>

          <div>
            <div class="mb-1.5 text-xs font-normal text-slate-500">执行日志</div>
            <pre class="max-h-72 overflow-auto rounded-lg bg-slate-50 p-3 font-mono text-[11px] leading-5 whitespace-pre-wrap break-all text-slate-600">{{ detailLog }}</pre>
          </div>
        </div>

        <div class="flex justify-end gap-2 border-t border-slate-200 bg-slate-50 px-5 py-3">
          <Button variant="outline" size="sm" @click="closeDetail">关闭</Button>
          <Button v-if="isActive(detail)" variant="danger" size="sm" :disabled="detailBusy" @click="cancel(detail)">取消任务</Button>
          <Button size="sm" :disabled="detailBusy" @click="retry(detail)"><RotateCw :size="12" /> 重跑</Button>
        </div>
      </div>
    </div>
  </div>
</template>
