/* SQL 任务：选一个「已连接」的数据库，自己写 SQL 建任务（供脚本管理 / 数据库连接页共用） */
import { api, canEdit } from '../api.js';
import { $, esc, icon, openModal, toast } from '../ui.js';
import { navigate } from '../router.js';

export async function loadDatasources() {
  const [list, kinds] = await Promise.all([
    api.get('/api/datasources'),
    api.get('/api/datasources/kinds').catch(() => []),
  ]);
  return list.map((d) => ({
    ...d,
    kind_label: (kinds.find((k) => k.value === d.kind) || {}).label || d.kind,
  }));
}

export function datasourceOptions(list, selectedId) {
  return list
    .filter((d) => d.enabled !== false)
    .map(
      (d) =>
        `<option value="${d.id}" ${String(selectedId || '') === String(d.id) ? 'selected' : ''}>` +
        `${esc(d.name)}（${esc(d.kind_label)} · ${d.connected ? '已连接' : '未连接'}）</option>`
    )
    .join('');
}

export function datasourceLabel(list, id) {
  const ds = (list || []).find((d) => String(d.id) === String(id || ''));
  return ds ? `${ds.name}（${ds.kind_label}）` : '未选择数据库';
}

export function datasourceConnected(list, id) {
  const ds = (list || []).find((d) => String(d.id) === String(id || ''));
  return Boolean(ds && ds.connected);
}

/** 新建 SQL 任务：选数据库连接 + 写 SQL +（可选）立即运行 */
export async function openSqlTaskDialog({ datasourceId = '', sql = '', name = '', onSaved } = {}) {
  if (!canEdit()) {
    toast('当前账号没有编辑权限', 'warn');
    return null;
  }
  const list = await loadDatasources();
  const usable = list.filter((d) => d.enabled !== false);
  if (!usable.length) {
    openModal({
      title: '还没有可用的数据库连接',
      width: 'slim',
      body: `<div class="hint-bar warn">${icon('warn')}<span>请先到「数据库配置」里新增一个数据库并测试连接成功，再回来建 SQL 任务。</span></div>`,
      footer: `<button class="btn" data-close>关闭</button>
               <button class="btn primary" id="go-db">去配置数据库</button>`,
      onMount({ root, close }) {
        $('#go-db', root).addEventListener('click', () => {
          close();
          navigate('/databases');
        });
      },
    });
    return null;
  }
  const selected = String(datasourceId || '') || String((usable.find((d) => d.connected) || usable[0]).id);
  let saved = null;

  const modal = openModal({
    title: '新建 SQL 任务',
    width: 'xwide',
    body: `
      <div class="hint-bar">${icon('info')}<span>
        SQL 任务由平台在所选数据库上执行：<b>选一个已经连接好的库</b>，写你的 SQL（支持命名参数
        <code class="inline">:name</code>），保存后可以手动 / 定时 / 批量运行，结果与日志和普通脚本一样。
      </span></div>
      <div class="form-grid">
        <div class="field"><label>任务名称 <span class="required">*</span></label>
          <input type="text" id="sq-name" value="${esc(name)}" placeholder="例如：每日订单汇总入仓"></div>
        <div class="field"><label>数据库连接 <span class="required">*</span></label>
          <select id="sq-ds">${datasourceOptions(usable, selected)}</select>
          <div class="help" id="sq-ds-hint"></div></div>
        <div class="field"><label>分组</label>
          <input type="text" id="sq-category" value="SQL 任务"></div>
        <div class="field"><label>超时时间(秒)</label>
          <input type="number" id="sq-timeout" value="600"></div>
        <div class="field full"><label>SQL 语句 <span class="required">*</span></label>
          <textarea id="sq-sql" rows="9" class="mono" placeholder="SELECT * FROM orders WHERE created_at >= :start">${esc(sql)}</textarea>
          <div class="help">支持命名参数 <code class="inline">:name</code>，运行时在任务里填参数值；写操作需要该数据库关闭「只读保护」。</div></div>
        <div class="field full"><label>参数模板(JSON)</label>
          <textarea id="sq-params" rows="3">{}</textarea>
          <div class="help">定义运行时表单的默认参数，例如 <code class="inline">{"start":"2026-10-01"}</code></div></div>
      </div>
      <div id="sq-msg" style="margin-top:10px"></div>`,
    footer: `<button class="btn" data-close>取消</button>
             <button class="btn" id="sq-save-run">保存并运行</button>
             <button class="btn primary" id="sq-save">保存</button>`,
    onMount({ root, close }) {
      const dsEl = $('#sq-ds', root);
      const hint = () => {
        const ds = usable.find((d) => String(d.id) === String(dsEl.value));
        $('#sq-ds-hint', root).innerHTML = ds
          ? `${ds.connected ? '<span class="badge success">已连接</span>' : '<span class="badge failed">未连接</span>'}
             ${ds.read_only ? '<span class="badge success">只读</span>' : '<span class="badge failed">可写</span>'}
             <span class="cell-sub">${esc(ds.host || '')}${ds.port ? ':' + esc(ds.port) : ''} / ${esc(ds.database || '')}</span>`
          : '';
      };
      dsEl.addEventListener('change', hint);
      hint();

      const collect = () => {
        let params = {};
        try {
          params = JSON.parse($('#sq-params', root).value || '{}');
        } catch (e) {
          throw new Error('参数模板不是合法 JSON');
        }
        return {
          name: $('#sq-name', root).value.trim(),
          type: 'sql',
          datasource_id: Number(dsEl.value) || 0,
          category: $('#sq-category', root).value.trim() || 'SQL 任务',
          timeout_seconds: Number($('#sq-timeout', root).value) || 0,
          sql_text: $('#sq-sql', root).value,
          params_template: params,
        };
      };
      const save = async () => {
        const payload = collect();
        if (!payload.name) throw new Error('请填写任务名称');
        if (!payload.datasource_id) throw new Error('请选择数据库连接');
        if (!payload.sql_text.trim()) throw new Error('请填写 SQL 语句');
        saved = await api.post('/api/scripts', payload);
        return saved;
      };

      $('#sq-save', root).addEventListener('click', async () => {
        try {
          await save();
          close();
          toast(`SQL 任务「${saved.name}」已创建`, 'success');
          if (onSaved) onSaved(saved);
        } catch (err) {
          toast(err.message, 'error');
          $('#sq-msg', root).innerHTML = `<div class="hint-bar danger">${icon('warn')}<span>${esc(err.message)}</span></div>`;
        }
      });
      $('#sq-save-run', root).addEventListener('click', async () => {
        try {
          await save();
          const run = await api.post(`/api/scripts/${saved.id}/run`, { params: {}, wait_seconds: 30 });
          close();
          toast(`任务 #${run.id} ${run.status === 'failed' ? '执行失败' : '已提交'}`, run.status === 'failed' ? 'error' : 'success');
          if (onSaved) onSaved(saved);
          navigate('/runs/' + run.id);
        } catch (err) {
          $('#sq-msg', root).innerHTML = `<div class="hint-bar danger">${icon('warn')}<span>${esc(err.message)}</span></div>`;
        }
      });
    },
  });
  return modal;
}
