<script setup>
import { computed, onMounted, ref } from 'vue';
import { Bot, Loader2, Send, Settings2, Sparkles, User } from 'lucide-vue-next';
import ChatCard from '@/components/ChatCard.vue';
import { Button, Textarea } from '@/components/ui';
import { api, download } from '@/api';
import { useRunStream } from '@/composables/useWebSocket';
import { useAgentStore } from '@/stores/agent';

const DEFAULT_QUICK = ['帮我抓取今天的数据', '有哪些取数任务', '任务进度'];
const agent = useAgentStore();
const { connect } = useRunStream();
const watched = new Set();
const messages = ref([]);
const input = ref('');
const settingsOpen = ref(false);
const busy = ref(false);
const logRef = ref(null);

const dryRun = computed({
  get: () => agent.dryRun,
  set: (value) => agent.setDryRun(value),
});

const quick = computed(() => (agent.quickCommands.length ? agent.quickCommands : DEFAULT_QUICK));

onMounted(async () => {
  try {
    agent.setSkills(await api.skills());
  } catch {
    /* 接口未就绪时仍可输入 */
  }
});

function applyRun(run) {
  const msg = messages.value.find((m) => m.card?.run_id === run.id);
  if (!msg) return;
  msg.card.status = run.status;
  msg.card.progress = run.progress || 0;
  msg.card.rows = run.rows || 0;
  msg.card.log_tail = run.log_tail || msg.card.log_tail || '';
}

function watchRun(runId) {
  if (watched.has(runId)) return;
  watched.add(runId);
  connect(runId, (run) => {
    applyRun(run);
    if (run.done) watched.delete(run.id);
  });
}

async function send(text, options = {}) {
  const value = (text || input.value || '').trim();
  if (!value || busy.value) return;
  input.value = '';
  busy.value = true;
  messages.value.push({ role: 'user', text: options.display || value, card: null });
  messages.value.push({ role: 'assistant', text: '正在理解您的指令…', card: null });
  scrollToBottom();
  try {
    const result = await api.chat(value, dryRun.value, options.pipelineId || null);
    const last = messages.value[messages.value.length - 1];
    last.text = result.reply;
    last.card = result.card;
    last.skill = result.skill;
    if (result.card?.run_id && ['queued', 'running'].includes(result.card.status)) watchRun(result.card.run_id);
  } catch (err) {
    messages.value[messages.value.length - 1].text = '调用失败：' + err.message;
  } finally {
    busy.value = false;
    scrollToBottom();
  }
}

function scrollToBottom() {
  requestAnimationFrame(() => {
    if (logRef.value) logRef.value.scrollTop = logRef.value.scrollHeight;
  });
}

function onRun(item) {
  send('帮我抓取今天的数据', { pipelineId: item.id, display: `运行「${item.name}」今天的数据` });
}

function onDownload(path, name) {
  download(path, name).catch(() => {});
}

function onKeydown(event) {
  if (event.key === 'Enter' && !event.shiftKey) {
    event.preventDefault();
    send();
  }
}
</script>

<template>
  <div class="mx-auto flex h-[calc(100vh-132px)] w-full max-w-3xl flex-col">
    <div ref="logRef" class="min-h-0 flex-1 overflow-y-auto rounded-xl border border-slate-200 bg-white">
      <!-- 欢迎卡片 -->
      <div v-if="!messages.length" class="flex h-full flex-col items-center justify-center gap-4 px-6 py-10 text-center">
        <div class="grid h-16 w-16 place-items-center rounded-2xl bg-blue-50 text-brand shadow-[0_0_0_8px_rgba(37,99,235,.04)]">
          <Sparkles :size="28" />
        </div>
        <div class="space-y-1">
          <h2 class="text-base font-semibold text-slate-800">你好，我是智能助手</h2>
          <p class="text-sm text-slate-400">用一句话描述需求，我会调用后台取数任务并把结果回传给你</p>
        </div>
        <div class="mt-1 flex max-w-md flex-wrap justify-center gap-2">
          <button
            v-for="item in quick"
            :key="item"
            class="rounded-full bg-slate-100 px-4 py-2 text-sm text-slate-600 transition-colors hover:bg-slate-200"
            @click="send(item)"
          >{{ item }}</button>
        </div>
      </div>

      <!-- 消息流 -->
      <div v-else class="space-y-5 p-5">
        <div
          v-for="(msg, index) in messages"
          :key="index"
          class="mx-auto flex w-full gap-3"
          :class="msg.role === 'user' ? 'flex-row-reverse' : ''"
        >
          <div
            class="grid h-8 w-8 shrink-0 place-items-center rounded-full text-xs font-semibold"
            :class="msg.role === 'user' ? 'bg-slate-200 text-slate-600' : 'bg-slate-900 text-white'"
          >
            <User v-if="msg.role === 'user'" :size="14" />
            <Bot v-else :size="14" />
          </div>
          <div class="min-w-0" :class="msg.role === 'user' ? 'max-w-[70%] text-right' : 'w-full'">
            <p class="mb-1 text-xs text-slate-400">{{ msg.role === 'user' ? '我' : '智能助手' }}{{ msg.skill ? ` · ${msg.skill}` : '' }}</p>
            <div
              class="whitespace-pre-wrap break-words rounded-xl border px-4 py-2.5 text-left text-sm leading-7"
              :class="msg.role === 'user' ? 'border-brand bg-brand text-white' : 'border-slate-200 bg-slate-50 text-slate-600'"
            >
              {{ msg.text }}
            </div>
            <ChatCard v-if="msg.card" :card="msg.card" @run="onRun" @download="onDownload" @quick="send" />
          </div>
        </div>
      </div>
    </div>

    <!-- 吸底输入区 -->
    <div class="shrink-0 border-t border-slate-200 bg-slate-50/80 pb-3 pt-3">
      <div class="mb-2 flex gap-2 overflow-x-auto pb-0.5">
        <button
          v-for="item in quick"
          :key="item"
          class="shrink-0 rounded-full bg-slate-100 px-4 py-2 text-sm text-slate-600 transition-colors hover:bg-slate-200"
          @click="send(item)"
        >{{ item }}</button>
      </div>

      <div v-if="settingsOpen" class="mb-2 flex items-center gap-3 rounded-xl border border-slate-200 bg-white px-4 py-2.5">
        <label class="flex items-center gap-2 text-xs text-slate-600">
          <input v-model="dryRun" type="checkbox" class="h-3.5 w-3.5 accent-brand" /> 试运行（只抓取不写业务库）
        </label>
        <span class="text-[11px] text-slate-400">仍会创建任务记录，便于查看日志</span>
      </div>

      <div class="flex items-end gap-2 rounded-xl border border-slate-200 bg-white p-2 shadow-sm">
        <Button variant="ghost" size="icon" class="shrink-0" title="发送设置" @click="settingsOpen = !settingsOpen">
          <Settings2 :size="16" />
        </Button>
        <Textarea
          v-model="input"
          rows="1"
          class="min-h-[44px] flex-1 resize-none border-0 px-2 py-2.5 shadow-none focus:ring-0"
          placeholder="输入指令，例如：帮我抓取今天的数据"
          @keydown="onKeydown"
        />
        <Button class="h-10 shrink-0 rounded-full px-5" :disabled="busy || !input.trim()" @click="send()">
          <Loader2 v-if="busy" :size="15" class="animate-spin" />
          <Send v-else :size="15" /> 发送
        </Button>
      </div>
      <p class="mt-1.5 text-center text-[11px] text-slate-400">Enter 发送 · Shift + Enter 换行</p>
    </div>
  </div>
</template>
