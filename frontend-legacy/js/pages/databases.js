/* 数据库配置：维护数据库连接参数（类型 / 地址 / 账号密码 / 只读），并测试连接 */
import { api, canEdit } from '../api.js';
import { $, confirmBox, esc, icon, jsonPretty, openModal, toast } from '../ui.js';
import { navigate } from '../router.js';

function statusCell(d) {
  if (d.connected) {
    return `<span class="badge success">已连接</span>
      <div class="cell-sub">${esc(d.last_test_at || '')}</div>`;
  }
  if (d.last_test_ok === false) {
    return `<span class="badge failed">连接失败</span>
      <div class="cell-sub" title="${esc(d.last_test_msg || '')}">${esc((d.last_test_msg || '').slice(0, 40))}</div>`;
  }
  return `<span class="badge">未连接</span>
    <div class="cell-sub">点「测试连接」建立连接</div>`;
}

export default {
  title: '数据库配置',
  async render(container, args, ctx) {
    let kinds = [];

    async function load() {
      const [list, kindList] = await Promise.all([api.get('/api/datasources'), api.get('/api/datasources/kinds')]);
      kinds = kindList;
      const editable = canEdit();
      const readyKinds = kinds.filter((k) => k.driver_ready);
      const missingKinds = kinds.filter((k) => !k.driver_ready);
      const driverBar = missingKinds.length
        ? `<div class="hint-bar warn">${icon('warn')}<span>本机缺少数据库驱动：
             ${missingKinds.map((k) => `${esc(k.label)}（${esc(k.driver)}）`).join('、')}。
             请在平台所在机器执行 <code class="inline">pip install -r backend/requirements.txt</code></span></div>`
        : `<div class="hint-bar">${icon('check')}<span>数据库驱动已内置：
             ${readyKinds
               .filter((k) => k.value !== 'sqlite')
               .map((k) => `${esc(k.label)} · ${esc(k.driver)} ${esc(k.driver_version || '')}`.trim())
               .join('　')}　SQLite · Python 内置</span></div>`;

      const kindOf = (value) => kinds.find((k) => k.value === value) || {};
      const kindLabel = (value) => kindOf(value).label || value;

      container.innerHTML = `
        <div class="hint-bar">${icon('info')}<span>
          这里只维护<b>连接参数</b>（数据库类型、地址、账号密码）并测试连接；
          连接成功后到「数据库连接」里写 SQL、看表结构，或在「脚本管理 → 新建 SQL 任务」里选它做定时任务。
          默认开启只读保护，防止误操作生产库。
        </span></div>
        ${driverBar}

        <div class="toolbar">
          <button class="btn primary" id="btn-new" ${editable ? '' : 'disabled'}>${icon('plus', 15)} 新增数据库配置</button>
          <div class="spacer"></div>
          <button class="btn" id="btn-conn">${icon('link', 15)} 去「数据库连接」</button>
          <button class="btn" id="btn-refresh">${icon('refresh', 15)} 刷新</button>
        </div>

        <div class="card">
          <div class="card-body tight">
            <div class="table-wrap">
              <table class="tbl" style="min-width:1180px">
                <thead><tr>
                  <th style="min-width:170px">名称</th><th style="min-width:120px">类型</th><th>连接地址</th><th>数据库</th>
                  <th>账号</th><th style="min-width:140px">连接状态</th><th>权限</th><th>被引用</th>
                  <th>启用</th><th style="width:250px">操作</th>
                </tr></thead>
                <tbody>
                  ${
                    list.length
                      ? list
                          .map(
                            (d) => `<tr>
                      <td><div class="cell-main">${esc(d.name)}</div>
                          <div class="cell-sub">${esc(d.remark || '')}</div></td>
                      <td><span class="badge plain">${esc(kindLabel(d.kind))}</span>
                          ${
                            kindOf(d.kind).driver_ready === false
                              ? '<div class="cell-sub" style="color:var(--danger)">驱动未安装</div>'
                              : `<div class="cell-sub">${esc(kindOf(d.kind).driver || '')} ${esc(kindOf(d.kind).driver_version || '')}</div>`
                          }</td>
                      <td class="mono">${esc(d.host || '-')}${d.port ? ':' + esc(d.port) : ''}</td>
                      <td class="mono">${esc(d.database || '-')}</td>
                      <td class="mono">${esc(d.username || '-')}
                          ${d.password_set ? '' : '<div class="cell-sub" style="color:var(--danger)">未设置密码</div>'}</td>
                      <td>${statusCell(d)}</td>
                      <td>${d.read_only ? '<span class="badge success">只读</span>' : '<span class="badge failed">可写</span>'}</td>
                      <td>${d.script_count ? `<span class="badge plain primary">${d.script_count} 个任务</span>` : ''}
                          ${d.pipeline_count ? `<span class="badge plain">${d.pipeline_count} 条管道</span>` : ''}
                          ${!d.script_count && !d.pipeline_count ? '<span class="cell-sub">未使用</span>' : ''}</td>
                      <td>${d.enabled ? '<span class="badge success">启用</span>' : '<span class="badge">停用</span>'}</td>
                      <td>
                        <button class="btn xs primary" data-test="${d.id}">连接测试</button>
                        <button class="btn xs" data-edit="${d.id}" ${editable ? '' : 'disabled'}>${icon('edit', 13)} 编辑</button>
                        <button class="btn xs danger" data-del="${d.id}" ${editable ? '' : 'disabled'}>${icon('trash', 13)}</button>
                      </td>
                    </tr>`
                          )
                          .join('')
                      : `<tr><td colspan="10"><div class="empty">还没有数据库配置，点「新增数据库配置」填写 MySQL / SQL Server 等连接信息</div></td></tr>`
                  }
                </tbody>
              </table>
            </div>
          </div>
        </div>`;

      const okCount = list.filter((d) => d.connected).length;
      ctx.setSubtitle(`共 ${list.length} 个配置，已连接 ${okCount} 个`);

      const editor = (item) => {
        const kindOptions = kinds.map((k) => ({ value: k.value, label: `${k.label}（驱动 ${k.driver}）` }));
        const driverHint = (value) => {
          const kind = kindOf(value);
          if (kind.driver_ready === false) {
            return `<div class="hint-bar warn" style="margin:6px 0 0">${icon('warn')}<span>
              ${esc(kind.label)} 的驱动未安装：请在平台所在机器执行
              <code class="inline">${esc(kind.install_hint || `pip install ${kind.driver}`)}</code></span></div>`;
          }
          return `<div class="help">驱动已就绪：${esc(kind.driver)} ${esc(kind.driver_version || '')}${
            kind.value === 'sqlite' ? '（Python 内置）' : ''
          }</div>`;
        };
        openModal({
          title: item ? `编辑数据库配置：${item.name}` : '新增数据库配置',
          width: 'wide',
          body: `
            <div class="hint-bar">${icon('info')}<span>
              先填连接参数 → 点「保存并测试连接」→ 连接成功后到「数据库连接」页选中它就能直接写 SQL。
              密码使用对称加密存储，界面不回显。
            </span></div>
            <div class="form-grid">
              <div class="field"><label>名称 <span class="required">*</span></label>
                <input type="text" data-field="name" value="${esc(item ? item.name : '')}" placeholder="例如：公司主库 / 电商数据仓"></div>
              <div class="field"><label>数据库类型</label>
                <select data-field="kind">${kindOptions
                  .map((o) => `<option value="${o.value}" ${item && item.kind === o.value ? 'selected' : ''}>${esc(o.label)}</option>`)
                  .join('')}</select>
                <div class="help">切换类型会自动填默认端口</div>
                <div id="ds-driver"></div></div>
              <div class="field"><label>主机 / IP</label>
                <input type="text" data-field="host" value="${esc(item ? item.host : '')}" placeholder="127.0.0.1"></div>
              <div class="field"><label>端口</label>
                <input type="number" data-field="port" value="${esc(item ? item.port : 3306)}"></div>
              <div class="field"><label>数据库名</label>
                <input type="text" data-field="database" value="${esc(item ? item.database : '')}" placeholder="business_db"></div>
              <div class="field"><label>用户名</label>
                <input type="text" data-field="username" value="${esc(item ? item.username : '')}"></div>
              <div class="field"><label>密码${item && item.password_set ? '（留空表示不修改）' : ''}</label>
                <input type="password" data-field="password" autocomplete="new-password"></div>
              <div class="field"><label>备注</label>
                <input type="text" data-field="remark" value="${esc(item ? item.remark : '')}"></div>
              <div class="field full"><label>高级选项(JSON，可留空)</label>
                <textarea data-field="options" rows="3">${esc(jsonPretty(item ? item.options : {}))}</textarea>
                <div class="help">例如 Oracle 的 <code class="inline">{"service_name":"ORCL"}</code>、MySQL 的
                  <code class="inline">{"query":"charset=utf8mb4"}</code>、SQL Server 的
                  <code class="inline">{"schema":"dbo"}</code>；SQL Server 默认
                  <code class="inline">charset=utf8</code>（中文写入按列的排序规则落库、读取自动还原），
                  如需按 cp936 直接连可写 <code class="inline">{"charset":"cp936"}</code></div></div>
              <label class="checkline full"><input type="checkbox" data-field="read_only" ${!item || item.read_only ? 'checked' : ''}>
                只读保护（禁止执行 insert / update / delete / drop 等写操作）</label>
              <label class="checkline full"><input type="checkbox" data-field="enabled" ${!item || item.enabled ? 'checked' : ''}> 启用</label>
            </div>
            <div id="ds-test-msg" style="margin-top:12px"></div>`,
          footer: `<button class="btn" data-close>取消</button>
                   <button class="btn" id="ds-test">${icon('link', 14)} 保存并测试连接</button>
                   <button class="btn primary" id="ds-save">保存</button>`,
          onMount({ root, close }) {
            const kindEl = $('[data-field="kind"]', root);
            const portEl = $('[data-field="port"]', root);
            const driverEl = $('#ds-driver', root);
            const showDriver = () => {
              if (driverEl) driverEl.innerHTML = driverHint(kindEl.value);
            };
            showDriver();
            kindEl.addEventListener('change', () => {
              const meta = kinds.find((k) => k.value === kindEl.value);
              const current = Number(portEl.value) || 0;
              const defaults = kinds.map((k) => k.default_port).filter(Boolean);
              if (!current || defaults.includes(current)) portEl.value = (meta || {}).default_port || 0;
              showDriver();
            });

            const collect = () => {
              let options = {};
              try {
                options = JSON.parse($('[data-field="options"]', root).value || '{}');
              } catch (e) {
                options = null;
              }
              if (options === null) throw new Error('高级选项不是合法 JSON');
              return {
                name: $('[data-field="name"]', root).value.trim(),
                kind: kindEl.value,
                host: $('[data-field="host"]', root).value.trim(),
                port: Number(portEl.value) || 0,
                database: $('[data-field="database"]', root).value.trim(),
                username: $('[data-field="username"]', root).value.trim(),
                password: $('[data-field="password"]', root).value,
                remark: $('[data-field="remark"]', root).value.trim(),
                options,
                read_only: $('[data-field="read_only"]', root).checked,
                enabled: $('[data-field="enabled"]', root).checked,
              };
            };
            const message = (html) => {
              $('#ds-test-msg', root).innerHTML = html;
            };
            const save = async () => {
              const payload = collect();
              if (!payload.name) throw new Error('请填写名称');
              const saved = item
                ? await api.put('/api/datasources/' + item.id, payload)
                : await api.post('/api/datasources', payload);
              item = saved;
              return saved;
            };

            $('#ds-test', root).addEventListener('click', async () => {
              const btn = $('#ds-test', root);
              btn.disabled = true;
              message(`<div class="hint-bar">${icon('refresh')}<span>正在保存并连接…</span></div>`);
              try {
                const saved = await save();
                const result = await api.post(`/api/datasources/${saved.id}/connect`);
                message(
                  result.ok
                    ? `<div class="hint-bar">${icon('check')}<span>连接成功，库内共 ${result.tables} 张表。
                        到「数据库连接」页即可写 SQL，或在「脚本管理 → 新建 SQL 任务」里选它做定时任务。</span></div>`
                    : `<div class="hint-bar danger">${icon('warn')}<span>连接失败：${esc(result.message)}</span></div>`
                );
                toast(result.message, result.ok ? 'success' : 'error', 5000);
                load();
              } catch (err) {
                message(`<div class="hint-bar danger">${icon('warn')}<span>${esc(err.message)}</span></div>`);
              } finally {
                btn.disabled = false;
              }
            });
            $('#ds-save', root).addEventListener('click', async () => {
              try {
                await save();
                close();
                toast('已保存', 'success');
                load();
              } catch (err) {
                toast(err.message, 'error');
              }
            });
          },
        });
      };

      $('#btn-new', container).addEventListener('click', () => editor(null));
      $('#btn-refresh', container).addEventListener('click', load);
      $('#btn-conn', container).addEventListener('click', () => navigate('/connections'));
      container.querySelectorAll('[data-edit]').forEach((btn) =>
        btn.addEventListener('click', () => editor(list.find((d) => String(d.id) === btn.dataset.edit)))
      );
      container.querySelectorAll('[data-test]').forEach((btn) =>
        btn.addEventListener('click', async () => {
          btn.disabled = true;
          btn.textContent = '连接中…';
          try {
            const result = await api.post(`/api/datasources/${btn.dataset.test}/connect`);
            toast(
              result.ok ? `连接成功，库内共 ${result.tables} 张表` : `连接失败：${result.message}`,
              result.ok ? 'success' : 'error',
              6000
            );
          } catch (err) {
            toast(err.message, 'error');
          } finally {
            btn.disabled = false;
            btn.textContent = '连接测试';
            load();
          }
        })
      );
      container.querySelectorAll('[data-del]').forEach((btn) =>
        btn.addEventListener('click', async () => {
          const ds = list.find((d) => String(d.id) === btn.dataset.del);
          const used = (ds.script_count || 0) + (ds.pipeline_count || 0);
          const tip = used
            ? `该库正被 ${ds.script_count || 0} 个任务、${ds.pipeline_count || 0} 条取数管道使用，删除后它们会执行失败。`
            : '删除后不可恢复。';
          const ok = await confirmBox(`删除数据库配置「${esc(ds.name)}」？${tip}`, { danger: true, okText: '删除' });
          if (!ok) return;
          await api.del('/api/datasources/' + ds.id);
          toast('已删除', 'success');
          load();
        })
      );
    }

    await load();
    return null;
  },
};
