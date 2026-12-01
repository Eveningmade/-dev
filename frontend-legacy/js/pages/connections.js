/* 数据库连接：写 SQL 查询数据 / 看表结构 / 用这条连接建 SQL 任务 */
import { api, canEdit } from '../api.js';
import { $, confirmBox, esc, icon, openModal, toast } from '../ui.js';
import { navigate } from '../router.js';
import { loadDatasources, openSqlTaskDialog } from './sql_task.js';

function renderResult(data) {
  if (!data.columns || !data.columns.length) {
    return `<div class="hint-bar">${icon('check')}<span>执行成功，影响行数：${data.rowcount}</span></div>`;
  }
  return `<div class="table-wrap" style="max-height:360px;overflow:auto"><table class="tbl">
      <thead><tr>${data.columns.map((c) => `<th>${esc(c)}</th>`).join('')}</tr></thead>
      <tbody>
        ${data.rows
          .map((row) => `<tr>${row.map((v) => `<td class="mono">${esc(v === null ? 'NULL' : v)}</td>`).join('')}</tr>`)
          .join('')}
      </tbody>
    </table></div>
    <div class="cell-sub" style="margin-top:8px">返回 ${data.rowcount} 行${data.truncated ? '（已截断）' : ''}</div>`;
}

export default {
  title: '数据库连接',
  async render(container, args, ctx) {
    let filter = 'all';
    const editable = canEdit();

    async function load() {
      const list = await loadDatasources();
      const shown = list.filter((d) => (filter === 'all' ? true : filter === 'on' ? d.connected : !d.connected));

      container.innerHTML = `
        <div class="hint-bar">${icon('info')}<span>
          这里是可以直接使用的<b>数据库连接</b>（来自「数据库配置」）。选一条连接即可写 SQL 查数、看表结构，
          或点「新建 SQL 任务」把它变成可定时运行的任务；任务里还能随时改 SQL。
        </span></div>

        <div class="toolbar">
          <div class="tabs" style="margin:0">
            <div class="tab ${filter === 'all' ? 'active' : ''}" data-filter="all">全部 ${list.length}</div>
            <div class="tab ${filter === 'on' ? 'active' : ''}" data-filter="on">已连接 ${list.filter((d) => d.connected).length}</div>
            <div class="tab ${filter === 'off' ? 'active' : ''}" data-filter="off">未连接 ${list.filter((d) => !d.connected).length}</div>
          </div>
          <div class="spacer"></div>
          <button class="btn primary" id="btn-new-task" ${editable ? '' : 'disabled'}>${icon('plus', 15)} 新建 SQL 任务</button>
          <button class="btn" id="btn-db">${icon('database', 15)} 数据库配置</button>
          <button class="btn" id="btn-refresh">${icon('refresh', 15)} 刷新</button>
        </div>

        <div class="card">
          <div class="card-body tight">
            <div class="table-wrap">
              <table class="tbl" style="min-width:1080px">
                <thead><tr>
                  <th style="min-width:220px">连接</th><th style="min-width:150px">状态</th><th>库 / 账号</th>
                  <th style="min-width:130px">被引用</th><th style="width:330px">操作</th>
                </tr></thead>
                <tbody>
                  ${
                    shown.length
                      ? shown
                          .map(
                            (d) => `<tr>
                      <td><div class="cell-main">${esc(d.name)}</div>
                          <div class="cell-sub mono">${esc(d.host || '-')}${d.port ? ':' + esc(d.port) : ''} ·
                            ${esc(d.kind_label)}${d.read_only ? ' · 只读' : ' · 可写'}</div></td>
                      <td>${
                        d.connected
                          ? `<span class="badge success">已连接</span><div class="cell-sub">${esc(d.last_test_at || '')}</div>`
                          : d.last_test_ok === false
                          ? `<span class="badge failed">连接失败</span>
                             <div class="cell-sub" title="${esc(d.last_test_msg || '')}">${esc((d.last_test_msg || '').slice(0, 46))}</div>`
                          : `<span class="badge">未连接</span><div class="cell-sub">点「连接」试试</div>`
                      }</td>
                      <td class="mono">${esc(d.database || '-')}
                          <div class="cell-sub">${esc(d.username || '-')}</div></td>
                      <td>${d.script_count ? `<span class="badge plain primary">${d.script_count} 个任务</span>` : ''}
                          ${d.pipeline_count ? `<span class="badge plain">${d.pipeline_count} 条管道</span>` : ''}
                          ${!d.script_count && !d.pipeline_count ? '<span class="cell-sub">未使用</span>' : ''}</td>
                      <td>
                        <button class="btn xs primary" data-conn="${d.id}">${d.connected ? '重连' : '连接'}</button>
                        <button class="btn xs" data-drop="${d.id}" ${d.connected ? '' : 'disabled'}>断开</button>
                        <button class="btn xs" data-sql="${d.id}">${icon('terminal', 13)} SQL 查询</button>
                        <button class="btn xs" data-task="${d.id}" ${editable ? '' : 'disabled'}>${icon('plus', 13)} SQL 任务</button>
                      </td>
                    </tr>`
                          )
                          .join('')
                      : `<tr><td colspan="5"><div class="empty">${
                          list.length ? '没有符合筛选条件的连接' : '还没有数据库配置，先去「数据库配置」新增一个'
                        }</div></td></tr>`
                  }
                </tbody>
              </table>
            </div>
          </div>
        </div>`;

      ctx.setSubtitle(`共 ${list.length} 条连接，已连接 ${list.filter((d) => d.connected).length} 条`);

      const sqlConsole = (ds) => {
        openModal({
          title: `SQL 查询 · ${ds.name}`,
          width: 'xwide',
          body: `
            ${ds.read_only ? `<div class="hint-bar warn">${icon('warn')}<span>该数据库开启了只读保护，只能执行查询语句。</span></div>` : ''}
            <div class="field"><label>SQL 语句</label>
              <textarea id="sql-text" rows="6" class="mono" placeholder="SELECT * FROM orders WHERE created_at >= :start LIMIT 50"></textarea>
              <div class="help">支持命名参数 :name，可在下方以 JSON 传参；结果最多返回 500 行。</div></div>
            <div class="field"><label>参数(JSON)</label>
              <input type="text" id="sql-params" value="{}"></div>
            <div class="row">
              <button class="btn primary" id="sql-run">${icon('play', 14)} 执行</button>
              <button class="btn" id="sql-tables">查看表列表</button>
              <div class="spacer"></div>
              <button class="btn" id="sql-to-task">${icon('plus', 14)} 存为 SQL 任务</button>
              <span class="cell-sub" id="sql-state"></span>
            </div>
            <div id="sql-result" style="margin-top:16px"></div>`,
          footer: `<button class="btn" data-close>关闭</button>`,
          onMount({ root }) {
            const result = $('#sql-result', root);
            $('#sql-run', root).addEventListener('click', async () => {
              let params = {};
              try {
                params = JSON.parse($('#sql-params', root).value || '{}');
              } catch (e) {
                toast('参数不是合法 JSON', 'warn');
                return;
              }
              $('#sql-state', root).textContent = '执行中…';
              try {
                const data = await api.post(`/api/datasources/${ds.id}/query`, {
                  sql: $('#sql-text', root).value,
                  params,
                });
                result.innerHTML = renderResult(data);
                $('#sql-state', root).textContent = '执行完成';
              } catch (err) {
                result.innerHTML = `<div class="hint-bar danger">${icon('warn')}<span>${esc(err.message)}</span></div>`;
                $('#sql-state', root).textContent = '执行失败';
              }
            });
            $('#sql-tables', root).addEventListener('click', async () => {
              try {
                const tables = await api.get(`/api/datasources/${ds.id}/tables`);
                result.innerHTML = `<div class="dot-list">${tables
                  .map((t) => `<span class="tag" style="cursor:pointer" data-table="${esc(t.name)}">${esc(t.name)}</span>`)
                  .join('')}</div>
                  <div class="cell-sub" style="margin-top:8px">点击表名可查看字段</div>`;
                result.querySelectorAll('[data-table]').forEach((tag) =>
                  tag.addEventListener('click', async () => {
                    const columns = await api.get(
                      `/api/datasources/${ds.id}/describe?table=${encodeURIComponent(tag.dataset.table)}`
                    );
                    result.innerHTML = `<div class="table-wrap"><table class="tbl">
                        <thead><tr><th>字段</th><th>类型</th><th>可空</th><th>注释</th></tr></thead>
                        <tbody>${columns
                          .map(
                            (c) => `<tr><td class="mono">${esc(c.name)}</td><td class="mono">${esc(c.type)}</td>
                              <td>${c.nullable ? '是' : '否'}</td><td>${esc(c.comment || '')}</td></tr>`
                          )
                          .join('')}</tbody></table></div>`;
                  })
                );
              } catch (err) {
                result.innerHTML = `<div class="hint-bar danger">${icon('warn')}<span>${esc(err.message)}</span></div>`;
              }
            });
            $('#sql-to-task', root).addEventListener('click', async () => {
              const sql = $('#sql-text', root).value;
              if (!sql.trim()) {
                toast('请先写一条 SQL', 'warn');
                return;
              }
              await openSqlTaskDialog({ datasourceId: ds.id, sql, onSaved: load });
            });
          },
        });
      };

      container.querySelectorAll('[data-filter]').forEach((tab) =>
        tab.addEventListener('click', () => {
          filter = tab.dataset.filter;
          load();
        })
      );
      $('#btn-refresh', container).addEventListener('click', load);
      $('#btn-db', container).addEventListener('click', () => navigate('/databases'));
      $('#btn-new-task', container).addEventListener('click', () => openSqlTaskDialog({ onSaved: load }));
      container.querySelectorAll('[data-task]').forEach((btn) =>
        btn.addEventListener('click', () =>
          openSqlTaskDialog({ datasourceId: btn.dataset.task, onSaved: load })
        )
      );
      container.querySelectorAll('[data-sql]').forEach((btn) =>
        btn.addEventListener('click', () => sqlConsole(list.find((d) => String(d.id) === btn.dataset.sql)))
      );
      container.querySelectorAll('[data-conn]').forEach((btn) =>
        btn.addEventListener('click', async () => {
          btn.disabled = true;
          btn.textContent = '连接中…';
          try {
            const result = await api.post(`/api/datasources/${btn.dataset.conn}/connect`);
            toast(
              result.ok ? `连接成功，库内共 ${result.tables} 张表` : `连接失败：${result.message}`,
              result.ok ? 'success' : 'error',
              6000
            );
          } catch (err) {
            toast(err.message, 'error');
          } finally {
            load();
          }
        })
      );
      container.querySelectorAll('[data-drop]').forEach((btn) =>
        btn.addEventListener('click', async () => {
          const ds = list.find((d) => String(d.id) === btn.dataset.drop);
          const ok = await confirmBox(`断开「${esc(ds.name)}」的连接？任务下次使用时会自动重连。`, { okText: '断开' });
          if (!ok) return;
          await api.post(`/api/datasources/${ds.id}/disconnect`);
          toast('已断开', 'success');
          load();
        })
      );
    }

    await load();
    return null;
  },
};
