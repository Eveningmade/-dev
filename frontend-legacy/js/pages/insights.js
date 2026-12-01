/* 数据洞察：语义层 + 受控 Text-to-SQL + 血缘 + 看板沉淀 */
import { api, download } from '../api.js';
import { $, esc, icon, toast } from '../ui.js';

const QUICK = [
  '对比上个月和这个月巨量引擎的消耗，画个柱状图',
  '最近7天慧经营订单趋势',
  '巨量引擎消耗按计划排名',
];
const THINK_STEPS = ['正在理解业务意图…', '生成只读 SQL 查询…', '正在拉取数据…', '正在渲染可视化图表…'];
const SAVED_KEY = 'sp_insight_saved';

function hasNumericColumns(columns = []) {
  return columns.some((col) => {
    const name = (col.column || '').toLowerCase();
    if (['id', 'ad_id', 'anchor_id'].includes(name)) return false;
    // 后端采样后标记：文本列里存的其实是数字（入库时统一建成了 nvarchar）
    if (col.numeric_like) return true;
    const dtype = (col.type || '').toLowerCase();
    if (['int', 'float', 'decimal', 'numeric', 'money', 'real', 'double'].some((word) => dtype.includes(word))) return true;
    return ['消耗', '金额', '订单', '数量', '库存', '条数'].some((word) => (col.cn || '').includes(word) || name.includes(word));
  });
}

function loadSaved() {
  try {
    const value = JSON.parse(localStorage.getItem(SAVED_KEY) || '[]');
    return Array.isArray(value) ? value : [];
  } catch (err) {
    return [];
  }
}

function chartSvg(result, small = false) {
  const rows = (result.rows || []).slice(0, 20);
  if (!rows.length) return `<div class="empty">${icon('chart', 22)}<div>暂无可绘制的数据</div></div>`;
  const values = rows.map((r) => Number(r.value) || 0);
  const max = Math.max(...values, 1);
  const width = 760;
  const height = 240;
  const pad = 36;
  const step = (width - pad * 2) / rows.length;
  const y = (value) => height - pad - (value / max) * (height - pad * 2);
  const cls = small ? 'chart-svg small' : 'chart-svg';

  if (result.chart_type === 'line') {
    const points = rows.map((row, i) => `${pad + i * step + step / 2},${y(Number(row.value) || 0)}`).join(' ');
    return `<svg class="${cls}" viewBox="0 0 ${width} ${height}" preserveAspectRatio="xMidYMid meet">
      <line x1="${pad}" y1="${height - pad}" x2="${width - pad}" y2="${height - pad}" stroke="#e5e7eb" />
      <line x1="${pad}" y1="${pad}" x2="${pad}" y2="${height - pad}" stroke="#e5e7eb" />
      <polyline points="${points}" fill="none" stroke="#2563eb" stroke-width="2.5" />
      ${rows.map((row, i) => `<circle cx="${pad + i * step + step / 2}" cy="${y(Number(row.value) || 0)}" r="3.5" fill="#2563eb"><title>${esc(row.dim)}: ${esc(row.value)}</title></circle>
        <text x="${pad + i * step + step / 2}" y="${height - 12}" text-anchor="middle" font-size="10" fill="#6b7280">${esc(String(row.dim).slice(-5))}</text>`).join('')}
    </svg>`;
  }

  const labelEvery = Math.ceil(rows.length / 12);
  return `<svg class="${cls}" viewBox="0 0 ${width} ${height}" preserveAspectRatio="xMidYMid meet">
    <line x1="${pad}" y1="${height - pad}" x2="${width - pad}" y2="${height - pad}" stroke="#e5e7eb" />
    ${rows.map((row, i) => {
      const value = Number(row.value) || 0;
      const barHeight = Math.max((height - pad) - y(value), 1);
      const label = i % labelEvery === 0
        ? `<text x="${pad + i * step + step / 2}" y="${height - 12}" text-anchor="middle" font-size="10" fill="#6b7280">${esc(String(row.dim).slice(-5))}</text>`
        : '';
      return `<rect x="${pad + i * step + step * 0.18}" y="${height - pad - barHeight}" width="${step * 0.64}" height="${barHeight}" rx="3" fill="#2563eb"><title>${esc(row.dim)}: ${esc(row.value)}</title></rect>${label}`;
    }).join('')}
  </svg>`;
}

function emptyResultHtml() {
  return `<div class="insight-chart-slot">
    <div class="insight-empty-icon">${icon('sparkles', 36)}</div>
    <p>输入你的业务问题，AI 将为您实时生成可视化图表。</p>
    <span>基于平台统一指标库生成 · 结果可一键保存为看板</span>
  </div>`;
}

function thinkingHtml(step) {
  return `<div class="insight-thinking">
    <div class="insight-thinking-head">${icon('sparkles', 15)} ${esc(THINK_STEPS[step] || THINK_STEPS[0])}</div>
    <div class="insight-thinking-track"><i style="width:${((step + 1) / THINK_STEPS.length) * 100}%"></i></div>
    <div class="insight-thinking-steps">
      ${THINK_STEPS.map((name, i) => `<span class="${i <= step ? 'on' : ''}">${esc(name)}</span>`).join('')}
    </div>
  </div>`;
}

function resultHtml(result) {
  if (!result) return emptyResultHtml();
  const semantic = result.semantic || {};
  return `<div class="insight-result">
    <div class="insight-result-head">
      <div>
        <h3>${esc(result.title)}</h3>
        <p class="cell-sub">${esc(result.summary || result.reply || '')}</p>
      </div>
      <div class="actions">
        <button class="btn xs" data-drilldown title="在下方数据浏览器中查看明细">下钻查明细</button>
        <button class="btn xs primary" data-save-chart title="保存到我的看板">${icon('plus', 12)} 保存为看板</button>
      </div>
    </div>
    ${chartSvg(result)}
    <div class="insight-semantic">
      <div><span>业务指标</span><b>${esc(semantic.metric_cn || '')}</b>（<code class="inline">${esc(semantic.metric || '')}</code>）</div>
      <div><span>分析维度</span><b>${esc(semantic.dimension_cn || '')}</b>（<code class="inline">${esc(semantic.dimension || '')}</code>）</div>
      <div><span>时间范围</span><b>${esc(semantic.date_start || '全部')} ~ ${esc(semantic.date_end || '全部')}</b></div>
    </div>
    <details class="insight-sql"><summary>查看生成的 SQL（只读）</summary><pre>${esc(result.sql || '')}</pre></details>
  </div>`;
}

function lineageTopology(lineage) {
  const first = lineage.items[0] || {};
  const nodes = [
    { title: '数据源接口', value: first.source_type || 'HTTP API' },
    { title: '采集任务', value: lineage.pipeline },
    { title: '执行节点', value: first.worker_name || '本机节点' },
    { title: '业务数据表', value: lineage.table },
  ];
  const width = 760;
  const boxW = 166;
  const gap = (width - boxW * 4) / 3;
  return `<svg class="lineage-flow" viewBox="0 0 ${width} 92" preserveAspectRatio="xMidYMid meet">
    ${nodes.map((node, i) => {
      const x = i * (boxW + gap);
      return `<rect x="${x}" y="18" width="${boxW}" height="54" rx="6" fill="#fff" stroke="#d1d5db" />
        <text x="${x + boxW / 2}" y="39" text-anchor="middle" font-size="11" fill="#6b7280">${esc(node.title)}</text>
        <text x="${x + boxW / 2}" y="57" text-anchor="middle" font-size="12" font-weight="600" fill="#111827">${esc(String(node.value).slice(0, 16))}</text>
        ${i < nodes.length - 1 ? `<line x1="${x + boxW}" y1="45" x2="${x + boxW + gap}" y2="45" stroke="#2563eb" stroke-width="1.5" /><path d="M${x + boxW + gap - 5} 41 l5 4 -5 4" fill="none" stroke="#2563eb" stroke-width="1.5" />` : ''}`;
    }).join('')}
  </svg>`;
}

function lineageHtml(lineage) {
  if (!lineage) return '';
  return `<div class="card" id="lineage-card">
    <div class="card-head"><h3>${icon('link', 15)} 数据血缘 · ${esc(lineage.table)}</h3><span class="cell-sub">最近 ${lineage.items.length} 次入库</span></div>
    <div class="card-body">
      ${lineageTopology(lineage)}
      ${lineage.items.length ? lineage.items.map((item) => `<div class="lineage-item">
        <div class="lineage-dot"></div>
        <div class="lineage-main">
          <div class="lineage-title">
            <span class="badge ${item.status}">${esc(item.status)}</span>
            <code class="inline">#${item.run_id}</code>
            <b>${esc(item.source_type || '接口取数')}</b>
            <span class="cell-sub">${esc(item.queued_at)}</span>
          </div>
          <div class="cell-sub lineage-meta">
            ${esc(item.source_url || '来源接口未记录')}
            · ${esc(item.triggered_by || item.trigger_type || '')}
            · ${esc(item.worker_name)}
            · 入库 ${esc(item.rows)} 行
          </div>
        </div>
      </div>`).join('') : '<div class="empty">暂无运行记录</div>'}
    </div>
  </div>`;
}

function savedHtml(saved) {
  if (!saved.length) {
    return `<div class="insight-chart-slot">
      <div class="insight-empty-icon">${icon('chart', 28)}</div>
      <p>还没有保存的图表。</p>
      <span>在分析结果右上角点击「保存为看板」，即可沉淀为常用卡片</span>
    </div>`;
  }
  return `<div class="saved-grid">${saved.map((item) => `<div class="saved-card">
    <div class="saved-card-head"><b>${esc(item.title)}</b><button class="btn xs ghost" data-remove-saved="${esc(item.id)}">移除</button></div>
    <p class="cell-sub">${esc(item.at)}</p>
    ${chartSvg(item.result, true)}
  </div>`).join('')}</div>`;
}

export default {
  title: '数据洞察',
  async render(container, args, ctx) {
    ctx.setTitle('数据洞察');
    ctx.setSubtitle('结合业务模型，用自然语言实时生成可视化分析');

    let tables = [];
    let selected = null;
    let result = null;
    let browse = null;
    let lineage = null;
    let queryText = QUICK[0];
    let dateStart = '';
    let dateEnd = '';
    let keyword = '';
    let busy = false;
    let thinkStep = 0;
    let thinkTimer = null;
    let saved = loadSaved();
    let view = 'analysis';

    try {
      tables = await api.get('/api/insights/tables');
    } catch (err) {
      toast('加载数据表失败：' + err.message, 'error');
    }
    selected = tables[0] || null;

    function selectedTable() {
      return tables.find((item) => item.pipeline_id === Number(selected && selected.pipeline_id));
    }

    function startThink() {
      thinkStep = 0;
      stopThink();
      thinkTimer = setInterval(() => {
        if (thinkStep < THINK_STEPS.length - 1) {
          thinkStep += 1;
          draw();
        }
      }, 700);
    }

    function stopThink() {
      if (thinkTimer) clearInterval(thinkTimer);
      thinkTimer = null;
    }

    function draw() {
      const table = selectedTable();
      const canAnalyze = !table || hasNumericColumns(table.columns);
      container.innerHTML = `<div class="insight-layout">
        <div class="card">
          <div class="card-head">
            <h3>${icon('sparkles', 16)} 自然语言分析</h3>
            <div class="actions insight-view-tabs">
              <button class="btn xs ${view === 'analysis' ? 'primary' : 'ghost'}" data-view="analysis">分析</button>
              <button class="btn xs ${view === 'saved' ? 'primary' : 'ghost'}" data-view="saved">我的看板 · ${saved.length}</button>
            </div>
          </div>
          <div class="card-body">
            ${view === 'analysis' ? `
            <div class="insight-quick">
              ${QUICK.map((q) => `<button class="insight-pill" data-quick="${esc(q)}">${esc(q)}</button>`).join('')}
            </div>
            <div class="insight-select-wrap">
              <select id="insight-table" aria-label="数据表">
                ${tables.map((item) => `<option value="${item.pipeline_id}" ${table && item.pipeline_id === table.pipeline_id ? 'selected' : ''}>${esc(item.name)} · ${esc(item.table)}</option>`).join('')}
              </select>
              ${icon('chevron-down', 12)}
            </div>
            <div class="insight-composer">
              <textarea id="insight-input" rows="2" placeholder="输入你的业务问题，例如：对比上个月和这个月巨量引擎的消耗">${esc(queryText)}</textarea>
              <button class="insight-send" id="insight-analyze" title="${canAnalyze ? '开始分析' : '当前表没有可统计的数值字段'}" ${busy || !canAnalyze ? 'disabled' : ''}>${icon('send', 16)}</button>
            </div>
            ${canAnalyze ? '' : '<div class="insight-field-hint">当前表仅有文本字段，无法生成统计图表，请切换包含数值的表</div>'}
            ${busy ? thinkingHtml(thinkStep) : resultHtml(result)}` : savedHtml(saved)}
          </div>
        </div>

        <div class="card" id="insight-browser">
          <div class="card-head">
            <h3>${icon('database', 16)} 数据浏览器</h3>
            <div class="actions insight-filters">
              <input type="date" id="insight-start" value="${esc(dateStart)}" />
              <span class="cell-sub">至</span>
              <input type="date" id="insight-end" value="${esc(dateEnd)}" />
              <input id="insight-keyword" value="${esc(keyword)}" placeholder="按关键词筛选" />
              <button class="btn sm primary" id="insight-browse">${icon('search', 13)} 查询</button>
              <button class="btn sm ghost" id="insight-export">${icon('download', 13)} 导出 Excel</button>
              <button class="btn sm ghost" id="insight-lineage">${icon('link', 13)} 血缘</button>
            </div>
          </div>
          <div class="card-body tight">
            ${browse ? browseHtml(browse) : '<div class="empty">选择数据表后自动展示数据，也可以设置条件后点「查询」</div>'}
          </div>
        </div>

        ${lineageHtml(lineage)}
      </div>`;
      bind();
    }

    function browseHtml(data) {
      const cols = (data.columns || []).slice(0, 12);
      const rows = (data.rows || []).slice(0, 100);
      return `<div class="table-wrap"><table class="tbl">
        <thead><tr>${cols.map((c) => `<th title="${esc(c.column)}">${esc(c.cn)}</th>`).join('')}</tr></thead>
        <tbody>${rows.map((row) => `<tr>${cols.map((c) => `<td title="${esc(row[c.column])}">${esc(String(row[c.column] ?? '-')).slice(0, 60)}</td>`).join('')}</tr>`).join('')}</tbody>
      </table></div>
      <div class="insight-browse-foot">显示 ${rows.length} / ${data.rowcount} 行${data.truncated ? '（已截断）' : ''}</div>`;
    }

    async function analyze(text) {
      queryText = (text || ($('#insight-input', container) || {}).value || '').trim();
      if (!queryText || busy) return;
      const current = selectedTable();
      if (current && !hasNumericColumns(current.columns)) {
        toast('当前表仅有文本字段，无法生成统计图表', 'warn');
        return;
      }
      busy = true;
      result = null;
      startThink();
      draw();
      try {
        const resp = await api.post('/api/insights/query', {
          message: queryText,
          pipeline_id: selected ? selected.pipeline_id : null,
        });
        // 接口返回 {reply, card}，图表/看板渲染的是 card 本身
        const card = resp && resp.card ? resp.card : null;
        result = card ? { ...card, reply: (resp && resp.reply) || '' } : null;
        if (!card && resp && resp.reply) toast(resp.reply, 'warn');
      } catch (err) {
        toast('分析失败：' + err.message, 'error');
      } finally {
        stopThink();
        busy = false;
        draw();
      }
    }

    async function loadBrowse() {
      if (!selected) return;
      try {
        browse = await api.get(`/api/insights/tables/${encodeURIComponent(selected.table)}/rows?pipeline_id=${selected.pipeline_id}&date_start=${encodeURIComponent(dateStart)}&date_end=${encodeURIComponent(dateEnd)}&keyword=${encodeURIComponent(keyword)}&limit=100`);
        draw();
      } catch (err) {
        toast('查询失败：' + err.message, 'error');
      }
    }

    async function loadLineage() {
      if (!selected) return;
      try {
        lineage = await api.get(`/api/insights/tables/${encodeURIComponent(selected.table)}/lineage?pipeline_id=${selected.pipeline_id}`);
        draw();
      } catch (err) {
        toast('血缘加载失败：' + err.message, 'error');
      }
    }

    function saveChart() {
      if (!result) return;
      saved = [{
        id: Date.now(),
        title: result.title,
        at: new Date().toLocaleString('zh-CN', { hour12: false }),
        result,
      }].concat(saved).slice(0, 12);
      localStorage.setItem(SAVED_KEY, JSON.stringify(saved));
      toast('已保存到「我的看板」', 'success');
      draw();
    }

    function drilldown() {
      if (!result || !result.semantic) return;
      dateStart = result.semantic.date_start || '';
      dateEnd = result.semantic.date_end || '';
      keyword = '';
      view = 'analysis';
      draw();
      loadBrowse();
      const browser = $('#insight-browser', container);
      if (browser) browser.scrollIntoView({ behavior: 'smooth', block: 'start' });
    }

    function bind() {
      container.querySelectorAll('[data-view]').forEach((btn) => {
        btn.addEventListener('click', () => { view = btn.dataset.view; draw(); });
      });
      const select = $('#insight-table', container);
      if (select) select.addEventListener('change', (ev) => {
        selected = tables.find((item) => item.pipeline_id === Number(ev.target.value)) || null;
        result = null; browse = null; lineage = null;
        draw();
        loadBrowse();
      });
      container.querySelectorAll('[data-quick]').forEach((btn) => {
        btn.addEventListener('click', () => analyze(btn.dataset.quick));
      });
      const analyzeBtn = $('#insight-analyze', container);
      if (analyzeBtn) analyzeBtn.addEventListener('click', () => analyze());
      const input = $('#insight-input', container);
      if (input) {
        input.addEventListener('input', (ev) => { queryText = ev.target.value; });
        input.addEventListener('keydown', (ev) => {
          if (ev.key === 'Enter' && !ev.shiftKey) { ev.preventDefault(); analyze(); }
        });
      }
      const start = $('#insight-start', container);
      if (start) start.addEventListener('change', (ev) => { dateStart = ev.target.value; });
      const end = $('#insight-end', container);
      if (end) end.addEventListener('change', (ev) => { dateEnd = ev.target.value; });
      const kw = $('#insight-keyword', container);
      if (kw) kw.addEventListener('input', (ev) => { keyword = ev.target.value; });
      const browseBtn = $('#insight-browse', container);
      if (browseBtn) browseBtn.addEventListener('click', loadBrowse);
      const lineageBtn = $('#insight-lineage', container);
      if (lineageBtn) lineageBtn.addEventListener('click', loadLineage);
      const exportBtn = $('#insight-export', container);
      if (exportBtn) exportBtn.addEventListener('click', () => {
        if (!selected) return;
        const params = new URLSearchParams({ pipeline_id: selected.pipeline_id });
        if (dateStart) params.set('start', dateStart);
        if (dateEnd) params.set('end', dateEnd);
        download('/api/export/result?' + params.toString(), selected.table + '_数据.xlsx');
      });
      const saveBtn = container.querySelector('[data-save-chart]');
      if (saveBtn) saveBtn.addEventListener('click', saveChart);
      const drillBtn = container.querySelector('[data-drilldown]');
      if (drillBtn) drillBtn.addEventListener('click', drilldown);
      container.querySelectorAll('[data-remove-saved]').forEach((btn) => {
        btn.addEventListener('click', () => {
          saved = saved.filter((item) => String(item.id) !== String(btn.dataset.removeSaved));
          localStorage.setItem(SAVED_KEY, JSON.stringify(saved));
          draw();
        });
      });
    }

    draw();
    if (selected) loadBrowse();
    return () => stopThink();
  },
};
