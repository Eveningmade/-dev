import { defineStore } from 'pinia';
import { api } from '@/api';
import { clearToken, getToken, setToken } from '@/api/request';

export const useUserStore = defineStore('user', {
  state: () => ({
    token: getToken(),
    profile: null,
    loading: false,
  }),
  getters: {
    displayName: (state) => state.profile?.display_name || state.profile?.username || '用户',
    role: (state) => state.profile?.role || 'admin',
    isAdmin: (state) => !state.profile?.role || state.profile.role === 'admin',
    department: (state) => state.profile?.department || '未分配部门',
  },
  actions: {
    async login(username, password) {
      const data = await api.login(username, password);
      setToken(data.token);
      this.token = data.token;
      await this.loadProfile();
      return data;
    },
    async loadProfile() {
      this.loading = true;
      try {
        this.profile = await api.me();
        return this.profile;
      } finally {
        this.loading = false;
      }
    },
    logout() {
      clearToken();
      this.token = '';
      this.profile = null;
    },
  },
});
