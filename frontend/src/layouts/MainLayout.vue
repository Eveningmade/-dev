<script setup>
import { computed, onMounted, ref } from 'vue';
import { useRoute, useRouter } from 'vue-router';
import {
  BarChart3, Bell, Bot, ChevronDown, LayoutDashboard, ListChecks, LogOut, Settings, Sparkles,
} from 'lucide-vue-next';
import { useAuth } from '@/composables/useAuth';

const route = useRoute();
const router = useRouter();
const menuOpen = ref(false);
const { store, isAdmin, displayName, logout, ensureProfile } = useAuth();
const department = computed(() => store.department);
const role = computed(() => store.role);

const navGroups = [
  {
    title: '智能交互',
    items: [{ path: '/assistant', label: '智能助手', icon: Bot }],
  },
  {
    title: '后台管理',
    adminOnly: true,
    items: [
      { path: '/dashboard', label: '总览', icon: LayoutDashboard },
      { path: '/runs', label: '执行列表', icon: ListChecks },
      { path: '/insights', label: '数据洞察', icon: BarChart3 },
    ],
  },
];

const visibleGroups = computed(() => navGroups.filter((group) => !group.adminOnly || isAdmin.value));
const title = computed(() => route.meta.title || '控制台');
const initial = computed(() => (displayName.value || '?').slice(0, 1).toUpperCase());

onMounted(() => {
  ensureProfile();
});
</script>

<template>
  <div class="flex h-screen overflow-hidden bg-slate-50 font-sans">
    <aside class="flex w-60 shrink-0 flex-col bg-slate-900 text-slate-300">
      <div class="flex items-center gap-3 px-5 py-5">
        <div class="grid h-9 w-9 place-items-center rounded-md bg-slate-800 text-white">
          <Sparkles :size="16" />
        </div>
        <div>
          <div class="text-sm font-semibold text-white">RPA 调度平台</div>
          <div class="text-[11px] text-slate-500">Agentic Data Platform</div>
        </div>
      </div>

      <nav class="flex-1 overflow-y-auto px-3">
        <div v-for="group in visibleGroups" :key="group.title" class="mb-3">
          <div
            class="border-t border-slate-800 px-3 pb-1.5 pt-4 text-[11px] tracking-wide text-slate-400 first:border-0"
          >
            {{ group.title }}
          </div>
          <button
            v-for="item in group.items"
            :key="item.path"
            class="relative flex w-full items-center gap-3 rounded-md px-3 py-2 text-left text-[13px] transition-colors"
            :class="route.path === item.path ? 'bg-slate-800 text-white' : 'text-slate-400 hover:bg-slate-800/60 hover:text-white'"
            @click="router.push(item.path)"
          >
            <span
              v-if="route.path === item.path"
              class="absolute left-0 top-1 bottom-1 w-1 rounded-r bg-blue-500"
            />
            <component :is="item.icon" :size="16" class="text-slate-400" />
            {{ item.label }}
          </button>
        </div>
      </nav>

      <div class="border-t border-slate-800 px-5 py-4 text-[11px] text-slate-500">
        协程调度 · WebSocket 实时推送
      </div>
    </aside>

    <main class="flex min-w-0 flex-1 flex-col">
      <header class="flex h-[60px] shrink-0 items-center justify-between border-b border-slate-200 bg-white px-6">
        <div>
          <div class="flex items-center gap-2 text-[11px] text-slate-400">
            <button class="hover:text-brand" @click="router.push('/dashboard')">首页</button>
            <span>/</span>
            <span class="text-slate-600">{{ title }}</span>
          </div>
          <h1 class="text-[15px] font-semibold text-slate-800">{{ title }}</h1>
        </div>
        <div class="flex items-center gap-4">
          <span class="flex items-center gap-2 text-xs text-slate-500">
            <span class="h-1.5 w-1.5 rounded-full bg-emerald-500" />调度器运行中
          </span>
          <button class="relative rounded-md p-2 text-slate-500 hover:bg-slate-100" title="消息通知">
            <Bell :size="16" />
            <span class="absolute right-1.5 top-1.5 h-1.5 w-1.5 rounded-full bg-brand" />
          </button>
          <div class="relative">
            <button class="flex items-center gap-2 rounded-full bg-slate-50 px-1.5 py-1 text-xs text-slate-700" @click="menuOpen = !menuOpen">
              <span class="grid h-7 w-7 place-items-center rounded-full bg-slate-800 text-[11px] font-semibold text-white">{{ initial }}</span>
              <span class="hidden sm:inline">{{ displayName }}</span>
              <ChevronDown :size="12" />
            </button>
            <div v-if="menuOpen" class="absolute right-0 top-10 z-30 w-44 rounded-lg border border-slate-200 bg-white p-1.5 shadow-lg">
              <div class="border-b border-slate-100 px-2 pb-2">
                <div class="text-sm font-semibold text-slate-800">{{ displayName }}</div>
                <div class="text-[11px] text-slate-500">{{ department }} · {{ role }}</div>
              </div>
              <button class="mt-1 flex w-full items-center gap-2 rounded-md px-2 py-1.5 text-xs text-slate-600 hover:bg-slate-100" @click="menuOpen = false; router.push('/dashboard')">
                <Settings :size="13" /> 平台设置
              </button>
              <button class="flex w-full items-center gap-2 rounded-md px-2 py-1.5 text-xs text-slate-600 hover:bg-slate-100" @click="logout">
                <LogOut :size="13" /> 退出登录
              </button>
            </div>
          </div>
        </div>
      </header>

      <div class="flex-1 overflow-y-auto p-6">
        <RouterView />
      </div>
    </main>
  </div>
</template>
