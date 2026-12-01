import { createRouter, createWebHashHistory } from 'vue-router';
import { getToken } from '@/api';
import MainLayout from '@/layouts/MainLayout.vue';

const router = createRouter({
  history: createWebHashHistory(),
  routes: [
    {
      path: '/login',
      name: 'login',
      component: () => import('@/views/auth/Login.vue'),
      meta: { title: '登录' },
    },
    {
      path: '/',
      component: MainLayout,
      redirect: '/dashboard',
      children: [
        {
          path: 'dashboard',
          name: 'dashboard',
          component: () => import('@/views/dashboard/Dashboard.vue'),
          meta: { title: '总览' },
        },
        {
          path: 'runs',
          name: 'runs',
          component: () => import('@/views/runs/Runs.vue'),
          meta: { title: '执行列表' },
        },
        {
          path: 'assistant',
          name: 'assistant',
          component: () => import('@/views/assistant/Chat.vue'),
          meta: { title: '智能助手' },
        },
        {
          path: 'insights',
          name: 'insights',
          component: () => import('@/views/insights/DataViz.vue'),
          meta: { title: '数据洞察' },
        },
      ],
    },
  ],
});

router.beforeEach((to) => {
  if (to.path !== '/login' && !getToken()) return '/login';
  if (to.path === '/login' && getToken()) return '/dashboard';
  return true;
});

export default router;
