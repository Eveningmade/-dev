/* 定时任务：两个入口 —— ①定时 Python 脚本  ②定时接口取数（同平台可多选） */
import { api, canEdit } from '../api.js';
import { $, $$, confirmBox, esc, formModal, icon, parseJsonSafe, statusBadge, toast } from '../ui.js';
import { navigate } from '../router.js';

const _cronTimers = new Set();

const PRESETS = [
  { label: '每小时整点', cron: '0 * * * *' },
  { label: '每天 09:00', cron: '0 9 * * *' },
  { label: '每天 02:30', cron: '0 2 * * *' },
  { label: '每 10 分钟', cron: '*/10 * * * *' },
  { label: '工作日 09:30', cron: '30 9 * * 1-5' },
  { label: '每周一 08:00', cron: '0 8 * * 1' },
  { label: '每月 1 日 07:00', cron: '0 7 1 * *' },
];

const CRON_FIELD = {
  name: 'cron',
  label: 'cron 表达式',
  required: true,
  default: '0 9 * * *',
  help: '分 时 日 月 周，例如 <code class="inline">0 9 * * 1-5</code> 表示工作日 9:00',
};

const CONCURRENCY_FIELD = {
  name: 'concurrency_policy',
  label: '并发策略',
  type: 'select',
  options: [
    { value: 'skip', label: '上次未结束则跳过本次' },
    { value: 'queue', label: '排队并发执行' },
  ],
  default: 'skip',
};

const ENABLED_FIELD = { name: 'enabled', label: '启用该定时任务', type: 'checkbox', default: true, full: true };

function presetRow() {
  return `<div class="row" style="margin-top:-4px">
      <span class="cell-sub">快捷设置：</span>
      ${PRESETS.map((p) => `<button class="btn xs" data-preset="${p.cron}">${esc(p.label)}</button>`).join('')}
    </div>
    <div id="cron-preview" class="hint-bar" style="margin-top:12px">${icon('info')}<span>选择或填写 cron 后这里会显示未来执行时间</span></div>`;
}

// cron 快捷按钮 + 未来执行时间预览（两个入口共用）
function bindCronUi(root) {
  const cronInput = $('[data-field="cron"]', root);
  const preview = $('#cron-preview', root);
  if (!cronInput || !preview) return;
  let timer = null;
  const updatePreview = async () => {
    const cron = cronInput.value.trim();
    if (!cron) return;
    try {
      const data = await api.post('/api/schedules/preview', { cron });
      preview.innerHTML = `${icon('info')}<span><b>${esc(data.description)}</b><br/>下次执行：${data.next_fire_times
        .map((t) => esc(t))
        .join(' 、 ')}</span>`;
    } catch (err) {
      preview.innerHTML = `${icon('warn')}<span>${esc(err.message)}</span>`;
    }
  };
  cronInput.addEventListener('input', () => {
    clearTimeout(timer);
    _cronTimers.delete(timer);
    timer = setTimeout(() => {
      _cronTimers.delete(timer);
      updatePreview();
    }, 400);
    _cronTimers.add(timer);
  });
  root.querySelectorAll('[data-preset]').forEach((btn) =>
    btn.addEventListener('click', () => {
      cronInput.value = btn.dataset.preset;
      updatePreview();
    })
  );
  updatePreview();
}

export default {
  title: '定时任务',
  async render(container, args, ctx) {
    let scripts = [];
    let pipelines = [];
    let list = [];
    let tab = 'all'; // all | script | pipeline

    // 每条接口取数管道归属的平台（来自接口账号 / Cookie 存储表里写的平台名称）
    const pipelinePlatforms = (p) => {
      const s = p.summary || {};
      return Array.isArray(s.platforms) ? s.platforms.filter(Boolean) : [];
    };
    // 所有已配置的取数任务都带出来（含停用的）；平台按管道数量从多到少排
    const platformChoices = () => {
      const counter = new Map();
      pipelines.forEach((p) =>
        pipelinePlatforms(p).forEach((name) => counter.set(name, (counter.get(name) || 0) + 1))
      );
      return Array.from(counter.keys()).sort((a, b) => {
        const diff = (counter.get(b) || 0) - (counter.get(a) || 0);
        return diff !== 0 ? diff : a.localeCompare(b, 'zh');
      });
    };
    const pipelinesOfPlatform = (platform) =>
      pipelines.filter((p) => {
        const names = pipelinePlatforms(p);
        return platform ? names.includes(platform) : names.length === 0;
      });

    /* ------------------------------------------------------------------ */
    /* 入口一：定时 Python 脚本                                            */
    /* ------------------------------------------------------------------ */
    const openScriptEditor = (item) => {
      const options = scripts.map((s) => ({
        value: s.id,
        label: `${s.name}（${s.code}${s.type === 'python' ? '' : ' · ' + s.type}）`,
      }));
      if (!options.length) {
        toast('请先导入脚本', 'warn');
        navigate('/scripts');
        return;
      }
      formModal({
        title: item ? `编辑脚本定时：${item.name}` : '新建脚本定时任务',
        width: 'wide',
        submitText: item ? '保存' : '创建',
        fields: [
          { name: 'name', label: '任务名称', required: true, placeholder: '例如：每日订单抓取' },
          { name: 'script_id', label: '执行脚本', type: 'select', required: true, options },
          CRON_FIELD,
          CONCURRENCY_FIELD,
          { name: 'timeout_seconds', label: '超时时间(秒)', type: 'number', default: 0, help: '0 表示使用脚本默认超时' },
          {
            name: 'params',
            label: '运行参数(JSON)',
            type: 'code',
            full: true,
            help: '以 JSON 传给脚本，支持 <code class="inline">{{cred:店铺账号名}}</code> 引用凭证库中的账号密码',
          },
          ENABLED_FIELD,
        ],
        values: item
          ? { ...item, params: JSON.stringify(item.params || {}, null, 2) }
          : { enabled: true, cron: '0 9 * * *', concurrency_policy: 'skip', timeout_seconds: 0, params: '{}' },
        extra: presetRow(),
        onMount({ root }) {
          bindCronUi(root);
        },
        async onSubmit(values, { close }) {
          const params = parseJsonSafe(values.params, null);
          if (params === null) throw new Error('运行参数不是合法的 JSON');
          const payload = {
            name: values.name,
            script_id: Number(values.script_id),
            cron: values.cron,
            concurrency_policy: values.concurrency_policy,
            timeout_seconds: values.timeout_seconds,
            params,
            enabled: values.enabled,
            notification_rule_ids: item ? item.notification_rule_ids || [] : [],
          };
          if (item) await api.put('/api/schedules/' + item.id, payload);
          else await api.post('/api/schedules', payload);
          close();
          toast(item ? '已保存' : '脚本定时任务已创建', 'success');
          load();
        },
      });
    };

    /* ------------------------------------------------------------------ */
    /* 入口二：定时接口取数（先选运行平台 → 勾选该平台下的多个任务）        */
    /* ------------------------------------------------------------------ */
    const openPipelineEditor = (item) => {
      if (!pipelines.length) {
        toast('请先配置「接口取数」管道', 'warn');
        navigate('/pipelines');
        return;
      }
      // 已选的取数任务（编辑回显；兼容只有单个 pipeline_id 的旧数据）
      const initialIds = (
        item
          ? item.pipeline_ids && item.pipeline_ids.length
            ? item.pipeline_ids
            : item.pipeline_id
            ? [item.pipeline_id]
            : []
          : []
      ).map(String);
      const pool = platformChoices();
      const firstSelected = pipelines.find((p) => String(p.id) === initialIds[0]);
      const initialPlatform =
        (item && item.platform_name) || (firstSelected ? pipelinePlatforms(firstSelected)[0] || '' : pool[0] || '');
      if (initialPlatform && !pool.includes(initialPlatform)) pool.unshift(initialPlatform);

      const platformOptionHtml =
        pool
          .map(
            (name) => `<option value="${esc(name)}" ${name === initialPlatform ? 'selected' : ''}>${esc(name)}</option>`
          )
          .join('') +
        `<option value="__none__" ${initialPlatform ? '' : 'selected'}>未指定平台（管道未配账号平台）</option>`;

      const pickerHtml = `
        <div id="pipe-picker">
          <div class="field" style="margin-bottom:10px">
            <label>运行平台 <span class="required">*</span></label>
            <select id="pp-platform" style="max-width:340px">${platformOptionHtml}</select>
            <div class="help">选平台后，下面<b>只查询该平台的接口取数任务</b>；一个定时任务只跑一个平台</div>
          </div>
          <div class="field" style="margin-bottom:6px">
            <label>接口取数任务（<b>可多选</b>，仅限上面所选平台）</label>
            <div id="pp-selected" style="display:flex;gap:6px;flex-wrap:wrap;margin-bottom:6px"></div>
            <input type="text" id="pp-search" autocomplete="off"
                   placeholder="留空显示该平台全部任务；输入关键字可筛选（如 sku / 库存 / 立减）">
            <div id="pp-dropdown" class="card"
                 style="margin-top:6px;max-height:280px;overflow:auto"></div>
            <div class="cell-sub" id="pp-count" style="margin-top:6px"></div>
            <input type="hidden" data-field="pipeline_ids" value="">
            <input type="hidden" data-field="platform_name" value="">
          </div>
        </div>`;

      formModal({
        title: item ? `编辑取数定时：${item.name}` : '新建接口取数定时任务',
        width: 'wide',
        submitText: item ? '保存' : '创建',
        fields: [
          { name: 'name', label: '任务名称', required: true, placeholder: '例如：每天 9 点抓取猫超数据' },
          { type: 'html', html: pickerHtml },
          CRON_FIELD,
          { ...CONCURRENCY_FIELD, help: '所选取数任务中任意一个还在跑：skip=跳过本次，queue=排队再跑' },
          ENABLED_FIELD,
        ],
        values: {
          ...(item || {}),
          cron: (item && item.cron) || '0 9 * * *',
          concurrency_policy: (item && item.concurrency_policy) || 'skip',
          enabled: item ? item.enabled : true,
        },
        extra: presetRow(),
        onMount({ root }) {
          const platformSel = $('#pp-platform', root);
          const searchInput = $('#pp-search', root);
          const dropdown = $('#pp-dropdown', root);
          const chipsBox = $('#pp-selected', root);
          const countBox = $('#pp-count', root);
          const hiddenIds = $('[data-field="pipeline_ids"]', root);
          const hiddenPlatform = $('[data-field="platform_name"]', root);
          const currentPlatform = () => (platformSel.value === '__none__' ? '' : platformSel.value);
          // 每个平台各自记住勾选：切走再切回来不会丢；提交时只保存当前平台
          const chosenByPlatform = new Map();
          const setOf = (key) => {
            if (!chosenByPlatform.has(key)) chosenByPlatform.set(key, new Set());
            return chosenByPlatform.get(key);
          };
          initialIds.forEach((id) => setOf(initialPlatform || '').add(String(id)));

          // 模糊查询：任务名称或入库表名包含关键字即命中（不区分大小写）
          const matchRows = () => {
            const keyword = (searchInput.value || '').trim().toLowerCase();
            const rows = pipelinesOfPlatform(currentPlatform());
            if (!keyword) return rows;
            return rows.filter((p) => {
              const table = String(((p.summary || {}).table) || '').toLowerCase();
              return String(p.name || '').toLowerCase().includes(keyword) || table.includes(keyword);
            });
          };

          const syncHidden = () => {
            const platform = currentPlatform();
            const selected = setOf(platform);
            hiddenIds.value = JSON.stringify(Array.from(selected).map(Number));
            hiddenPlatform.value = platform;
            const others = Array.from(chosenByPlatform.entries())
              .filter(([key, set]) => key !== platform && set.size)
              .reduce((sum, [, set]) => sum + set.size, 0);
            countBox.innerHTML =
              `当前平台已选 <b>${selected.size}</b> 条` +
              (others
                ? `<span style="color:var(--warn,#c77)">　其他平台另有 ${others} 条勾选，保存时只取当前平台的</span>`
                : '');
          };

          // 已选任务：标签形式展示，点击标签即移除
          const renderChips = () => {
            const selected = setOf(currentPlatform());
            const items = Array.from(selected).map((id) => {
              const hit = pipelines.find((p) => String(p.id) === String(id));
              return { id: String(id), name: hit ? hit.name : `#${id}` };
            });
            chipsBox.innerHTML = items.length
              ? items
                  .map(
                    (it) => `<span class="tag" data-chip="${esc(it.id)}" title="点击移除该任务"
                        style="cursor:pointer;display:inline-flex;align-items:center;gap:4px">
                        <span>${esc(it.name)}</span><b>×</b></span>`
                  )
                  .join('')
              : '<span class="cell-sub">还没有选择任务：在下方列表里勾选要定时的接口取数任务</span>';
            chipsBox.querySelectorAll('[data-chip]').forEach((el) =>
              el.addEventListener('click', () => {
                setOf(currentPlatform()).delete(String(el.dataset.chip));
                syncHidden();
                renderChips();
                renderDropdown();
              })
            );
          };

          // 输入框下方的任务列表：留空=全部，输入=模糊筛选，勾选即添加
          const renderDropdown = () => {
            const rows = matchRows();
            const allRows = pipelinesOfPlatform(currentPlatform());
            const selected = setOf(currentPlatform());
            const keyword = (searchInput.value || '').trim();
            const offCount = allRows.filter((p) => !p.enabled).length;
            const head = `<div style="display:flex;align-items:center;gap:8px;padding:6px 10px;
                    border-bottom:1px solid var(--line);background:var(--white,#fff);position:sticky;top:0;z-index:1">
                <span class="cell-sub">${
                  keyword
                    ? `匹配 ${rows.length} / ${allRows.length} 条`
                    : `共 ${allRows.length} 条${offCount ? `（含 ${offCount} 条已停用）` : ''}`
                }</span>
                <span style="flex:1"></span>
                <button class="btn xs" type="button" data-dd-all>全选${keyword ? '匹配项' : ''}</button>
                <button class="btn xs" type="button" data-dd-clear>清空</button>
              </div>`;
            const list = rows.length
              ? rows
                  .map((p) => {
                    const s = p.summary || {};
                    const meta = [s.table ? `入库表 ${s.table}` : '未配入库', s.paging || '', s.method || '']
                      .filter(Boolean)
                      .join(' · ');
                    return `<label class="checkline" data-dd-row
                        style="display:flex;gap:10px;align-items:flex-start;padding:7px 10px;
                               border-bottom:1px solid var(--line)${p.enabled ? '' : ';opacity:.6'}">
                    <input type="checkbox" data-pid="${p.id}" ${selected.has(String(p.id)) ? 'checked' : ''}>
                    <span>${esc(p.name)}${
                      p.enabled ? '' : ' <span class="badge">已停用</span>'
                    }<div class="cell-sub mono">${esc(meta)}</div></span>
                  </label>`;
                  })
                  .join('')
              : `<div class="empty" style="padding:14px">${
                  allRows.length ? '没有匹配的任务，换个关键字试试' : '该平台下还没有接口取数任务'
                }</div>`;
            dropdown.innerHTML = head + list;
            dropdown.querySelectorAll('[data-pid]').forEach((box) =>
              box.addEventListener('change', () => {
                const set = setOf(currentPlatform());
                if (box.checked) set.add(String(box.dataset.pid));
                else set.delete(String(box.dataset.pid));
                syncHidden();
                renderChips();
              })
            );
            dropdown.querySelector('[data-dd-all]').addEventListener('click', () => {
              const set = setOf(currentPlatform());
              rows.forEach((p) => set.add(String(p.id)));
              syncHidden();
              renderChips();
              renderDropdown();
            });
            dropdown.querySelector('[data-dd-clear]').addEventListener('click', () => {
              setOf(currentPlatform()).clear();
              syncHidden();
              renderChips();
              renderDropdown();
            });
          };

          searchInput.addEventListener('input', renderDropdown);
          searchInput.addEventListener('keydown', (ev) => {
            if (ev.key === 'Enter') {
              // 回车添加第一条匹配项，连续输入 + 回车可以快速多选
              ev.preventDefault();
              const first = dropdown.querySelector('[data-pid]');
              if (first) {
                first.checked = !first.checked;
                first.dispatchEvent(new Event('change'));
              }
            }
          });

          // 切换平台：已选按平台各自保留，列表与标签联动刷新
          platformSel.addEventListener('change', () => {
            syncHidden();
            renderChips();
            renderDropdown();
            const kept = setOf(currentPlatform()).size;
            if (kept) toast(`「${currentPlatform() || '未指定平台'}」已保留 ${kept} 条勾选`, 'success');
          });

          syncHidden();
          renderChips();
          // 输入框为空时直接列出该平台的全部任务（不需要先输入关键字）
          renderDropdown();
          bindCronUi(root);
        },
        async onSubmit(values, { close }) {
          let ids = [];
          try {
            ids = JSON.parse(values.pipeline_ids || '[]').map(Number).filter((n) => n > 0);
          } catch (err) {
            ids = [];
          }
          if (!ids.length)
            throw new Error('当前平台还没有勾选接口取数任务（切换平台后只保存当前平台的勾选）');
          const payload = {
            name: values.name,
            cron: values.cron,
            concurrency_policy: values.concurrency_policy,
            enabled: values.enabled,
            params: {},
            pipeline_ids: ids,
            pipeline_id: ids[0],
            platform_name: values.platform_name || '',
            notification_rule_ids: item ? item.notification_rule_ids || [] : [],
          };
          if (item) await api.put('/api/schedules/' + item.id, payload);
          else await api.post('/api/schedules', payload);
          close();
          toast(item ? '已保存' : '取数定时任务已创建', 'success');
          load();
        },
      });
    };

    const openEditor = (item) => {
      if (item && item.target_type === 'pipeline') openPipelineEditor(item);
      else openScriptEditor(item);
    };

    /* ------------------------------------------------------------------ */
    const paint = () => {
      const editable = canEdit();
      const counts = {
        all: list.length,
        script: list.filter((i) => i.target_type !== 'pipeline').length,
        pipeline: list.filter((i) => i.target_type === 'pipeline').length,
      };
      const visible =
        tab === 'all'
          ? list
          : list.filter((i) => (tab === 'pipeline' ? i.target_type === 'pipeline' : i.target_type !== 'pipeline'));

      container.innerHTML = `
        <div class="hint-bar">${icon('info')}<span>
          两个入口分开创建：<b>定时 Python 脚本</b>跑单个脚本；<b>定时接口取数</b>跑取数管道，
          一个定时任务可勾选<b>同一平台下的多个</b>取数任务，到点依次触发。
        </span></div>

        <div class="toolbar">
          <button class="btn primary" id="btn-new-script" ${editable ? '' : 'disabled'}>${icon('script', 15)} 新建脚本定时</button>
          <button class="btn primary" id="btn-new-pipeline" ${editable ? '' : 'disabled'}>${icon('database', 15)} 新建接口取数定时</button>
          <div class="spacer"></div>
          <span class="badge plain">cron：分 时 日 月 周（周：0=周一，0-6）</span>
          <button class="btn" id="btn-refresh">${icon('refresh', 15)} 刷新</button>
        </div>

        <div class="tabs" id="sch-tabs">
          <div class="tab ${tab === 'all' ? 'active' : ''}" data-tab="all">全部 (${counts.all})</div>
          <div class="tab ${tab === 'script' ? 'active' : ''}" data-tab="script">Python 脚本 (${counts.script})</div>
          <div class="tab ${tab === 'pipeline' ? 'active' : ''}" data-tab="pipeline">接口取数 (${counts.pipeline})</div>
        </div>

        <div class="card">
          <div class="card-body tight">
            <div class="table-wrap">
              <table class="tbl">
                <thead><tr>
                  <th>任务名称</th><th>执行对象</th><th>执行计划</th><th>下次执行</th>
                  <th>上次结果</th><th>并发策略</th><th>状态</th><th style="width:250px">操作</th>
                </tr></thead>
                <tbody>
                  ${
                    visible.length
                      ? visible
                          .map(
                            (item) => `<tr>
                      <td><div class="cell-main">${esc(item.name)}</div>
                          <div class="cell-sub">创建人 ${esc(item.created_by || '-')} · ${esc(item.created_at || '')}</div></td>
                      <td>${
                        item.target_type === 'pipeline'
                          ? `<span class="badge plain primary">接口取数${
                              item.pipeline_count > 1 ? ' ×' + item.pipeline_count : ''
                            }</span> ${esc(item.pipeline_name || '')}`
                          : `<span class="badge plain">Python 脚本</span> ${esc(item.script_name)}`
                      }
                          <div class="cell-sub mono" title="${esc(
                            (item.pipeline_names || []).join('、') || item.script_code || ''
                          )}">${esc(
                            item.target_type === 'pipeline'
                              ? [item.platform_name, (item.pipeline_names || []).join('、')]
                                  .filter(Boolean)
                                  .join(' · ')
                              : item.script_code || ''
                          )}</div></td>
                      <td><code class="inline">${esc(item.cron)}</code>
                          <div class="cell-sub">${esc(item.description || '')}</div></td>
                      <td>${item.enabled ? esc(item.next_run_at || '-') : '<span class="cell-sub">已停用</span>'}</td>
                      <td>${item.last_status ? statusBadge(item.last_status) : '-'}
                          <div class="cell-sub">${esc(item.last_run_at || '')}</div></td>
                      <td><span class="badge plain">${item.concurrency_policy === 'skip' ? '在跑则跳过' : '排队并发'}</span></td>
                      <td>${item.enabled ? '<span class="badge success">已启用</span>' : '<span class="badge">已停用</span>'}</td>
                      <td>
                        ${
                          editable
                            ? `<button class="btn xs" data-run="${item.id}">${icon('play', 13)} 立即执行</button>
                               <button class="btn xs" data-edit="${item.id}">${icon('edit', 13)} 编辑</button>
                               <button class="btn xs" data-toggle="${item.id}">${item.enabled ? '停用' : '启用'}</button>
                               <button class="btn xs danger" data-del="${item.id}">${icon('trash', 13)}</button>`
                            : '<span class="cell-sub">只读</span>'
                        }
                      </td>
                    </tr>`
                          )
                          .join('')
                      : `<tr><td colspan="8"><div class="empty">${
                          tab === 'pipeline'
                            ? '还没有接口取数定时任务，点「新建接口取数定时」创建'
                            : tab === 'script'
                            ? '还没有脚本定时任务，点「新建脚本定时」创建'
                            : '还没有定时任务：用上方两个入口分别创建脚本定时 / 取数定时'
                        }</div></td></tr>`
                  }
                </tbody>
              </table>
            </div>
          </div>
        </div>`;

      ctx.setSubtitle(
        `共 ${list.length} 个定时任务（脚本 ${counts.script} / 接口取数 ${counts.pipeline}），启用 ${
          list.filter((i) => i.enabled).length
        } 个`
      );

      $$('.tab', container).forEach((el) =>
        el.addEventListener('click', () => {
          tab = el.dataset.tab;
          paint();
        })
      );
      $('#btn-new-script', container).addEventListener('click', () => openScriptEditor(null));
      $('#btn-new-pipeline', container).addEventListener('click', () => openPipelineEditor(null));
      $('#btn-refresh', container).addEventListener('click', load);

      container.querySelectorAll('[data-edit]').forEach((btn) =>
        btn.addEventListener('click', () => openEditor(list.find((i) => String(i.id) === btn.dataset.edit)))
      );
      container.querySelectorAll('[data-run]').forEach((btn) =>
        btn.addEventListener('click', async () => {
          const run = await api.post(`/api/schedules/${btn.dataset.run}/run-now`);
          const more = run.sub_runs > 1 ? `（共 ${run.sub_runs} 个任务）` : '';
          toast(`已触发任务 #${run.id}${more}`, 'success');
          navigate('/runs/' + run.id);
        })
      );
      container.querySelectorAll('[data-toggle]').forEach((btn) =>
        btn.addEventListener('click', async () => {
          const item = list.find((i) => String(i.id) === btn.dataset.toggle);
          await api.post(`/api/schedules/${item.id}/toggle`, { enabled: !item.enabled });
          toast(item.enabled ? '已停用' : '已启用', 'success');
          load();
        })
      );
      container.querySelectorAll('[data-del]').forEach((btn) =>
        btn.addEventListener('click', async () => {
          const ok = await confirmBox('删除后该定时任务不再触发，确定删除？', { danger: true, okText: '删除' });
          if (!ok) return;
          await api.del('/api/schedules/' + btn.dataset.del);
          toast('已删除', 'success');
          load();
        })
      );
    };

    async function load() {
      const [scheduleList, scriptList, pipelineList] = await Promise.all([
        api.get('/api/schedules'),
        api.get('/api/scripts?page_size=200'),
        api.get('/api/pipelines'),
      ]);
      list = scheduleList || [];
      scripts = scriptList.items || [];
      pipelines = pipelineList.items || [];
      paint();
    }

    await load();
    return () => {
      _cronTimers.forEach((item) => clearTimeout(item));
      _cronTimers.clear();
    };
  },
};
