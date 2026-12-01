/* 应用入口：路由 + 布局 */
import { api, clearSession, getToken, getUser } from './api.js';
import { navigate, parseHash } from './router.js';
import { $, esc, icon, node, toast } from './ui.js';
import loginPage from './pages/login.js';
import dashboard from './pages/dashboard.js';
import assistant from './pages/assistant.js';
import insights from './pages/insights.js';
import permissionsPage from './pages/permissions.js';
import scripts from './pages/scripts.js';
import pipelines from './pages/pipelines.js';
import runs from './pages/runs.js';
import schedules from './pages/schedules.js';
import notifications from './pages/notifications.js';
import platforms from './pages/platforms.js';
import accounts from './pages/accounts.js';
import databases from './pages/databases.js';
import connections from './pages/connections.js';
import workers from './pages/workers.js';
import settings from './pages/settings.js';

const NAV = [
  {
    group: '智能交互',
    items: [
      { path: '/assistant', label: '智能助手', icon: 'terminal', page: assistant },
    ],
  },
  {
    group: '后台管理',
    adminOnly: true,
    items: [
      { path: '/dashboard', label: '总览', icon: 'dashboard', page: dashboard },
      { path: '/insights', label: '数据洞察', icon: 'chart', page: insights },
      { path: '/scripts', label: '脚本管理', icon: 'script', page: scripts },
      { path: '/pipelines', label: '接口取数', icon: 'database', page: pipelines },
      { path: '/runs', label: '任务记录', icon: 'run', page: runs },
      { path: '/schedules', label: '定时任务', icon: 'schedule', page: schedules },
      { path: '/board', label: '运行看板', icon: 'chart', loader: () => import('./pages/board.js') },
    ],
  },
  {
    group: '登录与账号',
    items: [
      { path: '/platforms', label: '平台管理', icon: 'link', page: platforms },
      { path: '/accounts', label: '平台账号', icon: 'key', page: accounts },
      { path: '/permissions', label: '权限矩阵', icon: 'users', page: permissionsPage, adminOnly: true },
    ],
  },
  {
    group: '资源配置',
    items: [
      { path: '/notifications', label: '通知配置', icon: 'bell', page: notifications },
      { path: '/databases', label: '数据库配置', icon: 'database', page: databases },
      { path: '/datasources', label: '数据库配置', icon: 'database', page: databases, hidden: true },
      { path: '/connections', label: '数据库连接', icon: 'link', page: connections },
      { path: '/workers', label: '执行节点', icon: 'server', page: workers },
    ],
  },
  {
    group: '系统',
    items: [{ path: '/settings', label: '系统设置', icon: 'settings', page: settings, adminOnly: true }],
  },
];

const ALL_ITEMS = NAV.flatMap((group) => group.items);

let cleanupFn = null;
let systemInfo = {};

async function renderLogin() {
  const root = document.getElementById('app');
  root.className = 'app-root';
  root.innerHTML = '';
  root.appendChild(node('<div id="login-host"></div>'));
  await loginPage.render($('#login-host', root), []);
}

function sidebarHtml(activePath) {
  const user = getUser() || {};
  const current = activePath === '/datasources' ? '/databases' : activePath; // 旧链接兼容
  const groups = NAV.map((group) => {
    if (group.adminOnly && user.role !== 'admin') return '';
    const items = group.items
      .filter((item) => !item.hidden && (!item.adminOnly || user.role === 'admin'))
      .map(
        (item) => `<div class="nav-item ${item.path === current ? 'active' : ''}" data-path="${item.path}">
          ${icon(item.icon)}
          <span class="label">${esc(item.label)}</span>
        </div>`
      )
      .join('');
    if (!items) return '';
    return `<div class="nav-group-title">${esc(group.group)}</div>${items}`;
  }).join('');

  const urls = (systemInfo.access_urls || []).map((u) => `<div><code>${esc(u)}</code></div>`).join('');
  return `<aside class="sidebar">
    <div class="brand">
      <div class="brand-logo">RPA</div>
      <div class="brand-text"><b>脚本运行平台</b><span>Script Runner</span></div>
    </div>
    <nav class="nav">${groups}</nav>
    <div class="sidebar-foot">
      <div>局域网访问地址</div>
      ${urls || '<div><code>加载中…</code></div>'}
      <div style="margin-top:6px">v${esc(systemInfo.version || '1.0.0')}</div>
    </div>
  </aside>`;
}

async function renderLayout(item, args) {
  const root = document.getElementById('app');
  const user = getUser() || {};
  root.className = 'app-root';
  root.innerHTML = `<div class="layout">
      ${sidebarHtml(item.path)}
      <div class="main">
        <div class="topbar">
          <div class="topbar-left">
            <div class="breadcrumb"><button class="crumb-link" data-crumb="/dashboard">首页</button><span>/</span><b>${esc(item.label)}</b></div>
            <h2 id="page-title">${esc(item.label)}</h2>
            <div class="sub" id="page-sub"></div>
          </div>
          <div class="topbar-right">
            <span class="env-status"><i></i>调度器运行中</span>
            <button class="btn sm ghost icon-btn" id="btn-notifications" title="消息通知">${icon('bell', 15)}<span class="notify-dot"></span></button>
            <div class="user-menu-wrap">
              <button class="user-chip" id="btn-user-menu">
                <span class="avatar">${esc((user.display_name || user.username || '?').slice(0, 1).toUpperCase())}</span>
                <span class="user-chip-name">${esc(user.display_name || user.username || '')}</span>
                ${icon('chevron-down', 12)}
              </button>
              <div class="user-dropdown" id="user-dropdown" hidden>
                <div class="user-dropdown-head">
                  <b>${esc(user.display_name || user.username || '')}</b>
                  <span>${esc({ admin: '管理员', operator: '操作员', viewer: '只读' }[user.role] || user.role || '')}</span>
                </div>
                <button data-menu="refresh">${icon('refresh', 14)} 刷新页面</button>
                <button data-menu="logout">${icon('logout', 14)} 退出登录</button>
              </div>
            </div>
          </div>
        </div>
        <div class="content" id="page-content"></div>
      </div>
    </div>`;

  $('.nav').addEventListener('click', (ev) => {
    const target = ev.target.closest('.nav-item');
    if (target) navigate(target.dataset.path);
  });
  const crumb = $('.crumb-link');
  if (crumb) crumb.addEventListener('click', () => navigate('/dashboard'));
  const notificationBtn = $('#btn-notifications');
  if (notificationBtn) notificationBtn.addEventListener('click', () => navigate('/notifications'));
  const userBtn = $('#btn-user-menu');
  const dropdown = $('#user-dropdown');
  if (userBtn && dropdown) {
    const closeDropdown = () => { dropdown.hidden = true; };
    userBtn.addEventListener('click', (ev) => {
      ev.stopPropagation();
      dropdown.hidden = !dropdown.hidden;
      if (!dropdown.hidden) window.addEventListener('click', closeDropdown, { once: true });
    });
    dropdown.querySelectorAll('[data-menu]').forEach((btn) => {
      btn.addEventListener('click', () => {
        if (btn.dataset.menu === 'logout') {
          clearSession();
          location.hash = '#/login';
          render();
        } else {
          closeDropdown();
          render(true);
        }
      });
    });
  }

  if (!item.page && item.loader) {
    const module = await item.loader();
    item.page = module.default;
  }
  const page = item.page;
  const content = $('#page-content');
  try {
    const cleanup = await page.render(content, args, {
      setSubtitle: (text) => {
        const el = $('#page-sub');
        if (el) el.innerHTML = text;
      },
      setTitle: (text) => {
        const el = $('#page-title');
        if (el) el.textContent = text;
      },
    });
    // 渲染期间已经切走 / 被踢到登录页时，页面内部的定时器要立刻停掉，
    // 否则旧页面会在后台一直轮询（登录态失效时会变成持续 401）
    if (typeof cleanup === 'function' && (parseHash().path !== item.path || !getToken())) {
      try {
        cleanup();
      } catch (e) {
        /* ignore */
      }
      cleanupFn = null;
    } else {
      cleanupFn = cleanup;
    }
  } catch (err) {
    content.innerHTML = `<div class="card"><div class="card-body">
        <div class="hint-bar danger">${icon('warn')}<span>页面加载失败：${esc(err.message)}</span></div></div></div>`;
  }
}

async function render(force = false) {
  const { path, args } = parseHash();
  if (!getToken() || !getUser()) {
    if (cleanupFn) cleanupFn();
    cleanupFn = null;
    await renderLogin();
    return;
  }
  const item = ALL_ITEMS.find((x) => x.path === path) || ALL_ITEMS[0];
  if (item.adminOnly && (getUser() || {}).role !== 'admin') {
    toast('该页面仅管理员可访问', 'warn');
    navigate('/dashboard');
    return;
  }
  if (cleanupFn) {
    try {
      cleanupFn();
    } catch (e) {
      /* ignore */
    }
    cleanupFn = null;
  }
  if (!systemInfo.version || force) {
    try {
      systemInfo = await api.get('/api/system/info');
    } catch (e) {
      systemInfo = {};
    }
  }
  await renderLayout(item, args);
}

let booted = false;
function boot() {
  if (booted) return;
  booted = true;
  render();
}

window.addEventListener('hashchange', () => render());
window.addEventListener('DOMContentLoaded', boot);
if (document.readyState !== 'loading') boot();

export { render, navigate };
