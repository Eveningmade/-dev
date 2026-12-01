/* 组织架构与权限：应用授权矩阵 + 用户部门分配 */
import { api } from '../api.js';
import { $, esc, icon, toast } from '../ui.js';

export default {
  title: '权限矩阵',
  async render(container, args, ctx) {
    ctx.setTitle('权限矩阵');
    ctx.setSubtitle('基于部门标签的后端硬隔离：工具发现与执行前双重校验');

    let matrix = null;

    function draw() {
      const depts = (matrix && matrix.departments) || [];
      const pipelines = (matrix && matrix.pipelines) || [];
      const skills = (matrix && matrix.skills) || [];
      const users = (matrix && matrix.users) || [];

      container.innerHTML = `<div class="perm-layout">
        <div class="card">
          <div class="card-head">
            <h3>${icon('key', 16)} 能力授权矩阵</h3>
            <span class="cell-sub">勾选 = 该部门可见并可执行；已分配部门的用户看不到未勾选的任务</span>
          </div>
          <div class="card-body tight">
            <table class="tbl">
              <thead><tr><th>取数任务</th><th>编码</th>${depts.map((d) => `<th style="text-align:center">${esc(d)}</th>`).join('')}<th>状态</th></tr></thead>
              <tbody>
                ${pipelines.map((p) => `<tr data-pipeline="${p.id}">
                  <td class="cell-main">${esc(p.name)}</td>
                  <td><code class="inline">${esc(p.code)}</code></td>
                  ${depts.map((d) => `<td style="text-align:center"><label class="perm-switch"><input type="checkbox" data-tag="${esc(d)}" ${(p.app_tags || []).includes(d) ? 'checked' : ''} /><span></span></label></td>`).join('')}
                  <td><span class="badge ${p.enabled ? 'success' : 'plain'}">${p.enabled ? '启用' : '停用'}</span></td>
                </tr>`).join('')}
              </tbody>
            </table>
          </div>
        </div>

        <div class="card">
          <div class="card-head"><h3>${icon('terminal', 16)} Skill 可见范围</h3><span class="cell-sub">后端组装工具列表时按此字段过滤</span></div>
          <div class="card-body tight">
            <table class="tbl">
              <thead><tr><th>Skill</th><th>中文名</th><th>说明</th><th>可见部门</th></tr></thead>
              <tbody>${skills.map((s) => `<tr>
                <td><code class="inline">${esc(s.name)}</code></td>
                <td class="cell-main">${esc(s.label)}</td>
                <td class="cell-sub">${esc(s.description)}</td>
                <td>${(s.departments || []).length ? s.departments.map((d) => `<span class="badge plain">${esc(d)}</span>`).join(' ') : '<span class="cell-sub">全部部门</span>'}</td>
              </tr>`).join('')}</tbody>
            </table>
          </div>
        </div>

        <div class="card">
          <div class="card-head"><h3>${icon('users', 16)} 用户部门分配</h3><span class="cell-sub">修改后立即影响动态工具发现与数据可见范围</span></div>
          <div class="card-body tight">
            <table class="tbl">
              <thead><tr><th>用户</th><th>账号</th><th>角色</th><th>部门</th><th></th></tr></thead>
              <tbody>${users.map((u) => `<tr data-user="${u.id}">
                <td class="cell-main">${esc(u.display_name || '-')}</td>
                <td>${esc(u.username)}</td>
                <td><span class="badge plain">${esc(u.role)}</span></td>
                <td><select data-user-dept>${['', ...depts].map((d) => `<option value="${esc(d)}" ${u.department === d ? 'selected' : ''}>${d || '未分配（兼容全部）'}</option>`).join('')}</select></td>
                <td><button class="btn xs" data-save-user="${u.id}">保存</button></td>
              </tr>`).join('')}</tbody>
            </table>
          </div>
        </div>
      </div>`;
      bind();
    }

    async function load() {
      try {
        matrix = await api.get('/api/permissions/matrix');
        draw();
      } catch (err) {
        toast('加载权限矩阵失败：' + err.message, 'error');
      }
    }

    function bind() {
      container.querySelectorAll('[data-pipeline]').forEach((row) => {
        row.querySelectorAll('[data-tag]').forEach((box) => {
          box.addEventListener('change', async () => {
            const tags = Array.from(row.querySelectorAll('[data-tag]:checked')).map((el) => el.dataset.tag);
            try {
              await api.put(`/api/permissions/pipelines/${row.dataset.pipeline}/tags`, { tags });
              const pipeline = matrix.pipelines.find((p) => String(p.id) === String(row.dataset.pipeline));
              if (pipeline) pipeline.app_tags = tags;
              toast('授权已更新', 'success');
            } catch (err) {
              toast('更新失败：' + err.message, 'error');
              box.checked = !box.checked;
            }
          });
        });
      });
      container.querySelectorAll('[data-save-user]').forEach((btn) => {
        btn.addEventListener('click', async () => {
          const row = btn.closest('[data-user]');
          const select = row.querySelector('[data-user-dept]');
          try {
            await api.put(`/api/permissions/users/${btn.dataset.saveUser}/department`, { department: select.value });
            const user = matrix.users.find((u) => String(u.id) === String(btn.dataset.saveUser));
            if (user) user.department = select.value;
            toast('用户部门已更新', 'success');
          } catch (err) {
            toast('更新失败：' + err.message, 'error');
          }
        });
      });
    }

    await load();
  },
};
