/* 脚本管理：导入 / 转换 / 编辑 / 运行 / 导出 */
import { api, canEdit, download, qs } from '../api.js';
import {
  $,
  $$,
  confirmBox,
  copyText,
  esc,
  fmtBytes,
  fmtDuration,
  fmtTime,
  formModal,
  icon,
  jsonPretty,
  node,
  openModal,
  parseJsonSafe,
  showJson,
  statusBadge,
  toast,
  typeBadge,
  TYPE_TEXT,
} from '../ui.js';
import { navigate } from '../router.js';
import {
  datasourceConnected,
  datasourceLabel,
  datasourceOptions,
  loadDatasources,
  openSqlTaskDialog,
} from './sql_task.js';

const IMPORT_FIELDS = [
  { name: 'name', label: '脚本名称', placeholder: '留空则使用文件名' },
  { name: 'category', label: '分组', default: '默认分组' },
  { name: 'type', label: '类型', type: 'select', options: [
    { value: '', label: '自动识别（推荐）' },
    { value: 'python', label: 'Python 脚本' },
    { value: 'yingdao', label: '影刀流程' },
    { value: 'sql', label: 'SQL 语句' },
  ], help: '影刀导出的项目包(.zip)一般会自动识别为影刀流程' },
  { name: 'tags', label: '标签', help: '逗号分隔，便于检索' },
  { name: 'entrypoint', label: '入口文件', help: '留空自动识别，例如 main.py 或 流程.ybot' },
  { name: 'worker_tags', label: '指定运行标签', help: '留空=任意节点；如 yingdao 表示只在装有影刀的节点上运行' },
  { name: 'timeout_seconds', label: '超时时间(秒)', type: 'number', default: 1800 },
  { name: 'concurrency_limit', label: '并发上限', type: 'number', default: 0, help: '0=不限制；用于限制同一脚本同时运行的实例数' },
  { name: 'description', label: '说明', type: 'textarea', full: true, rows: 2 },
  { name: 'params_template', label: '参数模板(JSON)', type: 'code', full: true, default: '{}',
    help: '定义脚本需要的参数默认值，运行时可在参数表单里修改；支持 {{cred:账号名称}} 引用凭证库' },
  { name: 'required_credentials', label: '需要的店铺账号', full: true,
    help: '填写凭证库中的账号名称，逗号分隔。运行时平台会自动解密并通过 sp_sdk.credential("名称") 提供给脚本' },
];

function paramsEditorHtml(params) {
  const entries = Object.entries(params || {});
  return `<div id="kv-list">
      ${
        entries.length
          ? entries
              .map(
                ([key, value]) => `<div class="kv-row" data-kv>
          <input type="text" data-k class="k" value="${esc(key)}" placeholder="参数名">
          <input type="text" data-v class="v" value="${esc(typeof value === 'object' ? JSON.stringify(value) : value)}" placeholder="参数值">
          <button class="btn xs danger" data-remove>${icon('trash', 13)}</button>
        </div>`
              )
              .join('')
          : ''
      }
    </div>
    <button class="btn sm" id="kv-add">${icon('plus', 14)} 添加参数</button>
    <div class="help" style="margin-top:8px">值填写 <code class="inline">{{cred:淘宝主账号}}</code> 可自动注入账号密码对象；
      <code class="inline">{{cred:淘宝主账号.username}}</code> 只注入账号。</div>`;
}

function collectParams(root) {
  const params = {};
  $$('[data-kv]', root).forEach((row) => {
    const key = $('[data-k]', row).value.trim();
    const raw = $('[data-v]', row).value;
    if (!key) return;
    params[key] = raw;
  });
  return params;
}

export default {
  title: '脚本管理',
  async render(container, args, ctx) {
    let meta = { categories: [] };
    let current = { keyword: '', type: '', category: '' };
    let datasources = [];
    const editable = canEdit();

    async function openDetail(id) {
      const script = await api.get('/api/scripts/' + id);
      datasources = await loadDatasources().catch(() => datasources);
      const runCount = 0;
      const modal = openModal({
        title: `${script.name}  ·  ${TYPE_TEXT[script.type] || script.type}`,
        width: 'xwide',
        body: `
          <div class="tabs">
            <div class="tab active" data-tab="overview">概览</div>
            <div class="tab" data-tab="files">脚本文件</div>
            <div class="tab" data-tab="params">运行配置</div>
            <div class="tab" data-tab="versions">版本记录</div>
            <div class="tab" data-tab="manifest">转换信息</div>
          </div>
          <div id="tab-body"></div>`,
        footer: `<button class="btn" data-export>${icon('export', 14)} 导出脚本包</button>
                 <button class="btn primary" data-run>${icon('play', 14)} 立即运行</button>
                 <button class="btn" data-close>关闭</button>`,
        onMount({ root, close }) {
          const body = $('#tab-body', root);
          let activeTab = 'overview';

          const renderTab = async () => {
            $$('.tab', root).forEach((t) => t.classList.toggle('active', t.dataset.tab === activeTab));
            if (activeTab === 'overview') {
              const last = script.last_run;
              body.innerHTML = `
                <dl class="desc">
                  <dt>脚本编码</dt><dd class="mono">${esc(script.code)}</dd>
                  <dt>类型</dt><dd>${typeBadge(script.type)}</dd>
                  <dt>分组</dt><dd>${esc(script.category || '-')}</dd>
                  <dt>标签</dt><dd>${(script.tags || []).map((t) => `<span class="tag">${esc(t)}</span>`).join('') || '-'}</dd>
                  <dt>当前版本</dt><dd>v${script.version}（导入于 ${esc(script.updated_at || '')}）</dd>
                  <dt>入口文件</dt><dd class="mono">${esc(script.entrypoint || '-')}</dd>
                  <dt>运行标签</dt><dd>${(script.worker_tags || []).map((t) => `<span class="tag">${esc(t)}</span>`).join('') || '任意节点'}</dd>
                  <dt>超时 / 并发</dt><dd>${script.timeout_seconds} 秒 / ${script.concurrency_limit || '不限'}</dd>
                  <dt>所需账号</dt><dd>${(script.required_credentials || []).map((c) => `<span class="tag">${esc(c)}</span>`).join('') || '无'}</dd>
                  <dt>状态</dt><dd>${script.enabled ? '<span class="badge success">已启用</span>' : '<span class="badge">已停用</span>'}</dd>
                  ${
                    script.type === 'sql'
                      ? `<dt>目标数据库</dt><dd>${
                          script.datasource_id
                            ? `${esc(datasourceLabel(datasources, script.datasource_id))}
                               ${datasourceConnected(datasources, script.datasource_id)
                                 ? '<span class="badge success">已连接</span>'
                                 : '<span class="badge">未连接</span>'}`
                            : '<span class="badge failed">未选择数据库</span>'
                        }</dd>
                        <dt>SQL 语句</dt><dd><pre class="code" style="max-height:180px">${esc(script.sql_text || '（空）')}</pre></dd>`
                      : ''
                  }
                  <dt>说明</dt><dd>${esc(script.description || '-')}</dd>
                  <dt>上次执行</dt><dd>${last ? `${statusBadge(last.status)} ${esc(last.started_at || last.queued_at || '')}` : '暂无'}</dd>
                </dl>
                <div class="hint-bar" style="margin-top:16px">${icon('info')}<span>
                  在脚本中通过 <code class="inline">import sp_sdk</code> 读取参数与店铺账号：
                  <code class="inline">sp_sdk.get("参数名")</code>、<code class="inline">sp_sdk.credential("账号名")</code>、
                  <code class="inline">sp_sdk.result(订单数=10)</code>。
                </span></div>`;
            } else if (activeTab === 'files') {
              const files = script.files || [];
              body.innerHTML = `
                <div class="grid" style="grid-template-columns: 300px 1fr; gap:16px">
                  <div>
                    <div class="file-list" id="file-list">
                      ${
                        files.filter((f) => !f.dir).length
                          ? files
                              .filter((f) => !f.dir)
                              .map(
                                (f) => `<div class="file-item ${f.is_entry ? 'active' : ''}" data-path="${esc(f.path)}">
                          <span class="fl">${icon('file', 14)} ${esc(f.path)}</span>
                          <span class="size">${fmtBytes(f.size)}</span>
                        </div>`
                              )
                              .join('')
                          : '<div class="empty">没有文件</div>'
                      }
                    </div>
                  </div>
                  <div>
                    <div class="row" style="margin-bottom:8px">
                      <span class="cell-sub" id="file-name">选择左侧文件进行查看 / 编辑</span>
                      <div class="spacer"></div>
                      <button class="btn sm" id="file-save" disabled>${icon('check', 14)} 保存</button>
                    </div>
                    <textarea class="editor" id="file-content" placeholder="选择左侧文件" disabled></textarea>
                    <div class="help" style="margin-top:6px">
                      平台生成文件 <code class="inline">sp_sdk.py</code> / <code class="inline">_sp_runner.py</code> / <code class="inline">manifest.json</code> 可以查看，修改后会在下次运行时生效。
                    </div>
                  </div>
                </div>`;
              let currentPath = '';
              const textarea = $('#file-content', body);
              const saveBtn = $('#file-save', body);
              $$('.file-item', body).forEach((item) =>
                item.addEventListener('click', async () => {
                  $$('.file-item', body).forEach((x) => x.classList.remove('active'));
                  item.classList.add('active');
                  const data = await api.get(`/api/scripts/${id}/file?path=${encodeURIComponent(item.dataset.path)}`);
                  currentPath = data.path;
                  textarea.value = data.content;
                  textarea.disabled = data.binary || !editable;
                  saveBtn.disabled = data.binary || !editable;
                  $('#file-name', body).innerHTML = `${esc(data.path)} · ${fmtBytes(data.size)}${data.binary ? ' · 二进制文件不可编辑' : ''}`;
                })
              );
              saveBtn.addEventListener('click', async () => {
                await api.put(`/api/scripts/${id}/file`, { path: currentPath, content: textarea.value });
                toast('文件已保存', 'success');
                script.files = await api.get(`/api/scripts/${id}/files`);
              });
            } else if (activeTab === 'params') {
              const creds = await api.get('/api/credentials').catch(() => []);
              body.innerHTML = `
                <div class="form-grid">
                  <div class="field"><label>入口文件</label><input type="text" id="p-entry" value="${esc(script.entrypoint || '')}"></div>
                  <div class="field"><label>超时时间(秒)</label><input type="number" id="p-timeout" value="${script.timeout_seconds}"></div>
                  <div class="field"><label>并发上限</label><input type="number" id="p-concurrency" value="${script.concurrency_limit}"></div>
                  <div class="field"><label>运行标签</label><input type="text" id="p-worker-tags" value="${esc((script.worker_tags || []).join(','))}"></div>
                  <div class="field full"><label>需要的店铺账号</label>
                    <input type="text" id="p-creds" value="${esc((script.required_credentials || []).join(','))}" placeholder="凭证库中的账号名称，逗号分隔">
                    <div class="help">可用账号：${creds.map((c) => `<span class="tag">${esc(c.name)}</span>`).join('') || '暂无，请先到「店铺账号」添加'}</div>
                  </div>
                  <div class="field full"><label>参数模板</label>
                    <textarea id="p-params" rows="6" ${editable ? '' : 'disabled'}>${esc(jsonPretty(script.params_template || {}))}</textarea>
                    <div class="help">JSON 格式，定义运行时表单的默认参数</div>
                  </div>
                  ${
                    script.type === 'sql'
                      ? `<div class="field full"><label>数据库连接</label>
                           <select id="p-ds">${datasourceOptions(datasources, script.datasource_id)}</select>
                           <div class="help">连接在「数据库配置」里维护；选一条已连接的库，任务就会在它上面执行下面的 SQL</div></div>
                         <div class="field full"><label>SQL 语句（可随时修改）</label>
                           <textarea id="p-sql" rows="9" class="mono">${esc(script.sql_text || '')}</textarea>
                           <div class="help">支持命名参数 <code class="inline">:name</code>，运行时在参数表单里填写；写操作需要该库关闭「只读保护」</div></div>`
                      : ''
                  }
                  <label class="checkline full"><input type="checkbox" id="p-enabled" ${script.enabled ? 'checked' : ''}> 启用该脚本</label>
                </div>
                <div class="row"><button class="btn primary" id="p-save" ${editable ? '' : 'disabled'}>${icon('check', 14)} 保存配置</button></div>`;
              const saveBtn = $('#p-save', body);
              if (saveBtn)
                saveBtn.addEventListener('click', async () => {
                  const template = parseJsonSafe($('#p-params', body).value, null);
                  if (template === null) {
                    toast('参数模板不是合法 JSON', 'error');
                    return;
                  }
                  const payload = {
                    entrypoint: $('#p-entry', body).value,
                    timeout_seconds: Number($('#p-timeout', body).value),
                    concurrency_limit: Number($('#p-concurrency', body).value),
                    worker_tags: $('#p-worker-tags', body).value,
                    required_credentials: $('#p-creds', body).value,
                    params_template: template,
                    enabled: $('#p-enabled', body).checked,
                  };
                  const sqlEl = $('#p-sql', body);
                  if (sqlEl) payload.sql_text = sqlEl.value;
                  const dsEl = $('#p-ds', body);
                  if (dsEl) payload.datasource_id = Number(dsEl.value) || 0;
                  await api.put('/api/scripts/' + id, payload);
                  toast('已保存', 'success');
                  load();
                });
            } else if (activeTab === 'versions') {
              const versions = await api.get(`/api/scripts/${id}/versions`);
              body.innerHTML = `<div class="table-wrap"><table class="tbl">
                <thead><tr><th>版本</th><th>来源文件</th><th>说明</th><th>导入人</th><th>时间</th><th></th></tr></thead>
                <tbody>${versions
                  .map(
                    (v) => `<tr>
                    <td><span class="badge ${v.version === script.version ? 'primary' : 'plain'}">v${v.version}</span></td>
                    <td class="mono">${esc(v.source_filename || '-')}</td>
                    <td>${esc(v.note || '-')}</td>
                    <td>${esc(v.created_by || '-')}</td>
                    <td class="mono">${fmtTime(v.created_at)}</td>
                    <td>${v.version === script.version ? '<span class="cell-sub">当前版本</span>' : `<button class="btn xs" data-rollback="${v.version}">回滚到此版本</button>`}</td>
                  </tr>`
                  )
                  .join('')}</tbody></table></div>`;
              body.querySelectorAll('[data-rollback]').forEach((btn) =>
                btn.addEventListener('click', async () => {
                  const ok = await confirmBox(`确定把脚本回滚到 v${btn.dataset.rollback}？`, { okText: '回滚' });
                  if (!ok) return;
                  await api.post(`/api/scripts/${id}/rollback`, { version: Number(btn.dataset.rollback) });
                  toast('已回滚', 'success');
                  modal.close();
                  load();
                })
              );
            } else if (activeTab === 'manifest') {
              const manifest = await api.get(`/api/scripts/${id}/manifest`);
              body.innerHTML = `
                <div class="hint-bar">${icon('info')}<span>manifest.json 记录了平台对脚本的识别结果与运行时约定。重新转换会依据当前配置重写 <code class="inline">sp_sdk.py</code> / <code class="inline">_sp_runner.py</code> / manifest。</span></div>
                <pre class="code">${esc(jsonPretty(manifest))}</pre>
                <div class="row" style="margin-top:14px">
                  <button class="btn" id="m-convert" ${editable ? '' : 'disabled'}>${icon('refresh', 14)} 重新转换</button>
                  <button class="btn" id="m-copy">${icon('copy', 14)} 复制</button>
                </div>`;
              $('#m-copy', body).addEventListener('click', () => copyText(jsonPretty(manifest)));
              $('#m-convert', body).addEventListener('click', async () => {
                await api.post(`/api/scripts/${id}/convert`);
                toast('转换完成', 'success');
                renderTab();
              });
            }
          };

          $$('.tab', root).forEach((tab) =>
            tab.addEventListener('click', () => {
              activeTab = tab.dataset.tab;
              renderTab();
            })
          );
          $('[data-export]', root).addEventListener('click', () =>
            download(`/api/scripts/${id}/export`, `${script.code}.zip`)
          );
          $('[data-run]', root).addEventListener('click', async () => {
            close();
            openRunDialog(script);
          });
          renderTab();
        },
      });
      void runCount;
    }

    function openRunDialog(script) {
      const params = script.params_template || {};
      const modal = openModal({
        title: `运行脚本：${script.name}`,
        width: 'wide',
        body: `
          ${
            script.type === 'sql'
              ? `<div class="hint-bar">${icon('database')}<span>将在 <b>${esc(
                  datasourceLabel(datasources, script.datasource_id)
                )}</b> 上执行这条 SQL${
                  datasourceConnected(datasources, script.datasource_id) ? '' : '（当前未连接，执行时会自动连接）'
                }。</span></div>`
              : ''
          }
          <div class="hint-bar">${icon('info')}<span>任务会进入队列，由空闲的执行节点并行执行。参数值支持
            <code class="inline">{{cred:账号名称}}</code> 自动注入店铺账号密码。</span></div>
          ${paramsEditorHtml(params)}
          <div class="form-grid" style="margin-top:16px">
            <div class="field"><label>超时时间(秒)</label><input type="number" id="run-timeout" value="${script.timeout_seconds}"></div>
            <label class="checkline" style="margin-top:22px"><input type="checkbox" id="run-wait"> 等待执行结束并返回结果（不超过 10 分钟）</label>
          </div>`,
        footer: `<button class="btn" data-close>取消</button>
                 <button class="btn primary" data-submit>${icon('play', 14)} 开始执行</button>`,
        onMount({ root, close }) {
          $('#kv-add', root).addEventListener('click', () => {
            const row = node(`<div class="kv-row" data-kv>
                <input type="text" data-k class="k" placeholder="参数名">
                <input type="text" data-v class="v" placeholder="参数值">
                <button class="btn xs danger" data-remove>${icon('trash', 13)}</button>
              </div>`);
            $('#kv-list', root).appendChild(row);
          });
          root.addEventListener('click', (ev) => {
            const removeBtn = ev.target.closest('[data-remove]');
            if (removeBtn) removeBtn.closest('[data-kv]').remove();
          });
          $('[data-submit]', root).addEventListener('click', async () => {
            const payload = {
              params: collectParams(root),
              timeout_seconds: Number($('#run-timeout', root).value) || 0,
              wait_seconds: $('#run-wait', root).checked ? 600 : 0,
            };
            const btn = $('[data-submit]', root);
            btn.disabled = true;
            btn.textContent = payload.wait_seconds ? '执行中…' : '提交中…';
            try {
              const run = await api.post(`/api/scripts/${script.id}/run`, payload);
              close();
              toast(`任务 #${run.id} ${run.status === 'success' ? '执行成功' : '已提交'}`, run.status === 'failed' ? 'error' : 'success');
              navigate('/runs/' + run.id);
            } catch (err) {
              toast(err.message, 'error');
            } finally {
              btn.disabled = false;
              btn.innerHTML = `${icon('play', 14)} 开始执行`;
            }
          });
        },
      });
      void modal;
    }

    function openImportDialog() {
      const body = `
        <div class="hint-bar">${icon('info')}<span>
          支持上传 <b>影刀导出的项目包(.zip)</b>、<b>单个 Python 文件(.py)</b>、<b>SQL 文件(.sql)</b>。
          平台会自动解包、识别入口并注入运行时适配层，转换后即可被调度和参数化运行。
        </span></div>
        <div class="field">
          <label>脚本文件 <span class="required">*</span></label>
          <input type="file" id="imp-file" accept=".zip,.py,.sql,.ybot,.txt,.json">
          <div class="help">影刀项目建议使用「导出项目」得到的 zip 包</div>
        </div>
        <div class="form-grid">
          ${IMPORT_FIELDS.map((f) => {
            if (f.type === 'select') {
              return `<div class="field ${f.full ? 'full' : ''}"><label>${esc(f.label)}</label>
                <select data-field="${f.name}">${f.options
                  .map((o) => `<option value="${esc(o.value)}" ${o.value === (f.default || '') ? 'selected' : ''}>${esc(o.label)}</option>`)
                  .join('')}</select>${f.help ? `<div class="help">${f.help}</div>` : ''}</div>`;
            }
            if (f.type === 'textarea' || f.type === 'code') {
              return `<div class="field full"><label>${esc(f.label)}</label>
                <textarea data-field="${f.name}" rows="${f.rows || 5}">${esc(f.default || '')}</textarea>
                ${f.help ? `<div class="help">${f.help}</div>` : ''}</div>`;
            }
            if (f.type === 'number') {
              return `<div class="field"><label>${esc(f.label)}</label>
                <input type="number" data-field="${f.name}" value="${esc(f.default ?? '')}">
                ${f.help ? `<div class="help">${f.help}</div>` : ''}</div>`;
            }
            return `<div class="field ${f.full ? 'full' : ''}"><label>${esc(f.label)}</label>
              <input type="text" data-field="${f.name}" value="${esc(f.default ?? '')}" placeholder="${esc(f.placeholder || '')}">
              ${f.help ? `<div class="help">${f.help}</div>` : ''}</div>`;
          }).join('')}
        </div>`;

      openModal({
        title: '导入脚本 / 影刀项目',
        width: 'wide',
        body,
        footer: `<button class="btn" data-close>取消</button>
                 <button class="btn primary" id="imp-submit">${icon('import', 14)} 上传并转换</button>`,
        onMount({ root, close }) {
          $('#imp-submit', root).addEventListener('click', async () => {
            const fileInput = $('#imp-file', root);
            if (!fileInput.files.length) {
              toast('请选择脚本文件', 'warn');
              return;
            }
            const form = new FormData();
            form.append('file', fileInput.files[0]);
            const fields = {};
            root.querySelectorAll('[data-field]').forEach((el) => {
              fields[el.dataset.field] = el.value;
            });
            Object.entries(fields).forEach(([key, value]) => form.append(key, value));
            const btn = $('#imp-submit', root);
            btn.disabled = true;
            btn.textContent = '上传转换中…';
            try {
              const data = await api.upload('/api/scripts/import', form);
              close();
              toast(data.message || '导入成功', 'success');
              if (data.detected && data.detected.files) {
                console.info('识别到的文件：', data.detected.files);
              }
              load();
              openDetail(data.script.id);
            } catch (err) {
              toast(err.message, 'error');
            } finally {
              btn.disabled = false;
              btn.innerHTML = `${icon('import', 14)} 上传并转换`;
            }
          });
        },
      });
    }

    async function load() {
      const [data, dsList] = await Promise.all([
        api.get('/api/scripts' + qs(current)),
        loadDatasources().catch(() => []),
      ]);
      datasources = dsList;
      meta.categories = data.categories || [];
      const items = data.items || [];
      const editableNow = editable;

      container.innerHTML = `
        <div class="toolbar">
          <input type="text" class="search" id="f-keyword" placeholder="搜索脚本名称 / 编码 / 说明" value="${esc(current.keyword)}">
          <select id="f-type">
            <option value="">全部类型</option>
            <option value="python" ${current.type === 'python' ? 'selected' : ''}>Python 脚本</option>
            <option value="yingdao" ${current.type === 'yingdao' ? 'selected' : ''}>影刀流程</option>
            <option value="sql" ${current.type === 'sql' ? 'selected' : ''}>SQL 语句</option>
          </select>
          <select id="f-category">
            <option value="">全部分组</option>
            ${meta.categories.map((c) => `<option value="${esc(c)}" ${current.category === c ? 'selected' : ''}>${esc(c)}</option>`).join('')}
          </select>
          <button class="btn" id="btn-search">${icon('search', 14)} 查询</button>
          <div class="spacer"></div>
          <button class="btn primary" id="btn-new-sql" ${editableNow ? '' : 'disabled'}>${icon('plus', 15)} 新建 SQL 任务</button>
          <button class="btn" id="btn-import" ${editableNow ? '' : 'disabled'}>${icon('import', 15)} 导入脚本 / 影刀项目</button>
          <button class="btn" id="btn-export-all" ${editableNow ? '' : 'disabled'}>${icon('export', 15)} 导出全部</button>
          <button class="btn" id="btn-refresh">${icon('refresh', 15)}</button>
        </div>

        <div class="card">
          <div class="card-body tight">
            <div class="table-wrap">
              <table class="tbl">
                <thead><tr>
                  <th>脚本</th><th>类型</th><th>分组 / 标签</th><th>版本</th><th>上次执行</th>
                  <th>运行中</th><th>状态</th><th style="width:290px">操作</th>
                </tr></thead>
                <tbody>
                  ${
                    items.length
                      ? items
                          .map(
                            (s) => `<tr>
                      <td><div class="cell-main">${esc(s.name)}</div>
                          <div class="cell-sub mono">${esc(s.code)}</div></td>
                      <td>${typeBadge(s.type)}${
                              (s.worker_tags || []).length
                                ? `<div class="cell-sub">需 ${(s.worker_tags || []).join('/')} 节点</div>`
                                : ''
                            }${
                              s.type === 'sql'
                                ? `<div class="cell-sub" title="目标数据库">→ ${esc(
                                    datasourceLabel(datasources, s.datasource_id)
                                  )}</div>`
                                : ''
                            }</td>
                      <td>${esc(s.category || '-')}
                          <div class="cell-sub">${(s.tags || []).map((t) => `<span class="tag">${esc(t)}</span>`).join('')}</div></td>
                      <td class="mono">v${s.version}</td>
                      <td>${s.last_run ? `${statusBadge(s.last_run.status)}<div class="cell-sub">${esc(s.last_run.started_at || s.last_run.queued_at || '')}</div>` : '<span class="cell-sub">未执行</span>'}</td>
                      <td>${s.running_count ? `<span class="badge running">${s.running_count}</span>` : '0'}</td>
                      <td>${s.enabled ? '<span class="badge success">启用</span>' : '<span class="badge">停用</span>'}</td>
                      <td>
                        <button class="btn xs primary" data-run="${s.id}" ${editableNow ? '' : 'disabled'}>${icon('play', 13)} 运行</button>
                        <button class="btn xs" data-detail="${s.id}">${icon('eye', 13)} 详情</button>
                        <button class="btn xs" data-export="${s.id}">${icon('export', 13)} 导出</button>
                        <button class="btn xs" data-version="${s.id}">${icon('upload', 13)} 更新</button>
                        <button class="btn xs danger" data-del="${s.id}" ${editableNow ? '' : 'disabled'}>${icon('trash', 13)}</button>
                      </td>
                    </tr>`
                          )
                          .join('')
                      : `<tr><td colspan="8"><div class="empty">
                           还没有脚本。点击右上角「导入脚本 / 影刀项目」，上传影刀导出的 zip 项目包即可自动转换。
                         </div></td></tr>`
                  }
                </tbody>
              </table>
            </div>
          </div>
        </div>`;

      ctx.setSubtitle(`共 ${data.total} 个脚本，其中启用 ${items.filter((s) => s.enabled).length} 个`);

      $('#btn-search', container).addEventListener('click', () => {
        current.keyword = $('#f-keyword', container).value.trim();
        current.type = $('#f-type', container).value;
        current.category = $('#f-category', container).value;
        load();
      });
      $('#f-keyword', container).addEventListener('keydown', (ev) => {
        if (ev.key === 'Enter') $('#btn-search', container).click();
      });
      $('#btn-refresh', container).addEventListener('click', load);
      $('#btn-new-sql', container).addEventListener('click', () => openSqlTaskDialog({ onSaved: load }));
      $('#btn-import', container).addEventListener('click', openImportDialog);
      $('#btn-export-all', container).addEventListener('click', () =>
        download('/api/scripts/export-all', 'all_scripts.zip')
      );

      container.querySelectorAll('[data-detail]').forEach((btn) =>
        btn.addEventListener('click', () => openDetail(Number(btn.dataset.detail)))
      );
      container.querySelectorAll('[data-export]').forEach((btn) =>
        btn.addEventListener('click', () => {
          const script = items.find((s) => String(s.id) === btn.dataset.export);
          download(`/api/scripts/${script.id}/export`, `${script.code}.zip`);
        })
      );
      container.querySelectorAll('[data-run]').forEach((btn) =>
        btn.addEventListener('click', () => openRunDialog(items.find((s) => String(s.id) === btn.dataset.run)))
      );
      container.querySelectorAll('[data-version]').forEach((btn) =>
        btn.addEventListener('click', () => {
          const script = items.find((s) => String(s.id) === btn.dataset.version);
          const body = `<div class="hint-bar">${icon('info')}<span>上传新版本后，脚本会以新版本运行；历史版本可在「详情 → 版本记录」中回滚。</span></div>
            <div class="field"><label>选择新版本文件</label><input type="file" id="ver-file" accept=".zip,.py,.sql,.ybot"></div>
            <div class="field"><label>入口文件（可选）</label><input type="text" id="ver-entry" placeholder="留空自动识别"></div>
            <div class="field"><label>版本说明</label><input type="text" id="ver-note" placeholder="例如：修复登录失效问题"></div>`;
          openModal({
            title: `更新版本：${script.name}（当前 v${script.version}）`,
            body,
            footer: `<button class="btn" data-close>取消</button><button class="btn primary" id="ver-submit">上传</button>`,
            onMount({ root, close }) {
              $('#ver-submit', root).addEventListener('click', async () => {
                const input = $('#ver-file', root);
                if (!input.files.length) {
                  toast('请选择文件', 'warn');
                  return;
                }
                const form = new FormData();
                form.append('file', input.files[0]);
                form.append('entrypoint', $('#ver-entry', root).value);
                form.append('note', $('#ver-note', root).value);
                try {
                  const data = await api.upload(`/api/scripts/${script.id}/import-version`, form);
                  close();
                  toast(`已更新到 v${data.version}`, 'success');
                  load();
                } catch (err) {
                  toast(err.message, 'error');
                }
              });
            },
          });
        })
      );
      container.querySelectorAll('[data-del]').forEach((btn) =>
        btn.addEventListener('click', async () => {
          const script = items.find((s) => String(s.id) === btn.dataset.del);
          const ok = await confirmBox(`确定删除脚本「${esc(script.name)}」？该操作不可恢复。`, { danger: true, okText: '删除' });
          if (!ok) return;
          try {
            await api.del('/api/scripts/' + script.id);
            toast('已删除', 'success');
            load();
          } catch (err) {
            toast(err.message, 'error');
          }
        })
      );
    }

    await load();
    if (args && args[0] === 'new') openImportDialog();
    return null;
  },
};
