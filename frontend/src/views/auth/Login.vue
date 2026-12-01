<script setup>
import { ref } from 'vue';
import { Sparkles } from 'lucide-vue-next';
import { useAuth } from '@/composables/useAuth';
import { Button, Input } from '@/components/ui';

const { login } = useAuth();
const username = ref('');
const password = ref('');
const error = ref('');
const busy = ref(false);

async function submit() {
  busy.value = true;
  error.value = '';
  try {
    await login(username.value.trim(), password.value);
  } catch (err) {
    error.value = err.message;
  } finally {
    busy.value = false;
  }
}
</script>

<template>
  <div class="flex min-h-screen items-center justify-center bg-slate-50 px-6">
    <div class="sp-card w-full max-w-sm">
      <div class="border-b border-slate-200 p-6">
        <div class="mb-3 grid h-10 w-10 place-items-center rounded-md bg-slate-900 text-white">
          <Sparkles :size="18" />
        </div>
        <h1 class="text-xl font-semibold text-slate-800">智能助手</h1>
        <p class="mt-1 text-sm text-slate-500">使用平台账号登录 RPA 调度平台</p>
      </div>
      <form class="space-y-4 p-6" @submit.prevent="submit">
        <div class="space-y-1.5">
          <label class="text-sm text-slate-600">用户名</label>
          <Input v-model="username" autofocus required />
        </div>
        <div class="space-y-1.5">
          <label class="text-sm text-slate-600">密码</label>
          <Input v-model="password" type="password" required />
        </div>
        <p v-if="error" class="text-sm text-red-700">{{ error }}</p>
        <Button type="submit" class="w-full" :disabled="busy">{{ busy ? '登录中…' : '登录' }}</Button>
      </form>
    </div>
  </div>
</template>
