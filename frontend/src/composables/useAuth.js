import { computed } from 'vue';
import { useRouter } from 'vue-router';
import { useUserStore } from '@/stores/user';

/**
 * 认证与权限：登录、登出、拉取用户信息。
 * 页面不再直接操作 localStorage / token。
 */
export function useAuth() {
  const store = useUserStore();
  const router = useRouter();

  const profile = computed(() => store.profile);
  const isAdmin = computed(() => store.isAdmin);
  const displayName = computed(() => store.displayName);

  async function login(username, password) {
    await store.login(username, password);
    router.push('/dashboard');
  }

  function logout() {
    store.logout();
    router.push('/login');
  }

  /** 进入需要登录的页面时调用；失败则回登录页 */
  async function ensureProfile() {
    if (store.profile) return store.profile;
    try {
      return await store.loadProfile();
    } catch {
      logout();
      return null;
    }
  }

  return { store, profile, isAdmin, displayName, login, logout, ensureProfile };
}
