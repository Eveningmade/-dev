/* 通知配置：群机器人 / 飞书多维表格 / 在线表格 / 写数据库 / Webhook / 邮件 + 通知规则 */
import { api, canEdit } from '../api.js';
import { $, $$, confirmBox, esc, icon, node, openModal, toast } from '../ui.js';

let channels = [];
let datasources = [];

const EVENT_OPTIONS = [
  { value: 'success', label: '执行成功' },
  { value: 'failed', label: '执行失败' },
  { value: 'timeout', label: '执行超时' },
  { value: 'canceled', label: '被取消' },
  { value: 'any', label: '任何结束状态' },
];

function kvEditor(name, value) {
  const entries = Object.entries(value || {});
  const rows = (entries.length ? entries : [['', '']])
    .map(
      ([k, v]) => `<div class="kv-row" data-kv>
      <input type="text" data-k placeholder="字段名" value="${esc(k)}">
      <input type="text" data-v placeholder="取值模板" value="${esc(v)}">
      <button class="btn xs danger" data-remove>${icon('trash', 13)}</button>
    </div>`
    )
    .join('');
  return `<div data-kvwrap="${name}">${rows}<button class="btn sm" data-kvadd="${name}">${icon('plus', 14)} 添加一行</button></div>`;
}

function channelFieldHtml(field, value, dsOptions) {
  const name = `cfg-${field.key}`;
  const label = esc(field.label);
  const required = field.required ? '<span class="required">*</span>' : '';
  const help = field.help ? `<div class="help">${esc(field.help)}</div>` : '';
  switch (field.type) {
    case 'password':
      return `<div class="field"><label>${label} ${required}</label>
        <input type="password" data-cfg="${field.key}" value="${esc(value ?? '')}" autocomplete="new-password">${help}</div>`;
    case 'number':
      return `<div class="field"><label>${label} ${required}</label>
        <input type="number" data-cfg="${field.key}" value="${esc(value ?? field.default ?? '')}">${help}</div>`;
    case 'bool':
      return `<label class="checkline"><input type="checkbox" data-cfg="${field.key}" ${value ?? field.default ? 'checked' : ''}> ${label}</label>`;
    case 'select':
      return `<div class="field"><label>${label} ${required}</label>
        <select data-cfg="${field.key}">${(field.options || [])
          .map((o) => `<option value="${esc(o)}" ${o === (value ?? field.default) ? 'selected' : ''}>${esc(o)}</option>`)
          .join('')}</select>${help}</div>`;
    case 'datasource':
      return `<div class="field"><label>${label} ${required}</label>
        <select data-cfg="${field.key}">${dsOptions
          .map((o) => `<option value="${o.value}" ${String(o.value) === String(value ?? '') ? 'selected' : ''}>${esc(o.label)}</option>`)
          .join('')}</select>${help}</div>`;
    case 'kv':
      return `<div class="field full"><label>${label} ${required}</label>${kvEditor(field.key, value ?? field.default)}${help}</div>`;
    case 'list':
      return `<div class="field full"><label>${label} ${required}</label>
        <textarea data-cfg="${field.key}" rows="4">${esc((value ?? field.default ?? []).join ? (value ?? field.default ?? []).join('\n') : '')}</textarea>
        ${help || '<div class="help">每行一个取值模板</div>'}</div>`;
    case 'code':
      return `<div class="field full"><label>${label} ${required}</label>
        <textarea data-cfg="${field.key}" rows="8">${esc(typeof (value ?? field.default) === 'string' ? value ?? field.default : JSON.stringify(value ?? field.default ?? {}, null, 2))}</textarea>${help}</div>`;
    default:
      return `<div class="field"><label>${label} ${required}</label>
        <input type="text" data-cfg="${field.key}" value="${esc(value ?? field.default ?? '')}" placeholder="${esc(field.placeholder || '')}">${help}</div>`;
  }
}

function collectChannelConfig(root) {
  const config = {};
  $$('[data-cfg]', root).forEach((el) => {
    const key = el.dataset.cfg;
    if (el.type === 'checkbox') config[key] = el.checked;
    else if (el.type === 'number') config[key] = Number(el.value) || 0;
    else config[key] = el.value;
  });
  $$('[data-kvwrap]', root).forEach((wrap) => {
    const key = wrap.dataset.kvwrap;
    const map = {};
    $$('[data-kv]', wrap).forEach((row) => {
      const k = $('[data-k]', row).value.trim();
      if (k) map[k] = $('[data-v]', row).value;
    });
    if (Object.keys(map).length) config[key] = map;
  });
  // list 类型转数组
  (channels.find((c) => c.value === currentChannel) || { fields: [] }).fields?.forEach((f) => {
    if ((f.type === 'list' || f.type === 'code') && typeof config[f.key] === 'string' && (config[f.key] || '').trim()) {
      if (f.type === 'list') config[f.key] = config[f.key].split('\n').map((s) => s.trim()).filter(Boolean);
      else {
        try {
          config[f.key] = JSON.parse(config[f.key]);
        } catch (e) {
          throw new Error(`「${f.label}」不是合法的 JSON`);
        }
      }
    }
  });
  return config;
}

let currentChannel = '';

export default {
  title: '通知配置',
  async render(container, args, ctx) {
    let tab = args && args[0] === 'rules' ? 'rules' : 'channels';
    const editable = canEdit();

    async function load() {
      channels = await api.get('/api/notifications/channels');
      datasources = await api.get('/api/datasources').catch(() => []);
      const [list, rules] = await Promise.all([api.get('/api/notifications'), api.get('/api/notify-rules')]);
      const scriptList = await api.get('/api/scripts?page_size=200').catch(() => ({ items: [] }));
      const scriptOptions = [{ value: '', label: '全部脚本' }].concat(
        (scriptList.items || []).map((s) => ({ value: s.id, label: `${s.name}（${s.code}）` }))
      );
      const pipelineList = await api.get('/api/pipelines').catch(() => ({ items: [] }));
      const pipelineOptions = [{ value: '', label: '不指定取数管道' }].concat(
        (pipelineList.items || []).map((p) => ({ value: p.id, label: p.name }))
      );

      container.innerHTML = `
        <div class="tabs">
          <div class="tab ${tab === 'channels' ? 'active' : ''}" data-tab="channels">通知通道</div>
          <div class="tab ${tab === 'rules' ? 'active' : ''}" data-tab="rules">通知规则</div>
        </div>
        <div id="tab-body"></div>`;
      const body = $('#tab-body', container);

      const renderChannels = () => {
        body.innerHTML = `
          <div class="hint-bar">${icon('info')}<span>
            支持企业微信 / 钉钉 / 飞书群机器人，也可把运行结果统一写入飞书多维表格、在线表格、公司数据库或自有接口。
            配置完成后记得创建「通知规则」把通道与脚本关联起来。
          </span></div>
          <div class="toolbar">
            <button class="btn primary" id="n-new" ${editable ? '' : 'disabled'}>${icon('plus', 15)} 新增通知通道</button>
            <div class="spacer"></div>
            <button class="btn" id="n-refresh">${icon('refresh', 15)} 刷新</button>
          </div>
          <div class="card"><div class="card-body tight"><div class="table-wrap">
            <table class="tbl">
              <thead><tr><th>名称</th><th>类型</th><th>配置摘要</th><th>最近测试</th><th>状态</th><th style="width:220px">操作</th></tr></thead>
              <tbody>
                ${
                  list.length
                    ? list
                        .map((n) => {
                          const meta = channels.find((c) => c.value === n.channel) || {};
                          const summary = Object.entries(n.config || {})
                            .slice(0, 3)
                            .map(([k, v]) => `${esc(k)}=${esc(typeof v === 'object' ? JSON.stringify(v) : v).slice(0, 40)}`)
                            .join('<br/>');
                          return `<tr>
                            <td><div class="cell-main">${esc(n.name)}</div><div class="cell-sub">${esc(n.remark || '')}</div></td>
                            <td><span class="badge plain primary">${esc(meta.label || n.channel)}</span></td>
                            <td class="cell-sub mono">${summary}</td>
                            <td>${
                              n.last_test_ok === null || n.last_test_ok === undefined
                                ? '<span class="cell-sub">未测试</span>'
                                : n.last_test_ok
                                ? '<span class="badge success">成功</span>'
                                : '<span class="badge failed">失败</span>'
                            }<div class="cell-sub" title="${esc(n.last_test_msg || '')}">${esc((n.last_test_msg || '').slice(0, 40))}</div></td>
                            <td>${n.enabled ? '<span class="badge success">启用</span>' : '<span class="badge">停用</span>'}</td>
                            <td>
                              <button class="btn xs" data-test="${n.id}">发送测试</button>
                              <button class="btn xs" data-edit="${n.id}" ${editable ? '' : 'disabled'}>${icon('edit', 13)}</button>
                              <button class="btn xs danger" data-del="${n.id}" ${editable ? '' : 'disabled'}>${icon('trash', 13)}</button>
                            </td></tr>`;
                        })
                        .join('')
                    : `<tr><td colspan="6"><div class="empty">还没有通知通道</div></td></tr>`
                }
              </tbody>
            </table>
          </div></div></div>`;

        $('#n-new', body).addEventListener('click', () => channelEditor(null));
        $('#n-refresh', body).addEventListener('click', load);
        body.querySelectorAll('[data-edit]').forEach((btn) =>
          btn.addEventListener('click', () => channelEditor(list.find((n) => String(n.id) === btn.dataset.edit)))
        );
        body.querySelectorAll('[data-test]').forEach((btn) =>
          btn.addEventListener('click', async () => {
            btn.disabled = true;
            btn.textContent = '发送中…';
            try {
              const result = await api.post(`/api/notifications/${btn.dataset.test}/test`);
              toast(result.ok ? `测试成功：${result.message}` : `测试失败：${result.message}`, result.ok ? 'success' : 'error', 6000);
            } catch (err) {
              toast(err.message, 'error');
            } finally {
              load();
            }
          })
        );
        body.querySelectorAll('[data-del]').forEach((btn) =>
          btn.addEventListener('click', async () => {
            const ok = await confirmBox('删除该通知通道？引用它的规则会失效。', { danger: true, okText: '删除' });
            if (!ok) return;
            await api.del('/api/notifications/' + btn.dataset.del);
            toast('已删除', 'success');
            load();
          })
        );
      };

      const renderRules = () => {
        body.innerHTML = `
          <div class="hint-bar">${icon('info')}<span>
            规则决定「哪个脚本在什么状态下、把结果发到哪些通道」。不选择脚本表示对所有脚本生效。
          </span></div>
          <div class="toolbar">
            <button class="btn primary" id="r-new" ${editable ? '' : 'disabled'}>${icon('plus', 15)} 新增通知规则</button>
            <div class="spacer"></div>
            <button class="btn" id="r-refresh">${icon('refresh', 15)} 刷新</button>
          </div>
          <div class="card"><div class="card-body tight"><div class="table-wrap">
            <table class="tbl">
              <thead><tr><th>规则名称</th><th>适用脚本</th><th>触发状态</th><th>通知通道</th><th>携带结果</th><th>状态</th><th style="width:170px">操作</th></tr></thead>
              <tbody>
                ${
                  rules.length
                    ? rules
                        .map(
                          (r) => `<tr>
                      <td><div class="cell-main">${esc(r.name)}</div>
                          <div class="cell-sub">${esc(r.title_template || '默认标题')}</div></td>
                      <td>${esc(r.script_name)}</td>
                      <td>${(r.events || [])
                        .map((e) => `<span class="tag">${esc((EVENT_OPTIONS.find((o) => o.value === e) || {}).label || e)}</span>`)
                        .join('')}</td>
                      <td>${(r.notification_names || []).map((n) => `<span class="tag">${esc(n)}</span>`).join('')}</td>
                      <td>${r.include_result ? '是' : '否'}</td>
                      <td>${r.enabled ? '<span class="badge success">启用</span>' : '<span class="badge">停用</span>'}</td>
                      <td>
                        <button class="btn xs" data-redit="${r.id}" ${editable ? '' : 'disabled'}>${icon('edit', 13)} 编辑</button>
                        <button class="btn xs danger" data-rdel="${r.id}" ${editable ? '' : 'disabled'}>${icon('trash', 13)}</button>
                      </td></tr>`
                        )
                        .join('')
                    : `<tr><td colspan="7"><div class="empty">还没有通知规则，添加规则后运行结果才会自动推送</div></td></tr>`
                }
              </tbody>
            </table>
          </div></div></div>`;

        $('#r-new', body).addEventListener('click', () => ruleEditor(null));
        $('#r-refresh', body).addEventListener('click', load);
        body.querySelectorAll('[data-redit]').forEach((btn) =>
          btn.addEventListener('click', () => ruleEditor(rules.find((r) => String(r.id) === btn.dataset.redit)))
        );
        body.querySelectorAll('[data-rdel]').forEach((btn) =>
          btn.addEventListener('click', async () => {
            const ok = await confirmBox('删除该通知规则？', { danger: true, okText: '删除' });
            if (!ok) return;
            await api.del('/api/notify-rules/' + btn.dataset.rdel);
            toast('已删除', 'success');
            load();
          })
        );
      };

      function channelEditor(item) {
        const meta = channels.find((c) => c.value === (item ? item.channel : 'wecom')) || channels[0];
        currentChannel = item ? item.channel : 'wecom';
        const config = item ? item.config || {} : {};
        const modal = openModal({
          title: item ? `编辑通知通道：${item.name}` : '新增通知通道',
          width: 'wide',
          body: `
            <div class="form-grid">
              <div class="field"><label>通道名称 <span class="required">*</span></label>
                <input type="text" id="ch-name" value="${esc(item ? item.name : '')}" placeholder="例如：运营群通知"></div>
              <div class="field"><label>通道类型 <span class="required">*</span></label>
                <select id="ch-channel">${channels
                  .map((c) => `<option value="${c.value}" ${item && item.channel === c.value ? 'selected' : ''}>${esc(c.label)}</option>`)
                  .join('')}</select></div>
              <div class="field"><label>备注</label>
                <input type="text" id="ch-remark" value="${esc(item ? item.remark : '')}"></div>
              <label class="checkline"><input type="checkbox" id="ch-enabled" ${!item || item.enabled ? 'checked' : ''}> 启用</label>
            </div>
            <div class="hint-bar" id="ch-desc">${icon('info')}<span>${esc(meta.desc || '')}</span></div>
            <div class="form-grid" id="ch-fields"></div>`,
          footer: `<button class="btn" data-close>取消</button>
                   <button class="btn" id="ch-test">保存并发送测试</button>
                   <button class="btn primary" id="ch-save">保存</button>`,
          onMount({ root, close }) {
            const dsOptions = datasources.map((d) => ({ value: d.id, label: d.name }));
            const renderFields = (channelValue) => {
              currentChannel = channelValue;
              const current = channels.find((c) => c.value === channelValue) || channels[0];
              $('#ch-desc', root).innerHTML = `${icon('info')}<span>${esc(current.desc || '')}</span>`;
              $('#ch-fields', root).innerHTML = (current.fields || [])
                .map((f) => channelFieldHtml(f, config[f.key], dsOptions))
                .join('');
              root.querySelectorAll('[data-kvadd]').forEach((btn) =>
                btn.addEventListener('click', () => {
                  const wrap = btn.closest('[data-kvwrap]');
                  wrap.insertBefore(
                    node(`<div class="kv-row" data-kv>
                      <input type="text" data-k placeholder="字段名">
                      <input type="text" data-v placeholder="取值模板">
                      <button class="btn xs danger" data-remove>${icon('trash', 13)}</button>
                    </div>`),
                    btn
                  );
                })
              );
            };
            root.addEventListener('click', (ev) => {
              const btn = ev.target.closest('[data-remove]');
              if (btn) btn.closest('[data-kv]').remove();
            });
            $('#ch-channel', root).addEventListener('change', (ev) => renderFields(ev.target.value));
            renderFields(item ? item.channel : 'wecom');

            const save = async (test) => {
              let payload;
              try {
                payload = {
                  name: $('#ch-name', root).value.trim(),
                  channel: $('#ch-channel', root).value,
                  remark: $('#ch-remark', root).value.trim(),
                  enabled: $('#ch-enabled', root).checked,
                  config: collectChannelConfig(root),
                };
              } catch (err) {
                toast(err.message, 'error');
                return;
              }
              if (!payload.name) {
                toast('请填写通道名称', 'warn');
                return;
              }
              try {
                const saved = item ? await api.put('/api/notifications/' + item.id, payload) : await api.post('/api/notifications', payload);
                toast('已保存', 'success');
                if (test) {
                  const result = await api.post(`/api/notifications/${saved.id}/test`);
                  toast(result.ok ? `测试成功：${result.message}` : `测试失败：${result.message}`, result.ok ? 'success' : 'error', 8000);
                }
                close();
                load();
              } catch (err) {
                toast(err.message, 'error');
              }
            };
            $('#ch-save', root).addEventListener('click', () => save(false));
            $('#ch-test', root).addEventListener('click', () => save(true));
          },
        });
        void modal;
      }

      function ruleEditor(item) {
        const selected = new Set(item ? item.notification_ids || [] : []);
        const events = new Set(item ? item.events || ['any'] : ['any']);
        openModal({
          title: item ? `编辑通知规则：${item.name}` : '新增通知规则',
          width: 'wide',
          body: `
            <div class="form-grid">
              <div class="field"><label>规则名称 <span class="required">*</span></label>
                <input type="text" id="ru-name" value="${esc(item ? item.name : '')}" placeholder="例如：订单脚本失败告警"></div>
              <div class="field"><label>适用脚本</label>
                <select id="ru-script">${scriptOptions
                  .map((o) => `<option value="${o.value}" ${String(item && item.script_id ? item.script_id : '') === String(o.value) ? 'selected' : ''}>${esc(o.label)}</option>`)
                  .join('')}</select>
                <div class="help">取数管道任务请用右侧的「适用取数管道」精确匹配</div></div>
              <div class="field"><label>适用取数管道</label>
                <select id="ru-pipeline">${pipelineOptions
                  .map((o) => `<option value="${o.value}" ${String(item && item.pipeline_id ? item.pipeline_id : '') === String(o.value) ? 'selected' : ''}>${esc(o.label)}</option>`)
                  .join('')}</select>
                <div class="help">选中后只接收该管道的执行结果通知</div></div>
              <div class="field"><label>标题模板</label>
                <input type="text" id="ru-title" value="${esc(item ? item.title_template : '')}" placeholder="【{status_text}】{script_name}">
                <div class="help">可用变量：{script_name} {status_text} {duration} {started_at} {finished_at} {run_id} {error}</div></div>
              <label class="checkline" style="margin-top:22px"><input type="checkbox" id="ru-result" ${!item || item.include_result ? 'checked' : ''}> 通知中携带返回结果</label>
            </div>
            <div class="field"><label>触发状态</label>
              <div class="dot-list">${EVENT_OPTIONS.map(
                (o) => `<label class="checkline" style="margin:0"><input type="checkbox" data-event="${o.value}" ${
                  events.has(o.value) ? 'checked' : ''
                }> ${esc(o.label)}</label>`
              ).join('')}</div></div>
            <div class="field"><label>通知通道 <span class="required">*</span></label>
              <div class="dot-list">${
                list.length
                  ? list
                      .map(
                        (n) => `<label class="checkline" style="margin:0"><input type="checkbox" data-channel="${n.id}" ${
                          selected.has(n.id) ? 'checked' : ''
                        }> ${esc(n.name)}<span class="cell-sub" style="margin-left:6px">${
                          (channels.find((c) => c.value === n.channel) || {}).label || n.channel
                        }</span></label>`
                      )
                      .join('')
                  : '<span class="cell-sub">请先创建通知通道</span>'
              }</div></div>
            <label class="checkline"><input type="checkbox" id="ru-enabled" ${!item || item.enabled ? 'checked' : ''}> 启用该规则</label>`,
          footer: `<button class="btn" data-close>取消</button><button class="btn primary" id="ru-save">保存</button>`,
          onMount({ root, close }) {
            $('#ru-save', root).addEventListener('click', async () => {
              const payload = {
                name: $('#ru-name', root).value.trim(),
                script_id: $('#ru-script', root).value || null,
                pipeline_id: $('#ru-pipeline', root).value || null,
                title_template: $('#ru-title', root).value.trim(),
                include_result: $('#ru-result', root).checked,
                enabled: $('#ru-enabled', root).checked,
                events: $$('[data-event]', root)
                  .filter((el) => el.checked)
                  .map((el) => el.dataset.event),
                notification_ids: $$('[data-channel]', root)
                  .filter((el) => el.checked)
                  .map((el) => Number(el.dataset.channel)),
              };
              if (!payload.name) {
                toast('请填写规则名称', 'warn');
                return;
              }
              if (!payload.notification_ids.length) {
                toast('请至少选择一个通知通道', 'warn');
                return;
              }
              if (!payload.events.length) payload.events = ['any'];
              try {
                if (item) await api.put('/api/notify-rules/' + item.id, payload);
                else await api.post('/api/notify-rules', payload);
                close();
                toast('已保存', 'success');
                load();
              } catch (err) {
                toast(err.message, 'error');
              }
            });
          },
        });
      }

      if (tab === 'channels') renderChannels();
      else renderRules();

      container.querySelectorAll('.tab').forEach((el) =>
        el.addEventListener('click', () => {
          tab = el.dataset.tab;
          container.querySelectorAll('.tab').forEach((t) => t.classList.toggle('active', t === el));
          if (tab === 'channels') renderChannels();
          else renderRules();
        })
      );

      ctx.setSubtitle(`通知通道 ${list.length} 个 · 规则 ${rules.length} 条`);
    }

    await load();
    return null;
  },
};
