/* 登录页 */
import { api, setSession } from '../api.js';
import { $, node, toast } from '../ui.js';

export default {
  title: '登录',
  async render(container) {
    container.innerHTML = `
      <div class="login-page">
        <div class="login-card">
          <div class="logo">RPA</div>
          <h1>脚本运行平台</h1>
          <p class="tip">影刀脚本集中管理 · 定时调度 · 并行执行 · 结果通知</p>
          <form id="login-form">
            <div class="field">
              <label>账号</label>
              <input type="text" id="username" value="admin" autocomplete="username" />
            </div>
            <div class="field">
              <label>密码</label>
              <input type="password" id="password" autocomplete="current-password" />
            </div>
            <button class="btn primary block" type="submit" id="login-btn" style="height:38px">登 录</button>
          </form>
          <div class="login-foot">
            首次登录默认账号 <code class="inline">admin</code> / <code class="inline">change-me</code><br/>
            登录后请及时在「系统设置」中修改密码
          </div>
        </div>
      </div>`;

    const form = $('#login-form', container);
    const button = $('#login-btn', container);
    const input = $('#password', container);
    input.focus();

    form.addEventListener('submit', async (ev) => {
      ev.preventDefault();
      const username = $('#username', container).value.trim();
      const password = $('#password', container).value;
      if (!username || !password) {
        toast('请输入账号和密码', 'warn');
        return;
      }
      button.disabled = true;
      button.textContent = '登录中...';
      try {
        const data = await api.post('/api/auth/login', { username, password });
        setSession(data.token, data.user);
        toast('登录成功', 'success');
        location.hash = '#/dashboard';
        if (location.hash === '#/dashboard') window.dispatchEvent(new HashChangeEvent('hashchange'));
      } catch (err) {
        toast(err.message, 'error');
      } finally {
        button.disabled = false;
        button.textContent = '登 录';
      }
    });
  },
};
